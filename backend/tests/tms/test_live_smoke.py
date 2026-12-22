"""Real sandbox smoke test (≤ 6 calls). Opt-in: RUN_NETWORK_TESTS=1 TMS_API_KEY=... pytest -m network"""

import os
import uuid

import pytest

from app.agent.dates import valid_reattempt_dates
from app.config import Settings
from app.tms.registry import TMSClientFactory

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        os.getenv("RUN_NETWORK_TESTS") != "1" or not os.getenv("TMS_API_KEY"),
        reason="set RUN_NETWORK_TESTS=1 and TMS_API_KEY",
    ),
]


async def test_sandbox_reattempt_is_idempotent():
    factory = TMSClientFactory(Settings())
    try:
        client = factory.get(os.environ["TMS_API_KEY"])
        created = await client.create_sandbox_ndr("CUSTOMER_NOT_REACHABLE", "en", "Smoke Test")  # 1
        awb = created["awb"]  # probe step_09: the created NDR is returned top-level
        key = f"smoke-{uuid.uuid4()}"
        d = valid_reattempt_dates(client.clock.today_ist())[0]
        await client.schedule_reattempt(awb, date=d, slot="morning", idempotency_key=key)  # 2
        await client.schedule_reattempt(awb, date=d, slot="morning", idempotency_key=key)  # 3
        ship = await client.get_shipment(awb)  # 4
        assert len(ship.events("REATTEMPT_SCHEDULED")) == 1, ship.timeline
        pin = str(created.get("address", {}).get("pincode") or "400013")
        assert (await client.check_pincode(pin)).pincode == pin  # 5
    finally:
        await factory.aclose()

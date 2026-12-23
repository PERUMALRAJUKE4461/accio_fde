"""Ops sees the customer's real words (decrypted, behind auth); storage and logs stay masked."""

import logging
import uuid

from sqlalchemy import select

from app.logging import PIIMaskingFilter, configure_logging
from app.models import Message
from tests.agent.harness import load_samples
from tests.api.test_eval_golden_e2e import KEY, _ndr

AUTH = ("ops", "s3cret")


async def test_ops_messages_are_decrypted_but_storage_and_logs_are_masked(app_client, tms_env, session_factory, caplog):
    configure_logging("INFO")  # what production runs (create_app may already have done it)
    caplog.set_level(logging.INFO)
    tms_env.factory.limiters._kwargs["limit"] = 100_000
    s = next(x for x in load_samples() if x["conversation_id"] == "CONV001")  # address with landmark + pin
    ndr = _ndr(0, s)
    tms_env.fake._add_ndr(ndr)
    cid = (await app_client.post("/api/eval/conversations", json={"awb": ndr["awb"], "tms_api_key": KEY})).json()[
        "conversation_id"
    ]
    said = s["customer_turns"][0]
    await app_client.post(f"/api/eval/conversations/{cid}/messages", json={"text": said})
    street, pin = s["gold"]["line1"].split(",")[1].strip(), s["gold"]["pincode"]

    url = f"/api/ops/conversations/{cid}/messages"
    assert (await app_client.get(url)).status_code == 401
    assert (await app_client.get(f"/api/ops/conversations/{uuid.uuid4()}/messages", auth=AUTH)).status_code == 404
    msgs = (await app_client.get(url, auth=AUTH)).json()["messages"]
    assert said in [m["text"] for m in msgs if m["sender"] == "customer"]  # the original, unmasked

    async with session_factory() as sess:
        masked = (
            await sess.execute(
                select(Message.text_masked).where(
                    Message.conversation_id == uuid.UUID(cid), Message.sender == "customer"
                )
            )
        ).scalar_one()
    assert street not in masked and pin not in masked and "[ADDRESS]" in masked
    # Render each record as production does: through the PII filter on our handler.
    pii_filter = PIIMaskingFilter()
    for r in caplog.records:
        pii_filter.filter(r)
    shown = [
        f"{r.name}: {r.getMessage()[:200]}" for r in caplog.records if logging.getLogger(r.name).isEnabledFor(r.levelno)
    ]
    leaks = [m for m in shown if street in m or pin in m]
    assert not leaks, leaks

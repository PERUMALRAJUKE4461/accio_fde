"""TMS webhook ingestion (/api/webhooks): receive `ndr.created` and upsert into ndr_events.

TODO(M3 Ingestion): add POST /api/webhooks/tms - validate, INSERT ... ON CONFLICT DO NOTHING
on (tenant_id, tms_ndr_id), then start a conversation. Polling (poller.py) is the safety net.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

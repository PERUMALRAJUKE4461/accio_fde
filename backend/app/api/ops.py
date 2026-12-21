"""Ops console API (/api/ops): conversation list/filters, detail, takeover.

TODO(M8 Ops console): add routes. Auth via OPS_PASSWORD.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/ops", tags=["ops"])

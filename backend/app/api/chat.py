"""Customer web chat API (/api/chat): the channel behind /chat/:token.

TODO(M4 Conversation agent / M8): add routes.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/chat", tags=["chat"])

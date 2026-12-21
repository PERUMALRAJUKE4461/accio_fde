"""Grader eval hooks (/api/eval). Mounted ONLY when ENABLE_EVAL_HOOKS=true.

The request/response shapes below are the graders' contract - do not rename fields.
TODO(M4 Conversation agent): replace the 501 stubs. The messages endpoint must run
synchronously: extract -> validate -> write to TMS -> reply, inside one request.
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

router = APIRouter(prefix="/api/eval", tags=["eval"])


class StartConversationRequest(BaseModel):
    awb: str
    tms_api_key: str  # the grader's own tenant key; never log it


class EvalMessage(BaseModel):
    text: str


class StartConversationResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessage]


class SendMessageRequest(BaseModel):
    text: str


class SendMessageResponse(BaseModel):
    messages: list[EvalMessage]


@router.post("/conversations", response_model=StartConversationResponse)
async def start_conversation(body: StartConversationRequest) -> StartConversationResponse:
    raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "TODO(M4): start conversation")


@router.post("/conversations/{conversation_id}/messages", response_model=SendMessageResponse)
async def send_message(conversation_id: str, body: SendMessageRequest) -> SendMessageResponse:
    raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "TODO(M4): handle customer message")

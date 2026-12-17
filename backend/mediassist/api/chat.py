"""Chat and Conversations over REST (stories 33-36). Every Role can chat; what the
assistant can do depends on the Role (mediassist.chat).

- GET  /conversations            the caller's Conversations, newest first
- POST /conversations            start one (titled from its first message)
- GET  /conversations/{id}       one Conversation with its messages
- POST /chat/{conversation_id}   send a message; the reply streams as Server-Sent Events
- POST /chat/{conversation_id}/confirm
                                 Confirm or Cancel a waiting Confirmation card (MA-20); the
                                 rest of the turn streams like a reply. A Visit Note approval
                                 card (MA-23) sends the Doctor's edited SOAP text as `soap`

Another user's Conversation is 404, like one that does not exist. Answering a card that
no longer waits (answered already, say) is 409 nothing_to_confirm.
Refusals come back as {"detail": "<code>", "message": "<plain English>"}.
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from mediassist.appointments import Caller
from mediassist.auth import current_user
from mediassist.chat import ChatService, NothingToConfirm
from mediassist.conversations import ConversationError, ConversationService
from mediassist.db import get_session
from mediassist.models import Conversation, User

router = APIRouter(tags=["chat"])

MAX_MESSAGE_LENGTH = 2000
MAX_SECTION_LENGTH = 5000


def get_caller(user: User = Depends(current_user)) -> Caller:
    return Caller.from_user(user)


def get_service(session: Session = Depends(get_session)) -> ConversationService:
    return ConversationService(session)


def get_chat(request: Request) -> ChatService:
    return request.app.state.chat


def register_error_handler(app: FastAPI) -> None:
    @app.exception_handler(ConversationError)
    async def _conversation_error(_request: Request, error: ConversationError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})

    @app.exception_handler(NothingToConfirm)
    async def _nothing_to_confirm(_request: Request, error: NothingToConfirm) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": error.code, "message": error.message})


class ConversationOut(BaseModel):
    id: int
    title: str
    created_at: datetime

    @classmethod
    def of(cls, conversation: Conversation) -> "ConversationOut":
        return cls(id=conversation.id, title=conversation.title, created_at=conversation.created_at)


class MessageOut(BaseModel):
    role: str  # "user" or "assistant"
    text: str
    agent: str | None  # which agent replied
    citations: list[dict[str, Any]] = []  # Reference Documents the reply is drawn from (MA-22)


class ConversationDetailOut(ConversationOut):
    messages: list[MessageOut]
    pending: list[dict[str, Any]]  # Confirmation cards still waiting for Confirm or Cancel


class SoapEdits(BaseModel):
    """The Doctor's edited SOAP Draft on a Visit Note approval card (MA-23)."""

    subjective: str = Field(default="", max_length=MAX_SECTION_LENGTH)
    objective: str = Field(default="", max_length=MAX_SECTION_LENGTH)
    assessment: str = Field(default="", max_length=MAX_SECTION_LENGTH)
    plan: str = Field(default="", max_length=MAX_SECTION_LENGTH)


class ConfirmIn(BaseModel):
    interrupt_id: str = Field(min_length=1, max_length=200)
    confirmed: bool  # true: Confirm; false: Cancel
    soap: SoapEdits | None = None  # a Visit Note approval card: the text the Doctor approves


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_LENGTH)

    @field_validator("message")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Type a message.")
        return value.strip()


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(
    caller: Caller = Depends(get_caller), service: ConversationService = Depends(get_service)
) -> list[ConversationOut]:
    return [ConversationOut.of(conversation) for conversation in service.mine(caller)]


@router.post("/conversations", response_model=ConversationOut, status_code=201)
def start_conversation(
    caller: Caller = Depends(get_caller), service: ConversationService = Depends(get_service)
) -> ConversationOut:
    return ConversationOut.of(service.start(caller))


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailOut)
def get_conversation(
    conversation_id: int,
    caller: Caller = Depends(get_caller),
    service: ConversationService = Depends(get_service),
    chat: ChatService = Depends(get_chat),
) -> ConversationDetailOut:
    conversation = service.get(caller, conversation_id)
    messages = [MessageOut(**message) for message in chat.messages(conversation.id)]
    return ConversationDetailOut(
        **ConversationOut.of(conversation).model_dump(),
        messages=messages,
        pending=chat.pending(caller, conversation.id),
    )


@router.post("/chat/{conversation_id}", response_class=StreamingResponse)
def send_message(
    conversation_id: int,
    body: ChatIn,
    caller: Caller = Depends(get_caller),
    service: ConversationService = Depends(get_service),
    chat: ChatService = Depends(get_chat),
) -> StreamingResponse:
    conversation = service.get(caller, conversation_id)  # 404 before anything streams
    service.name_from_first_message(conversation, body.message)
    return StreamingResponse(
        chat.stream(caller, conversation.id, body.message),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/{conversation_id}/confirm", response_class=StreamingResponse)
def confirm(
    conversation_id: int,
    body: ConfirmIn,
    caller: Caller = Depends(get_caller),
    service: ConversationService = Depends(get_service),
    chat: ChatService = Depends(get_chat),
) -> StreamingResponse:
    """The user's answer to a Confirmation card. Only Confirm lets the write run."""
    conversation = service.get(caller, conversation_id)  # 404 for someone else's
    return StreamingResponse(
        chat.resume(
            caller,
            conversation.id,
            body.interrupt_id,
            body.confirmed,
            edits={"soap": body.soap.model_dump()} if body.soap is not None else None,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

"""Conversations: a user's saved chats (stories 33, 34).

A Conversation belongs to the user who started it. Its messages live in the chat
graph's checkpoint thread (mediassist.chat), keyed by the Conversation's id; this
module keeps the row that says who owns the thread and what it is called.

Only the owner can open a Conversation. Anyone else gets `ConversationNotFound` (404),
the same as for an id that does not exist, so ids reveal nothing.
"""

from collections.abc import Sequence

from sqlalchemy.orm import Session

from mediassist.activity_log import ActivityLog
from mediassist.appointments import Caller
from mediassist.models import Conversation
from mediassist.repositories import ConversationRepository

DEFAULT_TITLE = "New conversation"
TITLE_LENGTH = 60


class ConversationError(Exception):
    code = "conversation_error"
    status = 400
    message = "The request could not be completed."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class ConversationNotFound(ConversationError):
    code, status, message = "conversation_not_found", 404, "No such Conversation."


def title_from(message: str) -> str:
    """The first message, on one line, cut to TITLE_LENGTH characters at a word."""
    text = " ".join(message.split())
    if len(text) <= TITLE_LENGTH:
        return text or DEFAULT_TITLE
    cut = text[: TITLE_LENGTH - 1].rsplit(" ", 1)[0] or text[: TITLE_LENGTH - 1]
    return cut + "…"


class ConversationService:
    def __init__(self, session: Session):
        self.session = session
        self.conversations = ConversationRepository(session)

    def start(self, caller: Caller) -> Conversation:
        """A new, empty Conversation. Its title comes from its first message."""
        conversation = self.conversations.add(Conversation(owner_id=caller.user_id, title=DEFAULT_TITLE))
        ActivityLog(self.session).record(
            caller.user_id, caller.role, "conversation.start", {"conversation_id": conversation.id}
        )
        self.session.commit()
        return conversation

    def mine(self, caller: Caller) -> Sequence[Conversation]:
        """The caller's Conversations, newest first."""
        return self.conversations.for_owner(caller.user_id)

    def get(self, caller: Caller, conversation_id: int) -> Conversation:
        conversation = self.conversations.get(conversation_id)
        if conversation is None or conversation.owner_id != caller.user_id:
            raise ConversationNotFound()
        return conversation

    def name_from_first_message(self, conversation: Conversation, message: str) -> None:
        """Called with each message the user sends; only the first one names the Conversation."""
        if conversation.title == DEFAULT_TITLE:
            conversation.title = title_from(message)
            self.session.commit()

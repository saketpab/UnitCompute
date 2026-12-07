"""PostgreSQL chat history and approval storage, scoped to a verified owner."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from psycopg import Connection
from psycopg.types.json import Jsonb

from agent.models import VMPlan
from database import connect

JsonObject = dict[str, Any]


class ChatNotFound(Exception):
    """An absent chat and someone else's chat are indistinguishable."""


class TurnConflict(Exception):
    """The interrupt already has a different reply from the user."""


class LaunchConflict(Exception):
    """The requested approval or resource conflicts with the stored approval."""


@dataclass(frozen=True)
class ChatSummary:
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ChatMessage:
    id: UUID
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime


@dataclass(frozen=True)
class SavedTurn:
    request: JsonObject
    reply: JsonObject


@dataclass(frozen=True)
class StoredLaunch:
    plan: VMPlan
    review: JsonObject
    request_id: str
    resource_id: UUID | None


def _reply_text(reply: JsonObject) -> str:
    kind = reply.get("type")
    if kind == "message":
        return reply["message"]
    if kind in {"missing_detail", "approval"}:
        return reply["question"]
    if kind == "approved":
        return "Plan approved."
    raise ValueError("Unknown chat reply type.")


def _write_messages(
    connection: Connection,
    chat_id: UUID,
    user_text: str | None,
    reply: JsonObject,
) -> None:
    for role, content in (("user", user_text), ("assistant", _reply_text(reply))):
        if content is not None:
            connection.execute(
                "INSERT INTO messages (chat_id, role, content) VALUES (%s, %s, %s)",
                (chat_id, role, content),
            )


def _launch_record(row: tuple) -> StoredLaunch:
    return StoredLaunch(VMPlan.model_validate(row[0]), row[1], row[2], row[3])


@dataclass(frozen=True)
class PostgresStore:
    dsn: str

    def ensure_user(
        self,
        *,
        issuer: str,
        subject: str,
        email: str | None = None,
        name: str | None = None,
    ) -> UUID:
        with connect(self.dsn) as connection:
            return connection.execute(
                """
                INSERT INTO users (auth_issuer, auth_provider_user_id, email, name)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (auth_issuer, auth_provider_user_id) DO UPDATE
                SET email = COALESCE(EXCLUDED.email, users.email),
                    name = COALESCE(EXCLUDED.name, users.name)
                RETURNING id
                """,
                (issuer, subject, email, name),
            ).fetchone()[0]

    def for_owner(self, owner_id: UUID) -> "OwnerStore":
        return OwnerStore(self.dsn, owner_id)


@dataclass(frozen=True)
class OwnerStore:
    dsn: str
    owner_id: UUID

    def _owns(self, connection: Connection, chat_id: UUID, *, write: bool = False) -> bool:
        query = "SELECT id FROM chats WHERE id = %s AND user_id = %s"
        if write:
            query += " FOR UPDATE"
        return connection.execute(query, (chat_id, self.owner_id)).fetchone() is not None

    def _require_chat(self, connection: Connection, chat_id: UUID, *, write: bool = False) -> None:
        if not self._owns(connection, chat_id, write=write):
            raise ChatNotFound()

    def owns_chat(self, chat_id: UUID) -> bool:
        with connect(self.dsn) as connection:
            return self._owns(connection, chat_id)

    @contextmanager
    def lock_chat(self, chat_id: UUID) -> Iterator[None]:
        """Serialize follow-up handling across processes without locking its SQL rows."""
        with connect(self.dsn) as connection:
            self._require_chat(connection, chat_id)
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"unitcompute:chat:{chat_id}",),
            )
            yield

    def create_chat(self, chat_id: UUID, message: str, reply: JsonObject) -> None:
        title = " ".join(message.split())[:80]
        with connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO chats (id, user_id, title) VALUES (%s, %s, %s)",
                (chat_id, self.owner_id, title),
            )
            _write_messages(connection, chat_id, message, reply)

    def list_chats(self) -> list[ChatSummary]:
        with connect(self.dsn) as connection:
            return [ChatSummary(*row) for row in connection.execute(
                """SELECT id, title, created_at, updated_at FROM chats
                   WHERE user_id = %s ORDER BY updated_at DESC, id""",
                (self.owner_id,),
            )]

    def get_messages(self, chat_id: UUID) -> list[ChatMessage] | None:
        with connect(self.dsn) as connection:
            if not self._owns(connection, chat_id):
                return None
            return [ChatMessage(*row) for row in connection.execute(
                """SELECT m.id, m.role, m.content, m.created_at FROM messages m
                   JOIN chats c ON c.id = m.chat_id
                   WHERE m.chat_id = %s AND c.user_id = %s
                   ORDER BY m.sequence_no""",
                (chat_id, self.owner_id),
            )]

    def latest_reply(self, chat_id: UUID) -> JsonObject | None:
        with connect(self.dsn) as connection:
            row = connection.execute(
                """SELECT reply FROM chat_turns WHERE chat_id = %s AND user_id = %s
                   ORDER BY created_at DESC, interrupt_id DESC LIMIT 1""",
                (chat_id, self.owner_id),
            ).fetchone()
            return row[0] if row is not None else None

    def _get_turn(self, connection: Connection, chat_id: UUID, interrupt_id: str) -> SavedTurn | None:
        row = connection.execute(
            """SELECT request, reply FROM chat_turns
               WHERE chat_id = %s AND user_id = %s AND interrupt_id = %s""",
            (chat_id, self.owner_id, interrupt_id),
        ).fetchone()
        return SavedTurn(*row) if row is not None else None

    def get_turn(self, chat_id: UUID, interrupt_id: str) -> SavedTurn | None:
        with connect(self.dsn) as connection:
            return self._get_turn(connection, chat_id, interrupt_id)

    def save_turn(
        self,
        chat_id: UUID,
        interrupt_id: str,
        request: JsonObject,
        reply: JsonObject,
        user_text: str | None = None,
    ) -> SavedTurn:
        with connect(self.dsn) as connection:
            self._require_chat(connection, chat_id, write=True)
            previous = self._get_turn(connection, chat_id, interrupt_id)
            if previous is not None:
                if previous.request != request:
                    raise TurnConflict()
                return previous
            connection.execute(
                """INSERT INTO chat_turns (chat_id, user_id, interrupt_id, request, reply)
                   VALUES (%s, %s, %s, %s, %s)""",
                (chat_id, self.owner_id, interrupt_id, Jsonb(request), Jsonb(reply)),
            )
            _write_messages(connection, chat_id, user_text, reply)
            connection.execute(
                "UPDATE chats SET updated_at = clock_timestamp() WHERE id = %s AND user_id = %s",
                (chat_id, self.owner_id),
            )
            return SavedTurn(request, reply)

    def _get_launch(
        self, connection: Connection, chat_id: UUID, interrupt_id: str | None = None,
    ) -> tuple | None:
        query = """SELECT plan, review, request_id, resource_id, interrupt_id FROM chat_launches
                   WHERE chat_id = %s AND user_id = %s"""
        if interrupt_id is None:
            return connection.execute(query, (chat_id, self.owner_id)).fetchone()
        return connection.execute(
            query + " AND interrupt_id = %s", (chat_id, self.owner_id, interrupt_id),
        ).fetchone()

    def get_launch(self, *, chat_id: UUID, interrupt_id: str) -> StoredLaunch | None:
        with connect(self.dsn) as connection:
            row = self._get_launch(connection, chat_id, interrupt_id)
            return _launch_record(row) if row is not None else None

    def save_pending_launch(
        self,
        *,
        chat_id: UUID,
        interrupt_id: str,
        plan: VMPlan,
        review: JsonObject,
        request_id: str | None = None,
    ) -> StoredLaunch:
        token = request_id if request_id is not None else uuid5(
            NAMESPACE_URL, f"unitcompute:launch:{chat_id}:{interrupt_id}",
        ).hex
        with connect(self.dsn) as connection:
            self._require_chat(connection, chat_id, write=True)
            previous = self._get_launch(connection, chat_id)
            if previous is not None:
                stored = _launch_record(previous)
                if previous[4] != interrupt_id or (stored.plan, stored.review, stored.request_id) != (
                    plan, review, token,
                ):
                    raise LaunchConflict()
                return stored
            connection.execute(
                """INSERT INTO chat_launches (chat_id, user_id, interrupt_id, request_id, plan, review)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (chat_id, self.owner_id, interrupt_id, token, Jsonb(plan.model_dump(mode="json")),
                 Jsonb(review)),
            )
            return StoredLaunch(plan, review, token, None)

    def mark_launch_accepted(
        self, *, chat_id: UUID, interrupt_id: str, resource_id: UUID,
    ) -> StoredLaunch:
        with connect(self.dsn) as connection:
            self._require_chat(connection, chat_id, write=True)
            previous = self._get_launch(connection, chat_id, interrupt_id)
            if previous is None or previous[3] not in {None, resource_id}:
                raise LaunchConflict()
            if previous[3] is None:
                connection.execute(
                    """UPDATE chat_launches SET resource_id = %s, accepted_at = clock_timestamp()
                       WHERE chat_id = %s AND user_id = %s AND interrupt_id = %s""",
                    (resource_id, chat_id, self.owner_id, interrupt_id),
                )
                return StoredLaunch(VMPlan.model_validate(previous[0]), previous[1], previous[2], resource_id)
            return _launch_record(previous)

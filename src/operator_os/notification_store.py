"""Durable notification outbox and Telegram update checkpoints for one shop.

Every send has one claim token. A worker crash or an expired claim leaves an
unknown outcome instead of causing an automatic duplicate message.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from .database import connect, prepare_sqlite_path
from .store import Conflict

STATUSES = frozenset({"pending", "sending", "sent", "failed", "delivery_unknown", "cancelled"})
CLAIM_TIMEOUT_SECONDS = 120
MAX_SEND_ATTEMPTS = 3


def utcnow() -> datetime:
    return datetime.now(UTC)


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _canonical_time(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("due_at must be an ISO timestamp with a timezone.") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("due_at must include a timezone.")
    return _timestamp(parsed)


def _string(value: str, name: str, *, maximum: int, blank: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum or (not blank and not value.strip()):
        raise ValueError(f"{name} must be a nonempty string of at most {maximum} characters.")
    return value


def _limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000.")
    return value


class NotificationStore:
    def __init__(self, path: str):
        self.path = str(path)
        prepare_sqlite_path(self.path)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS notification_outbox (
                    id TEXT PRIMARY KEY,
                    event_key TEXT NOT NULL UNIQUE,
                    chat_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    related_id TEXT,
                    status TEXT NOT NULL CHECK(status IN (
                        'pending','sending','sent','failed','delivery_unknown','cancelled'
                    )),
                    due_at TEXT NOT NULL,
                    claimed_at TEXT,
                    claim_token TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    request_fingerprint TEXT NOT NULL,
                    body TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS notification_due
                    ON notification_outbox(status, due_at);
                CREATE INDEX IF NOT EXISTS notification_related
                    ON notification_outbox(kind, related_id, chat_id, status);
                CREATE TABLE IF NOT EXISTS notification_offsets (
                    bot_id TEXT PRIMARY KEY,
                    offset INTEGER NOT NULL CHECK(offset >= 0),
                    updated_at TEXT NOT NULL
                );
            """)

    def connect(self):
        return connect(self.path)

    @staticmethod
    def _require_transaction(db: sqlite3.Connection) -> None:
        if not db.in_transaction:
            raise ValueError("An existing transaction is required for an outbox helper.")

    def enqueue(
        self,
        event_key: str,
        chat_id: str,
        text: str,
        *,
        kind: str = "notification",
        due_at: str | None = None,
        document: str | None = None,
        filename: str | None = None,
        related_id: str | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._enqueue(
                db,
                event_key,
                chat_id,
                text,
                kind=kind,
                due_at=due_at,
                document=document,
                filename=filename,
                related_id=related_id,
                reply_markup=reply_markup,
            )

    def _enqueue(
        self,
        db: sqlite3.Connection,
        event_key: str,
        chat_id: str,
        text: str,
        *,
        kind: str = "notification",
        due_at: str | None = None,
        document: str | None = None,
        filename: str | None = None,
        related_id: str | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
        """Enqueue inside the caller's transaction; never commits independently."""
        self._require_transaction(db)
        _string(event_key, "event_key", maximum=256)
        _string(chat_id, "chat_id", maximum=128)
        _string(text, "text", maximum=4096)
        _string(kind, "kind", maximum=64)
        if related_id is not None:
            _string(related_id, "related_id", maximum=256)
        if document is not None:
            _string(document, "document", maximum=2_000_000)
            _string(filename, "filename", maximum=120)
            if re.search(r"[\\/\x00-\x1f]", filename):
                raise ValueError("filename must be a plain filename without path separators.")
        elif filename is not None:
            raise ValueError("filename requires document content.")
        if reply_markup is not None:
            if not isinstance(reply_markup, dict):
                raise ValueError("reply_markup must be a JSON object.")
            try:
                encoded_markup = json.dumps(reply_markup, ensure_ascii=False, allow_nan=False)
            except (ValueError, TypeError):
                raise ValueError("reply_markup must contain only JSON values.") from None
            if len(encoded_markup) > 10_000:
                raise ValueError("reply_markup is too large.")
            reply_markup = json.loads(encoded_markup)
        requested_due = _canonical_time(due_at) if due_at is not None else None
        immutable_request = {
            "chat_id": chat_id,
            "text": text,
            "kind": kind,
            "due_at": requested_due,
            "document": document,
            "filename": filename,
            "related_id": related_id,
            "reply_markup": reply_markup,
        }
        fingerprint = hashlib.sha256(
            json.dumps(immutable_request, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        existing = db.execute(
            "SELECT request_fingerprint,body FROM notification_outbox WHERE event_key=?",
            (event_key,),
        ).fetchone()
        if existing:
            if existing["request_fingerprint"] != fingerprint:
                raise Conflict("This event key already belongs to a different notification.")
            return json.loads(existing["body"])
        now = _timestamp(utcnow())
        item = {
            **immutable_request,
            "id": str(uuid4()),
            "event_key": event_key,
            "due_at": requested_due or now,
            "status": "pending",
            "attempts": 0,
            "claim_token": None,
            "claimed_at": None,
            "message_id": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        db.execute(
            """INSERT INTO notification_outbox (
                id,event_key,chat_id,kind,related_id,status,due_at,claimed_at,
                claim_token,created_at,updated_at,request_fingerprint,body
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item["id"],
                event_key,
                chat_id,
                kind,
                related_id,
                "pending",
                item["due_at"],
                None,
                None,
                now,
                now,
                fingerprint,
                json.dumps(item, ensure_ascii=False),
            ),
        )
        return item

    @staticmethod
    def _write(db: sqlite3.Connection, item: dict) -> None:
        db.execute(
            """UPDATE notification_outbox
               SET status=?,due_at=?,claimed_at=?,claim_token=?,updated_at=?,body=? WHERE id=?""",
            (
                item["status"],
                item["due_at"],
                item["claimed_at"],
                item["claim_token"],
                item["updated_at"],
                json.dumps(item, ensure_ascii=False),
                item["id"],
            ),
        )

    def _expire_claims(self, db: sqlite3.Connection, now: datetime) -> None:
        self._require_transaction(db)
        cutoff = _timestamp(now - timedelta(seconds=CLAIM_TIMEOUT_SECONDS))
        for row in db.execute(
            "SELECT body FROM notification_outbox WHERE status='sending' AND claimed_at<=?",
            (cutoff,),
        ).fetchall():
            item = json.loads(row["body"])
            item.update(
                status="delivery_unknown",
                claim_token=None,
                updated_at=_timestamp(now),
                error="The send lease expired. Check delivery before sending another message.",
            )
            self._write(db, item)

    def notification(self, notification_id: str) -> dict | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_claims(db, utcnow())
            row = db.execute(
                "SELECT body FROM notification_outbox WHERE id=?", (notification_id,)
            ).fetchone()
            return json.loads(row["body"]) if row else None

    def notification_by_key(self, event_key: str) -> dict | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_claims(db, utcnow())
            row = db.execute(
                "SELECT body FROM notification_outbox WHERE event_key=?", (event_key,)
            ).fetchone()
            return json.loads(row["body"]) if row else None

    def notifications(self, limit: int = 50) -> list[dict]:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_claims(db, utcnow())
            return [
                json.loads(row["body"])
                for row in db.execute(
                    "SELECT body FROM notification_outbox ORDER BY created_at DESC,rowid DESC LIMIT ?",
                    (_limit(limit),),
                )
            ]

    def reminders(self, limit: int = 50) -> list[dict]:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_claims(db, utcnow())
            return [
                json.loads(row["body"])
                for row in db.execute(
                    """SELECT body FROM notification_outbox WHERE kind='reminder'
                       ORDER BY due_at,rowid LIMIT ?""",
                    (_limit(limit),),
                )
            ]

    def cancel_reminder(self, notification_id: str) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire_claims(db, utcnow())
            row = db.execute(
                "SELECT body FROM notification_outbox WHERE id=?", (notification_id,)
            ).fetchone()
            if row is None:
                raise KeyError(notification_id)
            item = json.loads(row["body"])
            if item["kind"] != "reminder":
                raise Conflict("Only a reminder can be cancelled through this operation.")
            if item["status"] == "cancelled":
                return item
            if item["status"] != "pending":
                raise Conflict("This reminder has already been claimed or delivered.")
            item.update(status="cancelled", updated_at=_timestamp(utcnow()))
            self._write(db, item)
            return item

    def cancel_pending(
        self, chat_id: str, *, kind: str = "campaign", related_id: str | None = None
    ) -> int:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._cancel_pending(db, chat_id, kind=kind, related_id=related_id)

    def _cancel_pending(
        self,
        db: sqlite3.Connection,
        chat_id: str,
        *,
        kind: str = "campaign",
        related_id: str | None = None,
    ) -> int:
        """Cancel pending sends inside an unsubscribe transaction, never active sends."""
        self._require_transaction(db)
        params: list[str] = [chat_id, kind]
        condition = "chat_id=? AND kind=? AND status='pending'"
        if related_id is not None:
            condition += " AND related_id=?"
            params.append(related_id)
        rows = db.execute(
            f"SELECT body FROM notification_outbox WHERE {condition}", params
        ).fetchall()
        now = _timestamp(utcnow())
        for row in rows:
            item = json.loads(row["body"])
            item.update(status="cancelled", updated_at=now)
            self._write(db, item)
        return len(rows)

    def claim_due(self) -> dict | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = utcnow()
            self._expire_claims(db, now)
            row = db.execute(
                """SELECT body FROM notification_outbox WHERE status='pending' AND due_at<=?
                   ORDER BY CASE WHEN kind='campaign' THEN 1 ELSE 0 END,due_at,id LIMIT 1""",
                (_timestamp(now),),
            ).fetchone()
            if row is None:
                return None
            item = json.loads(row["body"])
            item.update(
                status="sending",
                claim_token=str(uuid4()),
                claimed_at=_timestamp(now),
                updated_at=_timestamp(now),
                attempts=item["attempts"] + 1,
            )
            self._write(db, item)
            return item

    def finish(
        self,
        notification_id: str,
        claim_token: str,
        *,
        status: str,
        message_id: int | None = None,
        error: str | None = None,
        retry_after: int | None = None,
    ) -> dict:
        if status not in {"sent", "failed", "delivery_unknown", "pending", "cancelled"}:
            raise ValueError(
                "A send can finish as sent, failed, delivery_unknown, pending, or cancelled."
            )
        if status == "pending":
            if (
                isinstance(retry_after, bool)
                or not isinstance(retry_after, int)
                or not 1 <= retry_after <= 604800
            ):
                raise ValueError(
                    "A pending retry requires retry_after between 1 and 604800 seconds."
                )
        elif retry_after is not None:
            raise ValueError("retry_after is allowed only for a pending retry.")
        if message_id is not None and (
            isinstance(message_id, bool)
            or not isinstance(message_id, int)
            or message_id <= 0
            or status != "sent"
        ):
            raise ValueError("message_id must be a positive integer on a sent notification.")
        if error is not None:
            _string(error, "error", maximum=1000)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = utcnow()
            self._expire_claims(db, now)
            row = db.execute(
                "SELECT body FROM notification_outbox WHERE id=?", (notification_id,)
            ).fetchone()
            item = json.loads(row["body"]) if row else None
            owns_claim = (
                item is not None
                and item["status"] == "sending"
                and item["claim_token"] == claim_token
            )
            if owns_claim:
                if status == "pending" and item["attempts"] >= MAX_SEND_ATTEMPTS:
                    status = "failed"
                    error = "The delivery retry limit was reached."
                item.update(
                    status=status,
                    claim_token=None,
                    updated_at=_timestamp(now),
                    message_id=message_id,
                    error=None if status == "sent" else error,
                )
                if status == "pending":
                    item["due_at"] = _timestamp(now + timedelta(seconds=retry_after))
                    item["claimed_at"] = None
                self._write(db, item)
        # Raise after committing any expired leases. A late send result must not
        # roll the durable delivery_unknown transition back to sending.
        if item is None:
            raise KeyError(notification_id)
        if not owns_claim:
            raise Conflict("The notification is no longer owned by this send claim.")
        return item

    def save_offset(self, bot_id: str, offset: int) -> None:
        _string(bot_id, "bot_id", maximum=128)
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 2**63 - 1:
            raise ValueError("offset must be a nonnegative 64-bit integer.")
        with self.connect() as db:
            db.execute(
                """INSERT INTO notification_offsets(bot_id,offset,updated_at) VALUES(?,?,?)
                   ON CONFLICT(bot_id) DO UPDATE SET offset=excluded.offset,updated_at=excluded.updated_at
                   WHERE excluded.offset>notification_offsets.offset""",
                (bot_id, offset, _timestamp(utcnow())),
            )

    def get_offset(self, bot_id: str) -> int | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT offset FROM notification_offsets WHERE bot_id=?", (bot_id,)
            ).fetchone()
            return row["offset"] if row else None

"""Opt-in customer subscriptions and immutable marketing campaign snapshots."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from .database import connect, is_postgres, prepare_sqlite_path
from .notification_store import NotificationStore
from .store import Conflict, now

_PHONE = re.compile(r"\+[1-9]\d{7,14}")
_CHAT = re.compile(r"[1-9]\d{0,15}")
_DELIVERY_STATUSES = (
    "pending",
    "sending",
    "sent",
    "failed",
    "delivery_unknown",
    "cancelled",
)


def _private_id(value: str) -> bool:
    return isinstance(value, str) and bool(_CHAT.fullmatch(value)) and int(value) < 2**52


class CampaignStore:
    """Use one SQLite database for subscriptions, campaigns and their outbox.

    The caller must verify the user's own Telegram contact before subscribe().
    Neither campaign creation nor launch subscribes or reactivates a customer.
    """

    def __init__(self, path: str):
        self.path = str(path)
        prepare_sqlite_path(self.path)
        self.notifications = NotificationStore(self.path)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS campaign_customers (
                    id TEXT PRIMARY KEY,
                    phone TEXT NOT NULL UNIQUE,
                    chat_id TEXT NOT NULL UNIQUE,
                    active INTEGER NOT NULL CHECK(active IN (0,1)),
                    subscribed_at TEXT NOT NULL,
                    unsubscribed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS marketing_campaigns (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    creation_key TEXT,
                    request_fingerprint TEXT,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS campaign_subscription_requests (
                    chat_id TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY(chat_id,bot_id)
                );
            """)
            if is_postgres(self.path):
                return
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(marketing_campaigns)")}
            for column in ("creation_key", "request_fingerprint"):
                if column not in columns:
                    db.execute(f"ALTER TABLE marketing_campaigns ADD COLUMN {column} TEXT")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS campaign_creation_key "
                "ON marketing_campaigns(creation_key)"
            )

    def connect(self):
        return connect(self.path)

    @staticmethod
    def _customer(row) -> dict | None:
        if row is None:
            return None
        return {**dict(row), "active": bool(row["active"])}

    def request_subscription(self, chat_id: str, bot_id: str) -> None:
        """Record a marketing opt-in invitation for this bot for the next 24 hours."""
        if not _private_id(chat_id) or not _private_id(bot_id):
            raise ValueError("Subscription invitations require valid private chat and bot IDs.")
        expiry = (datetime.fromisoformat(now()) + timedelta(hours=24)).isoformat()
        with self.connect() as db:
            db.execute(
                "INSERT INTO campaign_subscription_requests(chat_id,bot_id,expires_at) "
                "VALUES(?,?,?) ON CONFLICT(chat_id,bot_id) DO UPDATE SET expires_at=excluded.expires_at",
                (chat_id, bot_id, expiry),
            )

    def has_subscription_request(self, chat_id: str, bot_id: str) -> bool:
        if not _private_id(chat_id) or not _private_id(bot_id):
            return False
        with self.connect() as db:
            return (
                db.execute(
                    "SELECT 1 FROM campaign_subscription_requests "
                    "WHERE chat_id=? AND bot_id=? AND expires_at>?",
                    (chat_id, bot_id, now()),
                ).fetchone()
                is not None
            )

    def cancel_subscription_request(self, chat_id: str, bot_id: str | None = None) -> int:
        """Cancel an invitation when the user selects another notification purpose."""
        with self.connect() as db:
            if bot_id is None:
                return db.execute(
                    "DELETE FROM campaign_subscription_requests WHERE chat_id=?", (chat_id,)
                ).rowcount
            return db.execute(
                "DELETE FROM campaign_subscription_requests WHERE chat_id=? AND bot_id=?",
                (chat_id, bot_id),
            ).rowcount

    def subscribe(self, phone: str, chat_id: str, *, bot_id: str | None = None) -> dict:
        """Activate a verified contact without replacing either side of its mapping."""
        if not isinstance(phone, str) or not _PHONE.fullmatch(phone):
            raise ValueError("Customer phone must use E.164 format.")
        if not _private_id(chat_id):
            raise ValueError("Customer chat ID must be a positive private Telegram chat ID.")
        if bot_id is not None and not _private_id(bot_id):
            raise ValueError("Subscription confirmation requires a valid bot ID.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if bot_id is not None:
                pending = db.execute(
                    "SELECT expires_at FROM campaign_subscription_requests "
                    "WHERE chat_id=? AND bot_id=?",
                    (chat_id, bot_id),
                ).fetchone()
                if pending is None or pending["expires_at"] <= now():
                    raise Conflict(
                        "Send /subscribe first, then share your own contact using the button "
                        "to agree to this shop's marketing messages."
                    )
            rows = db.execute(
                "SELECT * FROM campaign_customers WHERE phone=? OR chat_id=?",
                (phone, chat_id),
            ).fetchall()
            if any(row["phone"] != phone or row["chat_id"] != chat_id for row in rows):
                raise Conflict(
                    "This phone or Telegram chat is already linked to another customer. "
                    "The owner must resolve the existing link."
                )
            if rows:
                if not rows[0]["active"]:
                    db.execute(
                        "UPDATE campaign_customers SET active=1,subscribed_at=?,"
                        "unsubscribed_at=NULL WHERE id=?",
                        (now(), rows[0]["id"]),
                    )
            else:
                db.execute(
                    "INSERT INTO campaign_customers "
                    "(id,phone,chat_id,active,subscribed_at) VALUES(?,?,?,1,?)",
                    (str(uuid4()), phone, chat_id, now()),
                )
            if bot_id is not None:
                db.execute(
                    "DELETE FROM campaign_subscription_requests WHERE chat_id=? AND bot_id=?",
                    (chat_id, bot_id),
                )
            return self._customer(
                db.execute(
                    "SELECT * FROM campaign_customers WHERE chat_id=?", (chat_id,)
                ).fetchone()
            )

    def unsubscribe(self, chat_id: str) -> dict | None:
        """Persist /stop and cancel pending campaign messages in the same transaction."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM campaign_subscription_requests WHERE chat_id=?", (chat_id,))
            db.execute(
                "UPDATE campaign_customers SET active=0,unsubscribed_at=? "
                "WHERE chat_id=? AND active=1",
                (now(), chat_id),
            )
            self.notifications._cancel_pending(db, chat_id, kind="campaign")
            return self._customer(
                db.execute(
                    "SELECT * FROM campaign_customers WHERE chat_id=?", (chat_id,)
                ).fetchone()
            )

    def customer_by_chat(self, chat_id: str) -> dict | None:
        with self.connect() as db:
            return self._customer(
                db.execute(
                    "SELECT * FROM campaign_customers WHERE chat_id=?", (chat_id,)
                ).fetchone()
            )

    def customers(self) -> list[dict]:
        with self.connect() as db:
            return [
                self._customer(row)
                for row in db.execute("SELECT * FROM campaign_customers ORDER BY subscribed_at,id")
            ]

    def create_campaign(self, data: dict[str, Any], *, event_key: str | None = None) -> dict:
        if not isinstance(data, dict) or any(
            not isinstance(data.get(field), str) or not data[field].strip()
            for field in ("title", "text")
        ):
            raise ValueError("A campaign requires a title and message text.")
        if event_key is not None and (
            not isinstance(event_key, str) or not event_key.strip() or len(event_key) > 256
        ):
            raise ValueError(
                "Campaign creation key must be a non-empty string up to 256 characters."
            )
        fingerprint = hashlib.sha256(
            json.dumps(
                data,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        campaign = {
            **data,
            "id": str(uuid4()),
            "created_at": now(),
            "status": "draft",
            "launched_at": None,
            "recipient_count": 0,
        }
        # Serialize before inserting; caller changes cannot mutate the saved draft.
        body = json.dumps(campaign, ensure_ascii=False, allow_nan=False)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if event_key is not None:
                existing = db.execute(
                    "SELECT id,request_fingerprint FROM marketing_campaigns WHERE creation_key=?",
                    (event_key,),
                ).fetchone()
                if existing is not None:
                    if existing["request_fingerprint"] != fingerprint:
                        raise Conflict(
                            "Campaign creation key was already used for different content."
                        )
                    return self._campaign(db, existing["id"])
            db.execute(
                "INSERT INTO marketing_campaigns "
                "(id,created_at,creation_key,request_fingerprint,body) VALUES(?,?,?,?,?)",
                (campaign["id"], campaign["created_at"], event_key, fingerprint, body),
            )
            return self._campaign(db, campaign["id"])

    @staticmethod
    def _campaign(db, campaign_id: str) -> dict | None:
        row = db.execute(
            "SELECT body FROM marketing_campaigns WHERE id=?", (campaign_id,)
        ).fetchone()
        if row is None:
            return None
        campaign = json.loads(row["body"])
        counts = dict.fromkeys(_DELIVERY_STATUSES, 0)
        for status in db.execute(
            "SELECT status,COUNT(*) AS count FROM notification_outbox "
            "WHERE kind='campaign' AND related_id=? GROUP BY status",
            (campaign_id,),
        ):
            counts[status["status"]] = status["count"]
        counts["total"] = sum(counts.values())
        campaign["delivery_counts"] = counts
        if campaign["launched_at"] is None:
            campaign["status"] = "draft"
        elif not counts["total"] or counts["pending"] == counts["total"]:
            campaign["status"] = "queued"
        elif counts["pending"] or counts["sending"]:
            campaign["status"] = "in_progress"
        elif counts["sent"] == counts["total"]:
            campaign["status"] = "completed"
        else:
            campaign["status"] = "completed_with_issues"
        return campaign

    def campaign(self, campaign_id: str) -> dict | None:
        with self.connect() as db:
            return self._campaign(db, campaign_id)

    def campaigns(self, limit: int = 20) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Campaign limit must be between 1 and 100.")
        with self.connect() as db:
            rows = db.execute(
                "SELECT id FROM marketing_campaigns ORDER BY created_at DESC,id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._campaign(db, row["id"]) for row in rows]

    def launch_campaign(
        self,
        campaign_id: str,
        allowed_phones: set[str],
        notification_store: NotificationStore | None = None,
    ) -> dict:
        notifications = notification_store or self.notifications
        if (
            notifications.path != self.path
            if is_postgres(self.path) or is_postgres(notifications.path)
            else Path(notifications.path).resolve() != Path(self.path).resolve()
        ):
            raise Conflict("Campaign and notification stores must use the same database.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            campaign = self._campaign(db, campaign_id)
            if campaign is None:
                raise KeyError(campaign_id)
            if campaign["launched_at"] is not None:
                return campaign
            recipients = [
                row
                for row in db.execute(
                    "SELECT phone,chat_id FROM campaign_customers WHERE active=1 ORDER BY id"
                )
                if row["phone"] in allowed_phones
            ]
            if not recipients:
                raise Conflict("No active subscribed customers are in the allowed phone list.")
            for recipient in recipients:
                notifications._enqueue(
                    db,
                    f"campaign:{campaign_id}:chat:{recipient['chat_id']}",
                    recipient["chat_id"],
                    campaign["text"],
                    kind="campaign",
                    related_id=campaign_id,
                )
            campaign.pop("delivery_counts", None)
            campaign.update(
                status="queued",
                launched_at=now(),
                recipient_count=len(recipients),
            )
            db.execute(
                "UPDATE marketing_campaigns SET body=? WHERE id=?",
                (json.dumps(campaign, ensure_ascii=False, allow_nan=False), campaign_id),
            )
            return self._campaign(db, campaign_id)

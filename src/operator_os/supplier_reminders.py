"""Opted-in supplier payment reminders with durable calendar scheduling.

This module records reminders only; it neither verifies debts nor moves money.
The caller verifies Telegram's self-contact before confirming a subscription.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from string import Formatter
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .database import connect, prepare_sqlite_path
from .notification_store import NotificationStore
from .store import Conflict

KIND = "supplier_payment_reminder"
_PHONE = re.compile(r"\+[1-9][0-9]{7,14}")
_PERIOD = re.compile(r"([0-9]{4})-(0[1-9]|1[0-2])")


def utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("The scheduling time must include a timezone.")
    return value.astimezone(UTC)


def _stamp(value: datetime) -> str:
    return _aware(value).isoformat(timespec="microseconds")


def _private_id(value: str) -> bool:
    return (
        isinstance(value, str)
        and bool(re.fullmatch(r"[1-9][0-9]{0,15}", value))
        and int(value) < 2**52
    )


def _parts(period: str) -> tuple[int, int]:
    match = _PERIOD.fullmatch(period) if isinstance(period, str) else None
    if not match or int(match[1]) < 1:
        raise ValueError("A reminder period must use YYYY-MM.")
    return int(match[1]), int(match[2])


def _next(period: str) -> str:
    year, month = _parts(period)
    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    if year > 9999:
        raise ValueError("The reminder calendar exceeds the supported date range.")
    return f"{year:04d}-{month:02d}"


def month_end_due(
    period: str, timezone: str = "Asia/Kolkata", time_of_day: str = "10:00"
) -> datetime:
    """Last calendar day at the configured local time, returned timezone-aware.

    Ambiguous clocks use the first occurrence. A nonexistent local time moves
    forward across the daylight-saving gap; each calendar period remains unique.
    """
    year, month = _parts(period)
    if not isinstance(time_of_day, str) or not re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", time_of_day
    ):
        raise ValueError("The reminder time must use HH:MM in 24-hour format.")
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError("The reminder timezone is invalid.") from None
    hour, minute = map(int, time_of_day.split(":"))
    local = datetime(year, month, calendar.monthrange(year, month)[1], hour, minute, tzinfo=zone)
    return local.astimezone(UTC).astimezone(zone)


def render_message(settings, period: str) -> str:
    _parts(period)
    template = settings.telegram_supplier_reminder_message
    if not isinstance(template, str) or not template.strip():
        raise ValueError("The supplier reminder message cannot be empty.")
    try:
        for _, name, spec, conversion in Formatter().parse(template):
            if name is not None and (name != "month" or spec or conversion):
                raise ValueError("Only the plain {month} placeholder is supported.")
        text = template.format(month=period) + "\n\nSend /stop_payments to stop payment reminders."
        if len(text.encode("utf-16-le")) // 2 > 4000:
            raise ValueError("The supplier reminder message is too long for Telegram.")
    except (KeyError, IndexError, UnicodeError):
        raise ValueError("The supplier reminder message is invalid.") from None
    return text


def next_reminder_due(
    at: datetime, timezone: str = "Asia/Kolkata", time_of_day: str = "10:00"
) -> tuple[str, str]:
    """Next calendar period and UTC due time, including an exact current due time."""
    at = _aware(at)
    # Validate the timezone and clock before using either to calculate a date.
    zone = month_end_due("2000-01", timezone, time_of_day).tzinfo
    local = at.astimezone(zone)
    period = f"{local.year:04d}-{local.month:02d}"
    due = month_end_due(period, timezone, time_of_day)
    if due < at:
        period = _next(period)
        due = month_end_due(period, timezone, time_of_day)
    return period, _stamp(due)


class SupplierReminderStore:
    def __init__(self, path: str):
        self.path = str(path)
        prepare_sqlite_path(self.path)
        self.notifications = NotificationStore(self.path)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS supplier_reminder_subscribers (
                    id TEXT PRIMARY KEY, phone TEXT NOT NULL UNIQUE, chat_id TEXT NOT NULL UNIQUE,
                    bot_id TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),
                    subscribed_at TEXT NOT NULL, unsubscribed_at TEXT,
                    last_subscription_key TEXT
                );
                CREATE TABLE IF NOT EXISTS supplier_reminder_invites (
                    chat_id TEXT NOT NULL, bot_id TEXT NOT NULL, expires_at TEXT NOT NULL,
                    PRIMARY KEY(chat_id,bot_id)
                );
                CREATE TABLE IF NOT EXISTS supplier_reminder_schedules (
                    id TEXT PRIMARY KEY, phone TEXT NOT NULL UNIQUE, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS supplier_reminder_occurrences (
                    id TEXT PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,
                    schedule_id TEXT NOT NULL, phone TEXT NOT NULL, period TEXT NOT NULL,
                    due_at TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
                    notification_id TEXT UNIQUE, body TEXT NOT NULL,
                    UNIQUE(phone,period)
                );
            """)

    def connect(self):
        return connect(self.path)

    @staticmethod
    def _subscriber(row) -> dict | None:
        return {**dict(row), "active": bool(row["active"])} if row is not None else None

    def request_subscription(self, chat_id: str, bot_id: str) -> dict:
        if not _private_id(chat_id) or not _private_id(bot_id):
            raise ValueError("Supplier invitations require a private chat and valid bot ID.")
        expiry = _stamp(utcnow() + timedelta(hours=24))
        with self.connect() as db:
            db.execute(
                "INSERT INTO supplier_reminder_invites VALUES(?,?,?) "
                "ON CONFLICT(chat_id,bot_id) DO UPDATE SET expires_at=excluded.expires_at",
                (chat_id, bot_id, expiry),
            )
        return {"chat_id": chat_id, "bot_id": bot_id, "expires_at": expiry}

    def has_subscription_request(self, chat_id: str, bot_id: str) -> bool:
        with self.connect() as db:
            row = db.execute(
                "SELECT expires_at FROM supplier_reminder_invites WHERE chat_id=? AND bot_id=?",
                (chat_id, bot_id),
            ).fetchone()
            return row is not None and row["expires_at"] > _stamp(utcnow())

    def cancel_subscription_request(self, chat_id: str, bot_id: str | None = None) -> None:
        with self.connect() as db:
            if bot_id is None:
                db.execute("DELETE FROM supplier_reminder_invites WHERE chat_id=?", (chat_id,))
            else:
                db.execute(
                    "DELETE FROM supplier_reminder_invites WHERE chat_id=? AND bot_id=?",
                    (chat_id, bot_id),
                )

    def subscribe(
        self, phone: str, chat_id: str, *, bot_id: str, request_key: str | None = None
    ) -> dict:
        if not isinstance(phone, str) or not _PHONE.fullmatch(phone):
            raise ValueError("Supplier phone must use E.164 format.")
        if not _private_id(chat_id) or not _private_id(bot_id):
            raise ValueError("Supplier subscription requires a private chat and valid bot ID.")
        if request_key is not None and (
            not isinstance(request_key, str) or not request_key.strip() or len(request_key) > 256
        ):
            raise ValueError("Subscription request key must contain 1 to 256 characters.")
        now = _stamp(utcnow())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM supplier_reminder_subscribers WHERE phone=? OR chat_id=?",
                (phone, chat_id),
            ).fetchall()
            if any(row["phone"] != phone or row["chat_id"] != chat_id for row in rows):
                raise Conflict(
                    "This supplier phone or chat is already linked to a different contact."
                )
            if (
                rows
                and rows[0]["active"]
                and rows[0]["bot_id"] == bot_id
                and request_key is not None
                and rows[0]["last_subscription_key"] == request_key
            ):
                return self._subscriber(rows[0])
            invite = db.execute(
                "SELECT expires_at FROM supplier_reminder_invites WHERE chat_id=? AND bot_id=?",
                (chat_id, bot_id),
            ).fetchone()
            if invite is None or invite["expires_at"] <= now:
                raise Conflict(
                    "Request supplier payment reminders first, then share your own contact using the button."
                )
            if rows:
                subscribed_at = (
                    rows[0]["subscribed_at"]
                    if rows[0]["active"] and rows[0]["bot_id"] == bot_id
                    else now
                )
                db.execute(
                    "UPDATE supplier_reminder_subscribers SET active=1,bot_id=?,subscribed_at=?,unsubscribed_at=NULL,last_subscription_key=? WHERE id=?",
                    (bot_id, subscribed_at, request_key, rows[0]["id"]),
                )
            else:
                db.execute(
                    "INSERT INTO supplier_reminder_subscribers(id,phone,chat_id,bot_id,active,subscribed_at,last_subscription_key) VALUES(?,?,?,?,1,?,?)",
                    (str(uuid4()), phone, chat_id, bot_id, now, request_key),
                )
            db.execute(
                "DELETE FROM supplier_reminder_invites WHERE chat_id=? AND bot_id=?",
                (chat_id, bot_id),
            )
            return self._subscriber(
                db.execute(
                    "SELECT * FROM supplier_reminder_subscribers WHERE chat_id=?", (chat_id,)
                ).fetchone()
            )

    def unsubscribe(self, chat_id: str) -> dict | None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE supplier_reminder_subscribers SET active=0,unsubscribed_at=?,last_subscription_key=NULL WHERE chat_id=?",
                (_stamp(utcnow()), chat_id),
            )
            db.execute("DELETE FROM supplier_reminder_invites WHERE chat_id=?", (chat_id,))
            self.notifications._cancel_pending(db, chat_id, kind=KIND)
            return self._subscriber(
                db.execute(
                    "SELECT * FROM supplier_reminder_subscribers WHERE chat_id=?", (chat_id,)
                ).fetchone()
            )

    def subscriber_by_chat(self, chat_id: str) -> dict | None:
        with self.connect() as db:
            return self._subscriber(
                db.execute(
                    "SELECT * FROM supplier_reminder_subscribers WHERE chat_id=?", (chat_id,)
                ).fetchone()
            )

    def subscribers(self) -> list[dict]:
        with self.connect() as db:
            return [
                self._subscriber(row)
                for row in db.execute(
                    "SELECT * FROM supplier_reminder_subscribers ORDER BY subscribed_at,id"
                )
            ]

    @staticmethod
    def _save_schedule(db, schedule: dict) -> None:
        db.execute(
            "UPDATE supplier_reminder_schedules SET body=? WHERE id=?",
            (json.dumps(schedule), schedule["id"]),
        )

    @staticmethod
    def _event_key(phone: str, period: str) -> str:
        return f"supplier-payment-reminder:{hashlib.sha256(phone.encode()).hexdigest()}:{period}"

    def _occurrence(
        self,
        db,
        schedule: dict,
        period: str,
        due_at: str,
        *,
        status: str,
        reason: str,
        at: datetime,
        chat_id: str | None = None,
        notification_id: str | None = None,
    ) -> dict:
        existing = db.execute(
            "SELECT body FROM supplier_reminder_occurrences WHERE phone=? AND period=?",
            (schedule["phone"], period),
        ).fetchone()
        if existing:
            return json.loads(existing["body"])
        item = {
            "id": str(uuid4()),
            "event_key": self._event_key(schedule["phone"], period),
            "schedule_id": schedule["id"],
            "phone": schedule["phone"],
            "period": period,
            "due_at": due_at,
            "status": status,
            "reason": reason,
            "chat_id": chat_id,
            "notification_id": notification_id,
            "created_at": _stamp(at),
        }
        db.execute(
            "INSERT INTO supplier_reminder_occurrences(id,event_key,schedule_id,phone,period,due_at,status,reason,notification_id,body) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                item["id"],
                item["event_key"],
                schedule["id"],
                schedule["phone"],
                period,
                due_at,
                status,
                reason,
                notification_id,
                json.dumps(item),
            ),
        )
        return item

    def _skip_before(self, db, schedule: dict, next_period: str, reason: str, at: datetime) -> None:
        period = schedule["next_period"]
        while period < next_period:
            due = _stamp(month_end_due(period, schedule["timezone"], schedule["time_of_day"]))
            self._occurrence(db, schedule, period, due, status="skipped", reason=reason, at=at)
            period = _next(period)

    def _cancel_schedule_pending(self, db, schedule: dict) -> None:
        rows = db.execute(
            "SELECT DISTINCT chat_id FROM notification_outbox WHERE kind=? AND related_id=? AND status='pending'",
            (KIND, schedule["id"]),
        ).fetchall()
        for row in rows:
            self.notifications._cancel_pending(
                db, row["chat_id"], kind=KIND, related_id=schedule["id"]
            )

    def sync_and_schedule(self, settings, at: datetime | None = None) -> list[dict]:
        """Synchronize configured phones and atomically queue eligible month-end jobs."""
        at = _aware(at if at is not None else utcnow())
        timezone = settings.telegram_supplier_reminder_timezone
        time_of_day = settings.telegram_supplier_reminder_time
        period_now, first_due = next_reminder_due(at, timezone, time_of_day)
        render_message(settings, period_now)
        allowed = set(settings.telegram_allowed_supplier_phones)
        if any(not isinstance(phone, str) or not _PHONE.fullmatch(phone) for phone in allowed):
            raise ValueError("Configured supplier phones must use E.164 format.")
        enabled = bool(settings.telegram_supplier_reminders_enabled)
        queued = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            schedules = {
                row["phone"]: json.loads(row["body"])
                for row in db.execute("SELECT phone,body FROM supplier_reminder_schedules")
            }
            for phone in sorted(allowed - schedules.keys()):
                schedule = {
                    "id": str(uuid4()),
                    "phone": phone,
                    "status": "active" if enabled else "paused",
                    "pause_reason": None if enabled else "reminders_disabled",
                    "next_period": period_now,
                    "next_due": first_due,
                    "timezone": timezone,
                    "time_of_day": time_of_day,
                    "created_at": _stamp(at),
                    "updated_at": _stamp(at),
                }
                db.execute(
                    "INSERT INTO supplier_reminder_schedules VALUES(?,?,?)",
                    (schedule["id"], phone, json.dumps(schedule)),
                )
                schedules[phone] = schedule
            for phone, schedule in schedules.items():
                if not enabled or phone not in allowed:
                    schedule.update(
                        status="paused",
                        pause_reason="reminders_disabled" if not enabled else "phone_removed",
                        updated_at=_stamp(at),
                    )
                    self._cancel_schedule_pending(db, schedule)
                    self._save_schedule(db, schedule)
                    continue
                calendar_changed = (
                    schedule["timezone"] != timezone or schedule["time_of_day"] != time_of_day
                )
                if schedule["status"] == "paused" or calendar_changed:
                    self._cancel_schedule_pending(db, schedule)
                    self._skip_before(
                        db,
                        schedule,
                        period_now,
                        "schedule_was_paused"
                        if schedule["status"] == "paused"
                        else "schedule_reconfigured",
                        at,
                    )
                    schedule.update(next_period=period_now, next_due=first_due)
                schedule.update(
                    status="active",
                    pause_reason=None,
                    timezone=timezone,
                    time_of_day=time_of_day,
                    updated_at=_stamp(at),
                )
                local = at.astimezone(ZoneInfo(timezone))
                latest_period = f"{local.year:04d}-{local.month:02d}"
                latest_due = month_end_due(latest_period, timezone, time_of_day)
                if latest_due > at:
                    year, month = local.year, local.month
                    year, month = (year - 1, 12) if month == 1 else (year, month - 1)
                    latest_period = f"{year:04d}-{month:02d}"
                while datetime.fromisoformat(schedule["next_due"]) <= at:
                    period, due_at = schedule["next_period"], schedule["next_due"]
                    exists = db.execute(
                        "SELECT 1 FROM supplier_reminder_occurrences WHERE phone=? AND period=?",
                        (phone, period),
                    ).fetchone()
                    if not exists:
                        subscriber = self._subscriber(
                            db.execute(
                                "SELECT * FROM supplier_reminder_subscribers WHERE phone=?",
                                (phone,),
                            ).fetchone()
                        )
                        reason = None
                        if period != latest_period:
                            reason = "not_most_recent_missed_period"
                        elif at - datetime.fromisoformat(due_at) > timedelta(days=7):
                            reason = "catchup_window_expired"
                        elif subscriber is None or not subscriber["active"]:
                            reason = "not_subscribed"
                        elif subscriber["subscribed_at"] > due_at:
                            reason = "subscribed_after_due"
                        if reason:
                            self._occurrence(
                                db,
                                schedule,
                                period,
                                due_at,
                                status="skipped",
                                reason=reason,
                                at=at,
                                chat_id=subscriber["chat_id"] if subscriber else None,
                            )
                        else:
                            job = self.notifications._enqueue(
                                db,
                                self._event_key(phone, period),
                                subscriber["chat_id"],
                                render_message(settings, period),
                                kind=KIND,
                                due_at=due_at,
                                related_id=schedule["id"],
                            )
                            self._occurrence(
                                db,
                                schedule,
                                period,
                                due_at,
                                status="queued",
                                reason="scheduled",
                                at=at,
                                chat_id=subscriber["chat_id"],
                                notification_id=job["id"],
                            )
                            queued.append(job)
                    schedule["next_period"] = _next(period)
                    schedule["next_due"] = _stamp(
                        month_end_due(schedule["next_period"], timezone, time_of_day)
                    )
                self._save_schedule(db, schedule)
        return queued

    def can_send(self, notification: dict, settings, at: datetime | None = None) -> bool:
        at = _aware(at if at is not None else utcnow())
        if not settings.telegram_supplier_reminders_enabled or notification.get("kind") != KIND:
            return False
        with self.connect() as db:
            row = db.execute(
                "SELECT body FROM supplier_reminder_occurrences WHERE notification_id=?",
                (notification.get("id"),),
            ).fetchone()
            if row is None:
                return False
            occurrence = json.loads(row["body"])
            schedule_row = db.execute(
                "SELECT body FROM supplier_reminder_schedules WHERE id=?",
                (occurrence["schedule_id"],),
            ).fetchone()
            if schedule_row is None:
                return False
            schedule = json.loads(schedule_row["body"])
            if (
                schedule["status"] != "active"
                or schedule["timezone"] != settings.telegram_supplier_reminder_timezone
                or schedule["time_of_day"] != settings.telegram_supplier_reminder_time
                or _stamp(
                    month_end_due(
                        occurrence["period"],
                        schedule["timezone"],
                        schedule["time_of_day"],
                    )
                )
                != occurrence["due_at"]
            ):
                return False
            subscriber = self._subscriber(
                db.execute(
                    "SELECT * FROM supplier_reminder_subscribers WHERE phone=?",
                    (occurrence["phone"],),
                ).fetchone()
            )
            due = datetime.fromisoformat(occurrence["due_at"])
            token = getattr(settings, "telegram_bot_token", "")
            configured_bot = token.partition(":")[0] if token else None
            return bool(
                occurrence["status"] == "queued"
                and occurrence["phone"] in settings.telegram_allowed_supplier_phones
                and occurrence["schedule_id"] == notification.get("related_id")
                and occurrence["chat_id"] == notification.get("chat_id")
                and occurrence["event_key"] == notification.get("event_key")
                and subscriber
                and subscriber["active"]
                and subscriber["chat_id"] == occurrence["chat_id"]
                and subscriber["subscribed_at"] <= occurrence["due_at"]
                and (configured_bot is None or subscriber["bot_id"] == configured_bot)
                and due <= at <= due + timedelta(days=7)
            )

    def schedules(self) -> list[dict]:
        with self.connect() as db:
            return [
                json.loads(row["body"])
                for row in db.execute("SELECT body FROM supplier_reminder_schedules ORDER BY phone")
            ]

    def occurrences(self, limit: int = 50) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Occurrence limit must be between 1 and 1000.")
        with self.connect() as db:
            rows = db.execute(
                "SELECT o.body,n.status AS delivery_status FROM supplier_reminder_occurrences o "
                "LEFT JOIN notification_outbox n ON n.id=o.notification_id ORDER BY o.due_at DESC,o.rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {**json.loads(row["body"]), "delivery_status": row["delivery_status"]}
                for row in rows
            ]

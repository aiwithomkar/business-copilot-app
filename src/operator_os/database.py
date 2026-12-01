"""Shared SQLite/Postgres transactions without changing persisted application JSON.

Postgres schema changes are explicit migrations. Runtime constructor DDL merely
checks that migration 001 was applied. Single-shop writes retain SQLite's
serialized transaction semantics; external network calls remain outside them.
"""

from __future__ import annotations

import fcntl
import hashlib
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .errors import ConfigurationError

SCHEMA_VERSION = "001"
_WRITE_LOCK = int.from_bytes(hashlib.sha256(b"operator_os:write:v1").digest()[:8], signed=True)
_WORKER_LOCK = int.from_bytes(hashlib.sha256(b"operator_os:telegram:v1").digest()[:8], signed=True)
_POOLS = {}
_POOL_MUTEX = threading.Lock()


class DatabaseError(ConfigurationError):
    """A deliberately sanitized database failure, safe for API responses."""


def is_postgres(target: str) -> bool:
    return isinstance(target, str) and target.lower().startswith(("postgresql://", "postgres://"))


def prepare_sqlite_path(target: str) -> None:
    if not is_postgres(target):
        Path(target).parent.mkdir(parents=True, exist_ok=True)


def _drivers():
    try:
        import psycopg
        import psycopg_pool
        from psycopg.rows import dict_row
    except ImportError:
        raise DatabaseError(
            "Postgres support requires the installed psycopg dependencies."
        ) from None
    return psycopg, psycopg_pool, dict_row


def _options(target: str) -> dict:
    try:
        parsed = urlsplit(target)
        hostname = parsed.hostname
        _ = parsed.port  # Force validation of a malformed port without exposing the URL.
        if not hostname or not parsed.path or parsed.fragment:
            raise ValueError
    except ValueError:
        raise DatabaseError("The Postgres database URL is invalid.") from None
    return {
        "connect_timeout": 10,
        "prepare_threshold": None,
        "sslmode": "disable" if hostname in {"127.0.0.1", "localhost", "::1"} else "require",
    }


def _pool(target: str):
    psycopg, psycopg_pool, dict_row = _drivers()
    with _POOL_MUTEX:
        pool = _POOLS.get(target)
        if pool is None:
            # Pool background errors must not log connection strings or details.
            class RedactedConnection(psycopg.Connection):
                @classmethod
                def connect(cls, *args, **kwargs):
                    try:
                        return super().connect(*args, **kwargs)
                    except psycopg.Error:
                        raise psycopg.OperationalError("Postgres connection unavailable.") from None

            pool = psycopg_pool.ConnectionPool(
                conninfo=target,
                connection_class=RedactedConnection,
                kwargs={**_options(target), "row_factory": dict_row},
                min_size=0,
                max_size=4,
                timeout=10,
                max_waiting=32,
                reconnect_timeout=10,
                name="operator-os-" + hashlib.sha256(target.encode()).hexdigest()[:8],
                open=False,
            )
            pool.open()
            _POOLS[target] = pool
        return pool


def close_pools() -> None:
    with _POOL_MUTEX:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        pool.close()


# Exact known constructor statements, normalized only outside quoted literals.
_EXPECTED_DDL = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS suppliers (id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls (
 id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE,
 idempotency_key TEXT NOT NULL UNIQUE, execution_id TEXT UNIQUE, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notification_outbox (
 id TEXT PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, chat_id TEXT NOT NULL,
 kind TEXT NOT NULL, related_id TEXT, status TEXT NOT NULL CHECK(status IN (
 'pending','sending','sent','failed','delivery_unknown','cancelled')),
 due_at TEXT NOT NULL, claimed_at TEXT, claim_token TEXT, created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, request_fingerprint TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS notification_due ON notification_outbox(status, due_at);
CREATE INDEX IF NOT EXISTS notification_related ON notification_outbox(kind, related_id, chat_id, status);
CREATE TABLE IF NOT EXISTS notification_offsets (
 bot_id TEXT PRIMARY KEY, offset INTEGER NOT NULL CHECK(offset >= 0), updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS campaign_customers (
 id TEXT PRIMARY KEY, phone TEXT NOT NULL UNIQUE, chat_id TEXT NOT NULL UNIQUE,
 active INTEGER NOT NULL CHECK(active IN (0,1)), subscribed_at TEXT NOT NULL, unsubscribed_at TEXT);
CREATE TABLE IF NOT EXISTS marketing_campaigns (
 id TEXT PRIMARY KEY, created_at TEXT NOT NULL, creation_key TEXT, request_fingerprint TEXT, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS campaign_subscription_requests (
 chat_id TEXT NOT NULL, bot_id TEXT NOT NULL, expires_at TEXT NOT NULL, PRIMARY KEY(chat_id,bot_id));
CREATE TABLE IF NOT EXISTS supplier_reminder_subscribers (
 id TEXT PRIMARY KEY, phone TEXT NOT NULL UNIQUE, chat_id TEXT NOT NULL UNIQUE,
 bot_id TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),
 subscribed_at TEXT NOT NULL, unsubscribed_at TEXT, last_subscription_key TEXT);
CREATE TABLE IF NOT EXISTS supplier_reminder_invites (
 chat_id TEXT NOT NULL, bot_id TEXT NOT NULL, expires_at TEXT NOT NULL, PRIMARY KEY(chat_id,bot_id));
CREATE TABLE IF NOT EXISTS supplier_reminder_schedules (
 id TEXT PRIMARY KEY, phone TEXT NOT NULL UNIQUE, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS supplier_reminder_occurrences (
 id TEXT PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, schedule_id TEXT NOT NULL,
 phone TEXT NOT NULL, period TEXT NOT NULL, due_at TEXT NOT NULL,
 status TEXT NOT NULL, reason TEXT NOT NULL, notification_id TEXT UNIQUE,
 body TEXT NOT NULL, UNIQUE(phone,period));
"""


def _normalize(sql: str) -> str:
    return "".join(re.findall(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|[^\s]", sql)).lower()


_KNOWN_DDL = {_normalize(statement) for statement in _EXPECTED_DDL.split(";") if statement.strip()}


def _translate(sql: str) -> str:
    # These stores issue static SQL. Respect SQL literals/identifiers while
    # translating placeholders and SQLite's implicit insertion-order column.
    pieces = re.split(r"('(?:[^']|'')*'|\"(?:[^\"]|\"\")*\")", sql)
    for index in range(0, len(pieces), 2):
        pieces[index] = re.sub(r"\browid\b", "_row_order", pieces[index], flags=re.IGNORECASE)
        # This existing SQLite column is a Postgres reserved word. SQL pagination
        # uses uppercase OFFSET; application column references are lowercase.
        pieces[index] = re.sub(r"\boffset\b", '"offset"', pieces[index])
        pieces[index] = pieces[index].replace("%", "%%").replace("?", "%s")
    # Psycopg's parameter syntax also interprets percent signs in SQL literals.
    for index in range(1, len(pieces), 2):
        pieces[index] = pieces[index].replace("%", "%%")
    return "".join(pieces)


class PostgresConnection:
    def __init__(self, connection):
        self._connection = connection
        self._write_locked = False

    @property
    def in_transaction(self) -> bool:
        psycopg, _, _ = _drivers()
        return self._connection.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS

    def _lock(self):
        if not self._write_locked:
            result = self._connection.execute("SELECT pg_advisory_xact_lock(%s)", (_WRITE_LOCK,))
            self._write_locked = True
            return result
        return None

    def execute(self, sql: str, params=()):
        psycopg, _, _ = _drivers()
        statement = sql.strip().rstrip(";").strip()
        try:
            if statement.upper() == "BEGIN IMMEDIATE":
                return self._lock()
            keyword = statement.split(None, 1)[0].upper() if statement else ""
            if keyword in {"PRAGMA", "BEGIN", "COMMIT", "ROLLBACK", "CREATE", "ALTER", "DROP"}:
                raise DatabaseError("Runtime database DDL or transaction control is not supported.")
            if keyword in {"INSERT", "UPDATE", "DELETE", "REPLACE", "WITH", "TRUNCATE"}:
                self._lock()
            return self._connection.execute(_translate(sql), params)
        except psycopg.Error:
            raise DatabaseError(
                "The database operation failed; no automatic retry was attempted."
            ) from None

    def executescript(self, sql: str) -> None:
        statements = [_normalize(item) for item in sql.split(";") if item.strip()]
        if not statements or any(item not in _KNOWN_DDL for item in statements):
            raise DatabaseError(
                "An unsupported constructor schema was requested; apply a migration."
            )
        psycopg, _, _ = _drivers()
        try:
            row = self._connection.execute(
                "SELECT version FROM operator_os.schema_migrations WHERE version=%s",
                (SCHEMA_VERSION,),
            ).fetchone()
        except psycopg.Error:
            raise DatabaseError(
                "Apply the Operator OS Postgres migration before starting the app."
            ) from None
        if row is None:
            raise DatabaseError("Apply the Operator OS Postgres migration before starting the app.")


@contextmanager
def connect(target: str):
    if not is_postgres(target):
        connection = sqlite3.connect(target, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()
        return
    psycopg, psycopg_pool, _ = _drivers()
    try:
        with _pool(target).connection() as connection:
            with connection.transaction():
                connection.execute("SET LOCAL search_path TO operator_os, pg_catalog")
                connection.execute("SET LOCAL lock_timeout TO '10s'")
                connection.execute("SET LOCAL statement_timeout TO '30s'")
                yield PostgresConnection(connection)
    except (
        psycopg.Error,
        psycopg_pool.PoolTimeout,
        psycopg_pool.PoolClosed,
        psycopg_pool.TooManyRequests,
    ):
        raise DatabaseError(
            "The database is unavailable; no automatic retry was attempted."
        ) from None


class _LocalWorkerGuard:
    def check(self) -> None:
        return None


class _PostgresWorkerGuard:
    def __init__(self, connection):
        self._connection = connection

    def check(self) -> None:
        psycopg, _, _ = _drivers()
        try:
            # Do not reacquire: advisory locks are reentrant, masking an unlock.
            row = self._connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks "
                "WHERE locktype='advisory' AND pid=pg_backend_pid() AND granted "
                "AND classid=%s::oid AND objid=%s::oid AND objsubid=1) AS held",
                ((_WORKER_LOCK >> 32) & 0xFFFFFFFF, _WORKER_LOCK & 0xFFFFFFFF),
            ).fetchone()
            if not row or not row["held"]:
                raise DatabaseError("The Telegram worker database lock was lost.")
        except psycopg.Error:
            raise DatabaseError("The Telegram worker database session was lost.") from None


@contextmanager
def worker_lock(target: str, local_path: str | Path):
    if not is_postgres(target):
        lock_path = Path(local_path)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
                return
            try:
                yield _LocalWorkerGuard()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
        return
    psycopg, _, dict_row = _drivers()
    options = _options(target)
    if urlsplit(target).port == 6543:
        raise DatabaseError("The Telegram worker requires a direct or session-pooler database URL.")
    try:
        with psycopg.connect(
            target, **options, row_factory=dict_row, autocommit=True
        ) as connection:
            connection.execute("SET statement_timeout TO '10s'")
            row = connection.execute(
                "SELECT pg_try_advisory_lock(%s) AS acquired", (_WORKER_LOCK,)
            ).fetchone()
            if not row["acquired"]:
                yield None
                return
            try:
                yield _PostgresWorkerGuard(connection)
            finally:
                # Closing this dedicated session always releases the lock,
                # including when the body failed. Never return it to a pool.
                connection.close()
    except psycopg.Error:
        raise DatabaseError("The Telegram worker database session is unavailable.") from None

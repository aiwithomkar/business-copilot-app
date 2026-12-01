"""Verify or atomically migrate the complete local Operator OS database to Postgres."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from .config import Settings
from .database import connect

TABLES = {
    "suppliers": ("id", "body"),
    "orders": ("id", "body"),
    "calls": ("id", "order_id", "idempotency_key", "execution_id", "body"),
    "events": ("id", "call_id", "at", "kind", "detail"),
    "notification_outbox": (
        "id",
        "event_key",
        "chat_id",
        "kind",
        "related_id",
        "status",
        "due_at",
        "claimed_at",
        "claim_token",
        "created_at",
        "updated_at",
        "request_fingerprint",
        "body",
    ),
    "notification_offsets": ("bot_id", "offset", "updated_at"),
    "campaign_customers": ("id", "phone", "chat_id", "active", "subscribed_at", "unsubscribed_at"),
    "marketing_campaigns": ("id", "created_at", "creation_key", "request_fingerprint", "body"),
    "campaign_subscription_requests": ("chat_id", "bot_id", "expires_at"),
    "supplier_reminder_subscribers": (
        "id",
        "phone",
        "chat_id",
        "bot_id",
        "active",
        "subscribed_at",
        "unsubscribed_at",
        "last_subscription_key",
    ),
    "supplier_reminder_invites": ("chat_id", "bot_id", "expires_at"),
    "supplier_reminder_schedules": ("id", "phone", "body"),
    "supplier_reminder_occurrences": (
        "id",
        "event_key",
        "schedule_id",
        "phone",
        "period",
        "due_at",
        "status",
        "reason",
        "notification_id",
        "body",
    ),
}
ORDERED_TABLES = {"calls", "notification_outbox", "supplier_reminder_occurrences"}


class MigrationError(Exception):
    """A safe error that never includes a DSN or database row."""


@contextmanager
def source_snapshot(source: str, backup_dir: Path | None = None):
    path = Path(source).resolve()
    if not path.is_file():
        raise MigrationError("The configured SQLite source file does not exist.")
    backup_path = None
    snapshot = None
    original = None
    try:
        original = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        if backup_dir is not None:
            backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            name = f"operator-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex}.sqlite3"
            backup_path = backup_dir / name
            descriptor = os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.close(descriptor)
            snapshot = sqlite3.connect(backup_path)
        else:
            snapshot = sqlite3.connect(":memory:")
        original.backup(snapshot)
        original.close()
        original = None
        snapshot.row_factory = sqlite3.Row
        snapshot.execute("PRAGMA query_only=ON")
        yield snapshot, backup_path
    finally:
        if original is not None:
            original.close()
        if snapshot is not None:
            snapshot.close()


def _source_rows(db: sqlite3.Connection) -> dict[str, list[dict]]:
    names = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
        )
    }
    if names != set(TABLES):
        raise MigrationError("SQLite must contain exactly the 13 expected Operator OS tables.")
    result = {}
    for table, columns in TABLES.items():
        actual = {row["name"] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if actual != set(columns):
            raise MigrationError(f"SQLite schema mismatch in {table}; update its schema first.")
        selection = ",".join(f'"{column}"' for column in columns)
        if table in ORDERED_TABLES:
            selection += ',rowid AS "_row_order"'
        result[table] = [dict(row) for row in db.execute(f'SELECT {selection} FROM "{table}"')]
    return result


def _target_rows(db) -> dict[str, list[dict]]:
    schema = {}
    for row in db.execute(
        "SELECT table_name,column_name FROM information_schema.columns "
        "WHERE table_schema=? AND table_name<>? ORDER BY table_name,ordinal_position",
        ("operator_os", "schema_migrations"),
    ):
        schema.setdefault(row["table_name"], set()).add(row["column_name"])
    if set(schema) != set(TABLES):
        raise MigrationError("Apply the canonical 13-table operator_os schema before migration.")
    if (
        db.execute(
            "SELECT version FROM operator_os.schema_migrations WHERE version=?", ("001",)
        ).fetchone()
        is None
    ):
        raise MigrationError("The target Operator OS migration version is not supported.")
    result = {}
    for table, columns in TABLES.items():
        ordered_columns = columns + (("_row_order",) if table in ORDERED_TABLES else ())
        if schema[table] != set(ordered_columns):
            raise MigrationError(f"Postgres schema mismatch in {table}; migration refused.")
        selection = ",".join(f'"{column}"' for column in ordered_columns)
        result[table] = list(db.execute(f'SELECT {selection} FROM operator_os."{table}"'))
    return result


def _digest(columns: tuple[str, ...], rows: list[dict]) -> str:
    encoded = []
    for row in rows:
        values = [row[column] for column in columns]
        if any(value is not None and type(value) not in (str, int) for value in values):
            raise MigrationError("A source or target value has an unsupported database type.")
        encoded.append(
            json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
    digest = hashlib.sha256()
    digest.update(json.dumps(columns, separators=(",", ":")).encode("ascii"))
    for item in sorted(encoded):
        digest.update(len(item).to_bytes(8, "big"))
        digest.update(item)
    return digest.hexdigest()


def fingerprints(tables: dict[str, list[dict]]) -> dict[str, dict]:
    result = {}
    for table, columns in TABLES.items():
        rows = tables[table]
        summary = {"count": len(rows), "sha256": _digest(columns, rows)}
        if table in ORDERED_TABLES:
            summary["order_sha256"] = _digest(("id", "_row_order"), rows)
        result[table] = summary
    return result


def _report(source: dict, target: dict, *, status: str, backup_path: Path | None) -> dict:
    return {
        "status": status,
        "matches": source == target,
        "backup_file": str(backup_path) if backup_path is not None else None,
        "tables": {
            table: {
                "source": source[table],
                "target": target[table],
                "matches": source[table] == target[table],
            }
            for table in TABLES
        },
        "runtime_configuration_changed": False,
    }


def _insert(db, rows: dict[str, list[dict]]) -> None:
    for table, original_columns in TABLES.items():
        columns = original_columns + (("_row_order",) if table in ORDERED_TABLES else ())
        column_sql = ",".join(f'"{column}"' for column in columns)
        placeholders = ",".join("?" for _ in columns)
        for row in rows[table]:
            db.execute(
                f'INSERT INTO operator_os."{table}" ({column_sql}) VALUES ({placeholders})',
                tuple(row[column] for column in columns),
            )


def _advance_sequences(db, rows: dict[str, list[dict]]) -> None:
    # The runtime role has UPDATE on these sequences, but no table ownership or
    # DDL rights. setval() is not transactional, so only do this after full row
    # verification in an import that started with empty application tables.
    # A later rollback may leave sequence gaps; it cannot duplicate existing IDs.
    for table, column in [("events", "id")] + [(t, "_row_order") for t in sorted(ORDERED_TABLES)]:
        maximum = max((row[column] for row in rows[table]), default=0)
        if type(maximum) is not int or maximum >= 2**63 - 1:
            raise MigrationError("A source identity value cannot be advanced safely.")
        db.execute(
            "SELECT setval(pg_get_serial_sequence(?, ?), ?, ?)",
            (f"operator_os.{table}", column, max(1, maximum), maximum > 0),
        )


def synchronize(
    source: str, target: str, *, importing: bool = False, backup_dir: Path | None = None
) -> dict:
    if not isinstance(target, str) or not target.startswith(("postgres://", "postgresql://")):
        raise MigrationError("Set OPERATOR_DATABASE_URL to the target Postgres connection string.")
    destination = (backup_dir or Path(".data/backups")) if importing else None
    with source_snapshot(source, destination) as (snapshot, backup_path):
        rows = _source_rows(snapshot)
        source_summary = fingerprints(rows)
        with connect(target) as db:
            if importing:
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            target_rows = _target_rows(db)
            if importing:
                # Block non-cooperating writers as well as the backend's mutex.
                names = ",".join(f'operator_os."{table}"' for table in TABLES)
                db.execute(f"LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE")
                target_rows = _target_rows(db)
            target_summary = fingerprints(target_rows)
            if not importing:
                status = "matches" if source_summary == target_summary else "different"
                return _report(source_summary, target_summary, status=status, backup_path=None)
            if source_summary == target_summary:
                return _report(
                    source_summary,
                    target_summary,
                    status="already_matches",
                    backup_path=backup_path,
                )
            if any(target_rows.values()):
                raise MigrationError(
                    "The target contains differing application data. Nothing was imported; "
                    "use --check to inspect counts and hashes."
                )
            _insert(db, rows)
            verified = fingerprints(_target_rows(db))
            if verified != source_summary:
                raise MigrationError(
                    "Imported counts or hashes differ; the transaction was rolled back."
                )
            _advance_sequences(db, rows)
            result = _report(source_summary, verified, status="imported", backup_path=backup_path)
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check", action="store_true", help="Compare counts and hashes without writes."
    )
    mode.add_argument(
        "--import",
        dest="importing",
        action="store_true",
        help="Back up and import into an empty target.",
    )
    parser.add_argument("--backup-dir", type=Path, default=Path(".data/backups"))
    args = parser.parse_args(argv)
    try:
        settings = Settings(_env_file=".env")
        result = synchronize(
            settings.operator_db_path,
            settings.operator_database_url,
            importing=args.importing,
            backup_dir=args.backup_dir,
        )
    except MigrationError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ValidationError:
        print(
            "Invalid environment configuration; check settings without sharing their values.",
            file=sys.stderr,
        )
        return 1
    except Exception:
        # Drivers and filesystem errors can include credentials or source data.
        # A lost connection during COMMIT leaves the outcome uncertain: check,
        # rather than claiming rollback or automatically retrying the import.
        print(
            "Migration could not be verified. Run --check before retrying; no runtime setting was changed.",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["matches"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

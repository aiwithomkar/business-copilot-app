"""Add missing SQLite rows to an existing Supabase database without overwriting data.

Run only with all local application writers stopped. Unlike the empty-target
importer, this operation preserves cloud-only rows and refuses conflicting data.
It never dispatches calls or sends notifications.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .config import Settings
from .database import close_pools, connect, is_postgres
from .supabase_sync import ORDERED_TABLES, TABLES, MigrationError, source_snapshot

WORKSPACE_COLUMNS = ("id", "revision", "updated_at", "data_source", "body")
COLUMNS = {
    **TABLES,
    "dashboard_workspace": WORKSPACE_COLUMNS,
    "voice_campaign_requests": ("request_key", "request_fingerprint", "created_at", "body"),
}
REQUIRED_TABLES = set(TABLES)
PRIMARY_KEYS = {
    "voice_campaign_requests": ("request_key",),
    "notification_offsets": ("bot_id",),
    "campaign_subscription_requests": ("chat_id", "bot_id"),
    "supplier_reminder_invites": ("chat_id", "bot_id"),
}
UNIQUE_KEYS = {
    "calls": [("order_id",), ("idempotency_key",), ("execution_id",)],
    "notification_outbox": [("event_key",)],
    "campaign_customers": [("phone",), ("chat_id",)],
    "marketing_campaigns": [("creation_key",)],
    "supplier_reminder_subscribers": [("phone",), ("chat_id",)],
    "supplier_reminder_schedules": [("phone",)],
    "supplier_reminder_occurrences": [("event_key",), ("notification_id",), ("phone", "period")],
}


def _key(table: str, row: dict) -> tuple:
    return tuple(row[column] for column in PRIMARY_KEYS.get(table, ("id",)))


def _values(table: str, row: dict) -> tuple:
    return tuple(row[column] for column in COLUMNS[table])


def _fingerprint(table: str, rows: list[dict]) -> str:
    records = sorted(json.dumps(_values(table, row), ensure_ascii=False) for row in rows)
    return hashlib.sha256(json.dumps(records, ensure_ascii=False).encode()).hexdigest()


def _validate_tables(names: set[str]) -> None:
    if not REQUIRED_TABLES <= names or names - COLUMNS.keys():
        raise MigrationError("Unexpected application tables; additive merge refused.")


def _source_rows(db) -> dict[str, list[dict]]:
    names = {row["name"] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"
    )}
    _validate_tables(names)
    result = {}
    for table in sorted(names):
        actual = {row["name"] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if actual != set(COLUMNS[table]):
            raise MigrationError(f"Unexpected source schema in {table}; merge refused.")
        selected = ",".join(f'"{column}"' for column in COLUMNS[table])
        if table in ORDERED_TABLES:
            selected += ',rowid AS "_row_order"'
        result[table] = [dict(row) for row in db.execute(f'SELECT {selected} FROM "{table}"')]
    return result


def _target_rows(db) -> dict[str, list[dict]]:
    schema = {}
    for row in db.execute(
        "SELECT table_name,column_name FROM information_schema.columns "
        "WHERE table_schema=? AND table_name<>? ORDER BY table_name,ordinal_position",
        ("operator_os", "schema_migrations"),
    ):
        schema.setdefault(row["table_name"], set()).add(row["column_name"])
    _validate_tables(set(schema))
    result = {}
    for table in sorted(schema):
        columns = COLUMNS[table] + (("_row_order",) if table in ORDERED_TABLES else ())
        if schema[table] != set(columns):
            raise MigrationError(f"Unexpected target schema in {table}; merge refused.")
        selected = ",".join(f'"{column}"' for column in columns)
        result[table] = [dict(row) for row in db.execute(
            f'SELECT {selected} FROM operator_os."{table}"'
        )]
    return result


def merge_plan(source: dict[str, list[dict]], target: dict[str, list[dict]]) -> dict:
    """Validate the complete union before writing; expose only counts and hashes."""
    if source.keys() - target.keys():
        raise MigrationError("Apply the required target migrations before merging.")
    inserts, expected, summary = {}, {}, {}
    for table, cloud_rows in target.items():
        local_rows = source.get(table, [])
        local = {_key(table, row): row for row in local_rows}
        cloud = {_key(table, row): row for row in cloud_rows}
        if len(local) != len(local_rows) or len(cloud) != len(cloud_rows):
            raise MigrationError(f"Duplicate primary keys in {table}; merge refused.")
        common = local.keys() & cloud.keys()
        if any(_values(table, local[key]) != _values(table, cloud[key]) for key in common):
            raise MigrationError(f"Conflicting existing rows in {table}; nothing was overwritten.")
        missing = [row for key, row in local.items() if key not in cloud]
        if table in ORDERED_TABLES:
            missing.sort(key=lambda row: row["_row_order"])
        combined = [*cloud_rows, *missing]
        for columns in UNIQUE_KEYS.get(table, []):
            seen = set()
            for row in combined:
                value = tuple(row[column] for column in columns)
                if None in value:  # PostgreSQL's default NULL uniqueness semantics.
                    continue
                if value in seen:
                    raise MigrationError(f"Unique-key conflict in {table}; nothing was overwritten.")
                seen.add(value)
        inserts[table] = missing
        expected[table] = combined
        summary[table] = {
            "source_count": len(local), "target_count": len(cloud),
            "identical_shared": len(common), "rows_to_add": len(missing),
            "cloud_only_preserved": len(cloud.keys() - local.keys()),
            "merged_count": len(combined), "merged_sha256": _fingerprint(table, combined),
        }
    return {"inserts": inserts, "expected": expected, "tables": summary}


def synchronize_additive(
    source: str, target: str, *, merging: bool = False, backup_dir: Path | None = None,
) -> dict:
    if not is_postgres(target):
        raise MigrationError("Set OPERATOR_DATABASE_URL to the target Postgres connection string.")
    destination = (backup_dir or Path(".data/backups")) if merging else None
    with source_snapshot(source, destination) as (snapshot, backup):
        local = _source_rows(snapshot)
        with connect(target) as db:
            if merging:
                db.execute("BEGIN IMMEDIATE")
                # Also block writes from SQL consoles and other non-cooperating clients.
                names = ",".join(f'operator_os."{table}"' for table in sorted(local))
                db.execute(f"LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE")
            else:
                db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            before = _target_rows(db)
            plan = merge_plan(local, before)
            count = sum(len(rows) for rows in plan["inserts"].values())
            if merging and count:
                for table, rows in plan["inserts"].items():
                    # Existing identity/order values remain unchanged. New local-only
                    # rows append in original source order, avoiding cloud collisions.
                    columns = COLUMNS[table]
                    selected = ",".join(f'"{column}"' for column in columns)
                    placeholders = ",".join("?" for _ in columns)
                    for row in rows:
                        db.execute(
                            f'INSERT INTO operator_os."{table}" ({selected}) VALUES ({placeholders})',
                            tuple(row[column] for column in columns),
                        )
                after = _target_rows(db)
                for table, expected in plan["expected"].items():
                    if _fingerprint(table, after[table]) != _fingerprint(table, expected):
                        raise MigrationError(f"Merged verification failed in {table}; rolled back.")
                    if table in ORDERED_TABLES:
                        old_order = {_key(table, row): row["_row_order"] for row in before[table]}
                        if any(old_order.get(_key(table, row), row["_row_order"])
                               != row["_row_order"] for row in after[table]):
                            raise MigrationError("Existing insertion order changed; rolled back.")
                if plan["inserts"].get("events"):
                    maximum = max(row["id"] for row in after["events"])
                    if type(maximum) is not int or maximum >= 2**63 - 1:
                        raise MigrationError("An event identity cannot be advanced safely.")
                    db.execute(
                        "SELECT setval(pg_get_serial_sequence(?, ?), ?, true)",
                        ("operator_os.events", "id", maximum),
                    )
            return {
                "status": ("merged" if count else "already_contains_source") if merging
                else ("ready_to_merge" if count else "already_contains_source"),
                "verified": merging or not count,
                "rows_to_add": count, "tables": plan["tables"],
                "backup_file": str(backup) if backup else None,
                "runtime_configuration_changed": False,
            }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--merge", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        settings = Settings()
        result = synchronize_additive(
            settings.operator_db_path, settings.operator_database_url,
            merging=args.merge, backup_dir=args.backup_dir,
        )
        print(json.dumps(result, indent=2))
        return 0 if result["verified"] else 2
    except Exception:
        # DSNs, records, provider messages and validation input must not reach logs.
        print("Additive merge failed; no automatic retry or overwrite was attempted.", file=sys.stderr)
        return 1
    finally:
        close_pools()


if __name__ == "__main__":
    raise SystemExit(main())

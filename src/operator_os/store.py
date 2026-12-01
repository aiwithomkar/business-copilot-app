"""SQLite persistence for a single shop. A transaction reserves each call before dispatch."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

from .database import connect, prepare_sqlite_path
from .models import STATUS_RANK, TERMINAL_STATUSES


def now() -> str:
    return datetime.now(UTC).isoformat()


class Conflict(Exception):
    pass


class Store:
    def __init__(self, path: str):
        self.path = path
        prepare_sqlite_path(self.path)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS suppliers (id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS calls (
                    id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE,
                    idempotency_key TEXT NOT NULL UNIQUE, execution_id TEXT UNIQUE,
                    body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, at TEXT NOT NULL,
                    kind TEXT NOT NULL, detail TEXT NOT NULL
                );
            """)

    def connect(self):
        return connect(self.path)

    def add_supplier(self, data: dict) -> dict:
        item = {**data, "id": str(uuid4()), "created_at": now()}
        with self.connect() as db:
            db.execute("INSERT INTO suppliers VALUES (?, ?)", (item["id"], json.dumps(item)))
        return item

    def ensure_configured_supplier(self, data: dict) -> dict:
        """Register an explicit environment default once; never use a test number.

        A dedicated deterministic contact preserves the configured name without
        rewriting or deleting manual contacts with the same destination. Reviewed
        orders already contain immutable contact copies.
        """
        identifier = str(uuid5(NAMESPACE_URL, "operator-os:configured-supplier:" + data["phone"]))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT body FROM suppliers WHERE id=?", (identifier,)).fetchone()
            if existing:
                item = json.loads(existing["body"])
                item.update(data)
                db.execute("UPDATE suppliers SET body=? WHERE id=?", (json.dumps(item), identifier))
                return item
            item = {**data, "id": identifier, "created_at": now(), "source": "environment"}
            db.execute("INSERT INTO suppliers VALUES (?, ?)", (identifier, json.dumps(item)))
            return item

    def suppliers(self) -> list[dict]:
        with self.connect() as db:
            return [json.loads(row["body"]) for row in db.execute("SELECT body FROM suppliers")]

    def supplier(self, supplier_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT body FROM suppliers WHERE id=?", (supplier_id,)).fetchone()
            return json.loads(row["body"]) if row else None

    def add_order(self, data: dict, supplier: dict, *, key: str | None = None) -> dict:
        # Snapshot the reviewed destination. Later address-book edits cannot change a call target.
        identifier = (
            str(uuid5(NAMESPACE_URL, "operator-os:order-draft:" + key)) if key else str(uuid4())
        )
        fingerprint = hashlib.sha256(
            json.dumps(
                {"request": data, "supplier": supplier}, sort_keys=True, ensure_ascii=False
            ).encode()
        ).hexdigest()
        order = {
            **data,
            "id": identifier,
            "supplier": supplier,
            "created_at": now(),
            "request_fingerprint": fingerprint,
        }
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT body FROM orders WHERE id=?", (identifier,)).fetchone()
            if previous:
                existing = json.loads(previous["body"])
                if existing.get("request_fingerprint") != fingerprint:
                    raise Conflict(
                        "Order draft key already belongs to a different reviewed request."
                    )
                return existing
            db.execute("INSERT INTO orders VALUES (?, ?)", (order["id"], json.dumps(order)))
        return order

    def claim_assessment(self, call_id: str, input_hash: str, transcript: str) -> tuple[dict, bool]:
        """At most one assessment attempt per completed transcript/order revision."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise KeyError(call_id)
            call = json.loads(row["body"])
            if (
                call["mode"] != "live"
                or call["status"] != "completed"
                or call.get("transcript") != transcript
            ):
                return call, False
            if call.get("_assessment", {}).get("input_hash") == input_hash:
                return call, False
            call["_assessment"] = {
                "input_hash": input_hash,
                "status": "pending",
                "started_at": now(),
            }
            db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(call), call_id))
            return call, True

    def finish_assessment(self, call_id: str, input_hash: str, outcome: dict) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise KeyError(call_id)
            call = json.loads(row["body"])
            current = call.get("_assessment", {})
            if current.get("input_hash") != input_hash or current.get("status") != "pending":
                return call
            current.update(status="complete", finished_at=now(), outcome=outcome)
            call["purchase_status"] = (
                "supplier_reported_confirmed"
                if outcome["status"] == "supplier_reported_confirmed"
                else "unverified"
            )
            db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(call), call_id))
            self._event(db, call_id, "outcome_assessed", {"status": outcome["status"]})
            return call

    def order(self, order_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT body FROM orders WHERE id=?", (order_id,)).fetchone()
            return json.loads(row["body"]) if row else None

    def order_for_key(self, key: str) -> dict | None:
        return self.order(str(uuid5(NAMESPACE_URL, "operator-os:order-draft:" + key)))

    def call_for_order(self, order_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT body FROM calls WHERE order_id=?", (order_id,)).fetchone()
            return json.loads(row["body"]) if row else None

    def reserve(self, order_id: str, key: str, mode: str, agent_id: str) -> tuple[dict, bool]:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM calls WHERE idempotency_key=?", (key,)).fetchone()
            if row:
                existing = json.loads(row["body"])
                if existing["order_id"] != order_id:
                    raise Conflict("Idempotency-Key already belongs to another order.")
                return existing, False
            row = db.execute("SELECT body FROM calls WHERE order_id=?", (order_id,)).fetchone()
            if row:
                return json.loads(row["body"]), False
            call = {
                "id": str(uuid4()),
                "order_id": order_id,
                "mode": mode,
                "agent_id": agent_id,
                "status": "submitting",
                "execution_id": None,
                "created_at": now(),
                "updated_at": now(),
                "summary": None,
                "transcript": None,
                "extracted_data": {},
                "error": None,
                "purchase_status": "unverified",
            }
            db.execute(
                "INSERT INTO calls(id,order_id,idempotency_key,execution_id,body) VALUES (?, ?, ?, NULL, ?)",
                (call["id"], order_id, key, json.dumps(call)),
            )
            self._event(db, call["id"], "dispatch_reserved", {"mode": mode})
            return call, True

    @staticmethod
    def _event(db, call_id: str, kind: str, detail: dict):
        db.execute(
            "INSERT INTO events(call_id,at,kind,detail) VALUES(?,?,?,?)",
            (call_id, now(), kind, json.dumps(detail)),
        )

    def call(self, call_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT body FROM calls WHERE id=?", (call_id,)).fetchone()
            return json.loads(row["body"]) if row else None

    def by_execution(self, execution_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT body FROM calls WHERE execution_id=?", (execution_id,)
            ).fetchone()
            return json.loads(row["body"]) if row else None

    def calls(self, limit: int = 50) -> list[dict]:
        with self.connect() as db:
            return [
                json.loads(r["body"])
                for r in db.execute("SELECT body FROM calls ORDER BY rowid DESC LIMIT ?", (limit,))
            ]

    def update_call(self, call_id: str, changes: dict, event: str) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise KeyError(call_id)
            call = json.loads(row["body"])
            call.update(changes)
            call["updated_at"] = now()
            db.execute(
                "UPDATE calls SET body=?, execution_id=? WHERE id=?",
                (
                    json.dumps(call),
                    call["execution_id"],
                    call_id,
                ),
            )
            self._event(db, call_id, event, {"status": call["status"]})
            return call

    def apply_execution(self, call_id: str, execution: dict) -> dict:
        """Apply authenticated provider reads; ignore duplicate/late status regressions."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise KeyError(call_id)
            call = json.loads(row["body"])
            if execution.get("id") != call["execution_id"]:
                raise Conflict("Execution does not match the call's linked execution.")
            status = execution.get("status")
            if status not in STATUS_RANK:
                return call
            if call["status"] in TERMINAL_STATUSES and status != call["status"]:
                return call
            if STATUS_RANK.get(call["status"], -1) > STATUS_RANK[status]:
                return call
            changed = call["status"] != status
            call["status"] = status
            # A disconnected call is still being processed; never present it as completed.
            if status in TERMINAL_STATUSES:
                previous_transcript = call.get("transcript")
                for field in ("transcript", "summary", "extracted_data"):
                    if execution.get(field) is not None:
                        call[field] = execution[field]
                if call.get("transcript") != previous_transcript:
                    call.pop("_assessment", None)
                    call["purchase_status"] = "unverified"
                call["conversation_duration"] = execution.get("conversation_duration")
                call["termination_reason"] = execution.get("termination_reason")
            call["updated_at"] = now()
            db.execute("UPDATE calls SET body=? WHERE id=?", (json.dumps(call), call_id))
            if changed:
                self._event(db, call_id, "provider_status", {"status": status})
            return call

    def finish_dispatch(
        self,
        call_id: str,
        *,
        execution_id: str | None = None,
        error: str | None = None,
        ambiguous: bool = False,
    ) -> dict:
        """A late POST response must not overwrite authoritative reconciliation."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise KeyError(call_id)
            call = json.loads(row["body"])
            if call["status"] != "submitting" or call["execution_id"] is not None:
                return call
            call.update(
                {
                    "execution_id": execution_id,
                    "status": "queued"
                    if execution_id
                    else ("dispatch_unknown" if ambiguous else "failed"),
                    "error": error,
                    "updated_at": now(),
                }
            )
            db.execute(
                "UPDATE calls SET body=?, execution_id=? WHERE id=?",
                (
                    json.dumps(call),
                    execution_id,
                    call_id,
                ),
            )
            self._event(
                db,
                call_id,
                "dispatched" if execution_id else "dispatch_error",
                {"status": call["status"]},
            )
            return call

    def attach_execution(self, call_id: str, execution_id: str) -> dict:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM calls WHERE id=?", (call_id,)).fetchone()
            if row is None:
                raise KeyError(call_id)
            call = json.loads(row["body"])
            if call["execution_id"] == execution_id:
                return call
            if call["execution_id"] or call["status"] not in {"submitting", "dispatch_unknown"}:
                raise Conflict("Call has already been resolved; its execution cannot be replaced.")
            existing = db.execute(
                "SELECT id FROM calls WHERE execution_id=?", (execution_id,)
            ).fetchone()
            if existing:
                raise Conflict("Execution is already linked to another call.")
            call.update({"execution_id": execution_id, "error": None, "updated_at": now()})
            db.execute(
                "UPDATE calls SET body=?,execution_id=? WHERE id=?",
                (
                    json.dumps(call),
                    execution_id,
                    call_id,
                ),
            )
            self._event(db, call_id, "reconciled", {"execution_id": execution_id})
            return call

    def events(self, call_id: str) -> list[dict]:
        with self.connect() as db:
            return [
                dict(row) | {"detail": json.loads(row["detail"])}
                for row in db.execute(
                    "SELECT at,kind,detail FROM events WHERE call_id=? ORDER BY id", (call_id,)
                )
            ]

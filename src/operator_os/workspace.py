"""Validated, versioned dashboard records in the same database as supplier calls."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .dashboard_models import DashboardModel, DateValue, Money, Quantity
from .database import connect, is_postgres, prepare_sqlite_path
from .store import Conflict

Identifier = Annotated[str, Field(min_length=1, max_length=100)]
Label = Annotated[str, Field(min_length=1, max_length=150)]
OptionalDate = DateValue | Literal[""]


class Product(DashboardModel):
    id: Identifier
    name: Label
    category: Annotated[str, Field(max_length=150)]
    sku: Annotated[str, Field(max_length=100)]
    price: Money
    cost: Money
    stock: Quantity
    reorderPoint: Quantity
    unit: Annotated[str, Field(min_length=1, max_length=40)]
    supplierId: str
    expiryDate: DateValue | None = None


class SaleItem(DashboardModel):
    productId: Identifier
    quantity: Annotated[float, Field(gt=0, le=1_000_000)]
    unitPrice: Money
    unitCost: Money


class Sale(DashboardModel):
    id: Identifier
    customerId: str
    items: Annotated[list[SaleItem], Field(min_length=1, max_length=100)]
    date: Annotated[str, Field(
        max_length=40,
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?\+05:30$",
    )]
    payment: Literal["UPI", "Cash", "Credit", "Card"]
    status: Literal["Completed", "Pending", "Cancelled"]

    @model_validator(mode="after")
    def date_valid(self):
        at = datetime.fromisoformat(self.date)
        if at.tzinfo is None:
            raise ValueError("Sale timestamps must include a timezone.")
        # Dashboard period filters use the recorded local date.
        if at.utcoffset().total_seconds() != 19800:
            raise ValueError("Sale timestamps must use the store timezone (+05:30).")
        if len({item.productId for item in self.items}) != len(self.items):
            raise ValueError("Combine repeated products into one sale item.")
        return self


class Customer(DashboardModel):
    id: Identifier
    name: Label
    phone: Annotated[str, Field(max_length=40)]
    creditBalance: Money
    creditLimit: Money
    lastVisit: OptionalDate


class Supplier(DashboardModel):
    id: Identifier
    name: Label
    category: Annotated[str, Field(max_length=150)]
    phone: Annotated[str, Field(max_length=40)]
    outstanding: Money
    nextDelivery: OptionalDate


class Expense(DashboardModel):
    id: Identifier
    name: Label
    category: Annotated[str, Field(max_length=150)]
    amount: Money
    date: DateValue


class Draft(DashboardModel):
    id: Identifier
    supplierId: Identifier
    productId: Identifier
    quantity: Annotated[int, Field(gt=0, le=100_000)]


class Workspace(DashboardModel):
    products: Annotated[list[Product], Field(max_length=5000)]
    sales: Annotated[list[Sale], Field(max_length=20000)]
    customers: Annotated[list[Customer], Field(max_length=5000)]
    suppliers: Annotated[list[Supplier], Field(max_length=5000)]
    expenses: Annotated[list[Expense], Field(max_length=10000)]
    drafts: Annotated[list[Draft], Field(max_length=5000)]
    storeName: Annotated[str, Field(min_length=1, max_length=120)]
    ownerName: Annotated[str, Field(max_length=80)] = ""
    ownerNameConfirmed: bool = False
    target: Annotated[float, Field(gt=0, le=10_000_000)]

    @model_validator(mode="after")
    def references(self):
        groups = (self.products, self.sales, self.customers, self.suppliers,
                  self.expenses, self.drafts)
        if any(len({item.id for item in group}) != len(group) for group in groups):
            raise ValueError("Record identifiers must be unique within each collection.")
        products = {item.id for item in self.products}
        customers = {item.id for item in self.customers}
        suppliers = {item.id for item in self.suppliers}
        if any(item.supplierId and item.supplierId not in suppliers for item in self.products):
            raise ValueError("A product references an unknown supplier.")
        for sale in self.sales:
            if sale.customerId and sale.customerId not in customers:
                raise ValueError("A sale references an unknown customer.")
            if sale.payment == "Credit" and not sale.customerId:
                raise ValueError("Credit sales require a saved customer.")
            if any(item.productId not in products for item in sale.items):
                raise ValueError("A sale references an unknown product.")
        for draft in self.drafts:
            if draft.productId not in products or draft.supplierId not in suppliers:
                raise ValueError("A purchase draft references an unknown product or supplier.")
        return self


class WorkspaceWrite(DashboardModel):
    workspace: Workspace
    expected_revision: Annotated[int, Field(ge=0)]


class WorkspaceImport(WorkspaceWrite):
    source: Literal["browser_import"]
    expected_revision: Literal[0]


WORKSPACE_DDL = """
CREATE TABLE IF NOT EXISTS dashboard_workspace (
    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
    data_source TEXT NOT NULL, body TEXT NOT NULL
);
"""


class WorkspaceStore:
    def __init__(self, target: str, owner_name: str = ""):
        self.target = target
        self.owner_name = owner_name[:80]
        prepare_sqlite_path(target)
        with connect(target) as db:
            db.executescript(WORKSPACE_DDL)

    def _empty(self, db) -> dict:
        suppliers = []
        for row in db.execute("SELECT body FROM suppliers ORDER BY id"):
            item = json.loads(row["body"])
            suppliers.append({"id": item["id"], "name": item["name"],
                              "phone": item["phone"], "category": "Supplier",
                              "outstanding": 0, "nextDelivery": ""})
        return {"products": [], "sales": [], "customers": [], "suppliers": suppliers,
                "expenses": [], "drafts": [], "storeName": "Business Copilot",
                "ownerName": self.owner_name, "ownerNameConfirmed": bool(self.owner_name),
                "target": 20000}

    def _envelope(self, db) -> dict:
        row = db.execute("SELECT * FROM dashboard_workspace WHERE id=?", ("main",)).fetchone()
        return {
            "workspace": json.loads(row["body"]) if row else self._empty(db),
            "revision": row["revision"] if row else 0,
            "updated_at": row["updated_at"] if row else None,
            "data_source": row["data_source"] if row else "empty",
            "initialized": row is not None,
            "database_provider": "postgres" if is_postgres(self.target) else "sqlite",
        }

    def read(self) -> dict:
        with connect(self.target) as db:
            return self._envelope(db)

    def save(self, workspace: Workspace, expected_revision: int, *, importing=False) -> dict:
        # One transaction commits all stock, sale and ledger changes together.
        with connect(self.target) as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._envelope(db)
            body = workspace.model_dump(mode="json", exclude_none=True)
            if current["revision"] != expected_revision:
                # A lost response can be recovered without applying the same write twice.
                if (not importing and current["revision"] == expected_revision + 1
                        and current["workspace"] == body):
                    return current
                raise Conflict("The database changed in another session. Reload before saving.")
            if importing and current["initialized"]:
                raise Conflict("Browser import is only available before the first database save.")
            source = "browser_import" if importing else (
                current["data_source"] if current["initialized"] else "database"
            )
            db.execute(
                "INSERT INTO dashboard_workspace(id,revision,updated_at,data_source,body) "
                "VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "revision=excluded.revision,updated_at=excluded.updated_at,"
                "data_source=excluded.data_source,body=excluded.body",
                ("main", expected_revision + 1, datetime.now(UTC).isoformat(), source,
                 json.dumps(body, ensure_ascii=False, separators=(",", ":"))),
            )
            return self._envelope(db)

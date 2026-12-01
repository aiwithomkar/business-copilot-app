"""Bounded, internally consistent snapshots of the store dashboard."""

from __future__ import annotations

import math
import unicodedata
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from .models import Language


def _date(value: str) -> str:
    if len(value) != 10 or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Use a calendar date in YYYY-MM-DD format.")
    return value


def _plain(value: str) -> str:
    if any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("Dashboard labels cannot contain control characters.")
    return value


DateValue = Annotated[str, AfterValidator(_date)]
Count = Annotated[int, Field(ge=0, le=1_000_000)]
Quantity = Annotated[float, Field(ge=0, le=1_000_000_000)]
Money = Annotated[float, Field(ge=0, le=1_000_000_000_000)]
SignedMoney = Annotated[float, Field(ge=-1_000_000_000_000, le=1_000_000_000_000)]
PeriodName = Literal["today", "week", "month"]
Topic = Literal[
    "overview",
    "sales",
    "profit",
    "inventory",
    "orders",
    "receivables",
    "payables",
    "bank_balance",
    "greeting",
    "supplier_call",
    "telegram_campaign",
    "unsupported_action",
    "unsupported",
]


class DashboardModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True
    )


class DashboardPeriod(DashboardModel):
    start: DateValue
    end: DateValue
    revenue: Money
    cogs: Money
    gross_profit: SignedMoney
    gross_margin_percent: Annotated[float, Field(ge=-1e16, le=100)]
    expenses: Money
    net_profit: SignedMoney
    order_count: Count
    completed_orders: Count
    pending_orders: Count
    cancelled_orders: Count
    units_sold: Quantity
    average_basket: Money
    credit_sales: Money
    collected_revenue: Money

    @model_validator(mode="after")
    def consistent_totals(self):
        if self.start > self.end:
            raise ValueError("A reporting period must start before it ends.")
        if self.order_count != self.completed_orders + self.pending_orders + self.cancelled_orders:
            raise ValueError("Order status counts do not match the total.")
        expected = (
            (self.gross_profit, self.revenue - self.cogs),
            (self.net_profit, self.gross_profit - self.expenses),
            (self.revenue, self.credit_sales + self.collected_revenue),
            (
                self.average_basket,
                self.revenue / self.completed_orders if self.completed_orders else 0,
            ),
            (
                self.gross_margin_percent,
                self.gross_profit / self.revenue * 100 if self.revenue else 0,
            ),
        )
        if any(
            not math.isclose(actual, calculated, rel_tol=0, abs_tol=0.011)
            for actual, calculated in expected
        ):
            raise ValueError("Dashboard totals are inconsistent. Refresh the dashboard.")
        if not self.completed_orders and (self.revenue or self.cogs or self.units_sold):
            raise ValueError("Sales totals require completed orders.")
        return self


class DashboardPeriods(DashboardModel):
    today: DashboardPeriod
    week: DashboardPeriod
    month: DashboardPeriod


class DashboardProduct(DashboardModel):
    id: Annotated[str, Field(min_length=1, max_length=80), AfterValidator(_plain)]
    name: Annotated[str, Field(min_length=1, max_length=120), AfterValidator(_plain)]
    unit: Annotated[str, Field(min_length=1, max_length=40), AfterValidator(_plain)]
    stock: Quantity
    reorder_point: Quantity
    expiry_date: DateValue | None


class DashboardInventory(DashboardModel):
    product_count: Count
    total_units: Quantity
    cost_value: Money
    retail_value: Money
    low_stock_count: Count
    out_of_stock_count: Count
    expiring_count: Count
    expired_count: Count
    products: Annotated[list[DashboardProduct], Field(max_length=100)]
    products_truncated: bool

    @model_validator(mode="after")
    def consistent_products(self):
        if len({product.id for product in self.products}) != len(self.products):
            raise ValueError("Product identifiers must be unique.")
        if self.product_count < len(self.products):
            raise ValueError("The product count is inconsistent.")
        if self.products_truncated != (self.product_count > len(self.products)):
            raise ValueError("The product list truncation flag is inconsistent.")
        for value in (
            self.low_stock_count,
            self.out_of_stock_count,
            self.expiring_count,
            self.expired_count,
        ):
            if value > self.product_count:
                raise ValueError("Inventory counts exceed the product count.")
        if self.out_of_stock_count > self.low_stock_count:
            raise ValueError("Out-of-stock products must be included in low stock.")
        if not self.products_truncated:
            if (
                self.low_stock_count
                != sum(product.stock <= product.reorder_point for product in self.products)
                or self.out_of_stock_count != sum(product.stock == 0 for product in self.products)
                or not math.isclose(
                    self.total_units,
                    sum(product.stock for product in self.products),
                    rel_tol=0,
                    abs_tol=0.001,
                )
            ):
                raise ValueError("Inventory details do not match their totals.")
        return self


class DashboardBalances(DashboardModel):
    customer_credit_outstanding: Money
    supplier_payables: Money


class DashboardSnapshot(DashboardModel):
    version: Literal[1]
    source: Literal["sample_browser", "browser_import", "database"]
    has_local_edits: bool
    currency: Literal["INR"]
    timezone: Literal["Asia/Kolkata"]
    generated_at: Annotated[str, Field(min_length=20, max_length=40)]
    current_date: DateValue
    report_date: DateValue
    selected_period: PeriodName
    store_name: Annotated[str, Field(min_length=1, max_length=120), AfterValidator(_plain)]
    owner_name: Annotated[str, Field(max_length=80), AfterValidator(_plain)]
    periods: DashboardPeriods
    inventory: DashboardInventory
    balances: DashboardBalances

    @model_validator(mode="after")
    def consistent_dates(self):
        generated = datetime.fromisoformat(self.generated_at)
        if generated.tzinfo is None or generated.utcoffset() is None:
            raise ValueError("Snapshot generation time must include a timezone.")
        report = date.fromisoformat(self.report_date)
        starts = {
            "today": report,
            "week": report - timedelta(days=6),
            "month": report.replace(day=1),
        }
        for name, start in starts.items():
            period = getattr(self.periods, name)
            if period.start != start.isoformat() or period.end != self.report_date:
                raise ValueError("Reporting dates do not match the dashboard reference date.")
        if not self.inventory.products_truncated:
            expiring = sum(
                product.stock > 0
                and product.expiry_date is not None
                and self.report_date
                <= product.expiry_date
                <= (report + timedelta(days=7)).isoformat()
                for product in self.inventory.products
            )
            expired = sum(
                product.stock > 0
                and product.expiry_date is not None
                and product.expiry_date < self.report_date
                for product in self.inventory.products
            )
            if (self.inventory.expiring_count, self.inventory.expired_count) != (expiring, expired):
                raise ValueError("Expiry counts do not match the dashboard reference date.")
        return self


class DashboardAsk(DashboardModel):
    text: Annotated[str, StringConstraints(strip_whitespace=False, max_length=2000)] = ""
    language: Language = "hi"
    snapshot: DashboardSnapshot
    mode: Literal["ask", "welcome"] = "ask"
    include_greeting: bool = True

    @model_validator(mode="after")
    def question_matches_mode(self):
        if self.mode == "ask" and not self.text.strip():
            raise ValueError("A question is required in ask mode.")
        if self.mode == "welcome" and self.text:
            raise ValueError("Welcome mode does not accept a question.")
        return self


class AnswerPlan(DashboardModel):
    topic: Topic
    period: Literal["selected", "today", "week", "month", "unavailable"]
    product_id: Annotated[str, Field(min_length=1, max_length=80)] | None


class SupplierHandoff(DashboardModel):
    kind: Literal["supplier_call"] = "supplier_call"
    language: Language
    original_transcript: Annotated[
        str, StringConstraints(strip_whitespace=False, min_length=1, max_length=2000)
    ]


class TelegramCampaignHandoff(DashboardModel):
    kind: Literal["telegram_campaign"] = "telegram_campaign"
    language: Language
    original_transcript: Annotated[
        str, StringConstraints(strip_whitespace=False, min_length=1, max_length=2000)
    ]


class DashboardAnswer(DashboardModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    language: Language
    source: Literal["dashboard"] = "dashboard"
    demo: bool = True
    topic: Topic
    period: dict[Literal["start", "end"], DateValue]
    snapshot_date: DateValue
    bank_verified: Literal[False] = False
    read_only: Literal[True] = True
    route: Literal["answer", "supplier_call", "telegram_campaign"] = "answer"
    original_transcript: Annotated[
        str, StringConstraints(strip_whitespace=False, max_length=2000)
    ] = ""
    handoff: Annotated[
        SupplierHandoff | TelegramCampaignHandoff, Field(discriminator="kind")
    ] | None = None

    @model_validator(mode="after")
    def valid_handoff(self):
        action_routes = {"supplier_call", "telegram_campaign"}
        if self.route in action_routes:
            if (
                self.topic != self.route
                or self.handoff is None
                or not self.original_transcript.strip()
            ):
                raise ValueError("Action routing requires the original merchant request.")
            if (
                self.handoff.kind != self.route
                or self.handoff.original_transcript != self.original_transcript
                or self.handoff.language != self.language
            ):
                raise ValueError("Action handoff must preserve its route, question and language.")
        elif self.handoff is not None or self.topic in action_routes:
            raise ValueError("Only an action route can include a handoff.")
        return self

"""Build assistant facts from the saved workspace, never client-supplied totals.

Matches the dashboard metrics: completed sales recognize revenue and COGS,
expenses use their recorded dates, and stock/balances represent current records.
The actual India date anchors every reporting window. Browser imports retain
sample provenance even though their records are now stored in the database.
"""

from __future__ import annotations

import math
import unicodedata
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .dashboard_models import DashboardSnapshot, PeriodName


def _round(value: float) -> float:
    # Same nearest-paise rule as dashboard/src/metrics.ts, including tie behavior.
    return math.floor((value + 2.220446049250313e-16) * 100 + 0.5) / 100


def _label(value: str, limit: int) -> str:
    return "".join(
        char for char in value.strip() if not unicodedata.category(char).startswith("C")
    )[:limit]


def _period(data: dict, start: str, end: str) -> dict:
    selected = [sale for sale in data["sales"] if start <= sale["date"][:10] <= end]
    completed = [sale for sale in selected if sale["status"] == "Completed"]

    def total(sale: dict, field: str) -> float:
        return _round(sum(item["quantity"] * item[field] for item in sale["items"]))

    revenue = _round(sum(total(sale, "unitPrice") for sale in completed))
    cogs = _round(sum(total(sale, "unitCost") for sale in completed))
    gross = _round(revenue - cogs)
    expenses = _round(sum(
        expense["amount"] for expense in data["expenses"]
        if start <= expense["date"][:10] <= end
    ))
    return {
        "start": start,
        "end": end,
        "revenue": revenue,
        "cogs": cogs,
        "gross_profit": gross,
        "gross_margin_percent": _round(gross / revenue * 100) if revenue else 0,
        "expenses": expenses,
        "net_profit": _round(gross - expenses),
        "order_count": len(selected),
        "completed_orders": len(completed),
        "pending_orders": sum(sale["status"] == "Pending" for sale in selected),
        "cancelled_orders": sum(sale["status"] == "Cancelled" for sale in selected),
        "units_sold": sum(item["quantity"] for sale in completed for item in sale["items"]),
        "average_basket": _round(revenue / len(completed)) if completed else 0,
        "credit_sales": _round(sum(
            total(sale, "unitPrice") for sale in completed if sale["payment"] == "Credit"
        )),
        "collected_revenue": _round(sum(
            total(sale, "unitPrice") for sale in completed if sale["payment"] != "Credit"
        )),
    }


def build_workspace_snapshot(
    envelope: dict, selected_period: PeriodName, now: datetime | None = None,
) -> DashboardSnapshot:
    """Render facts from one validated, consistent WorkspaceStore.read() result."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Snapshot time must include a timezone.")
    today = now.astimezone(ZoneInfo("Asia/Kolkata")).date()
    end = today.isoformat()
    data = envelope["workspace"]
    products = data["products"]
    return DashboardSnapshot.model_validate({
        "version": 1,
        "source": "browser_import" if envelope["data_source"] == "browser_import" else "database",
        "has_local_edits": False,
        "currency": "INR",
        "timezone": "Asia/Kolkata",
        "generated_at": now.isoformat(),
        "current_date": end,
        "report_date": end,
        "selected_period": selected_period,
        "store_name": _label(data["storeName"], 120),
        "owner_name": _label(data["ownerName"], 80),
        "periods": {
            "today": _period(data, end, end),
            "week": _period(data, (today - timedelta(days=6)).isoformat(), end),
            "month": _period(data, today.replace(day=1).isoformat(), end),
        },
        "inventory": {
            "product_count": len(products),
            "total_units": sum(product["stock"] for product in products),
            "cost_value": _round(sum(product["stock"] * product["cost"] for product in products)),
            "retail_value": _round(sum(
                product["stock"] * product["price"] for product in products
            )),
            "low_stock_count": sum(
                product["stock"] <= product["reorderPoint"] for product in products
            ),
            "out_of_stock_count": sum(product["stock"] == 0 for product in products),
            "expiring_count": sum(
                product["stock"] > 0 and bool(product.get("expiryDate"))
                and end <= product["expiryDate"] <= (today + timedelta(days=7)).isoformat()
                for product in products
            ),
            "expired_count": sum(
                product["stock"] > 0 and bool(product.get("expiryDate"))
                and product["expiryDate"] < end for product in products
            ),
            "products": [{
                "id": product["id"],
                "name": _label(product["name"], 120),
                "unit": _label(product["unit"], 40),
                "stock": product["stock"],
                "reorder_point": product["reorderPoint"],
                "expiry_date": product.get("expiryDate") or None,
            } for product in products[:100]],
            "products_truncated": len(products) > 100,
        },
        "balances": {
            "customer_credit_outstanding": _round(sum(
                customer["creditBalance"] for customer in data["customers"]
            )),
            "supplier_payables": _round(sum(
                supplier["outstanding"] for supplier in data["suppliers"]
            )),
        },
    })

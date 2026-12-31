from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.decision import DataQuality, StopLossPlan, TradeOrder, _numeric_string


class DailyPlanOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    schema_version: str = "v1"
    summary: str = Field(min_length=1, max_length=1000)
    target_allocation_pct: str | None = None
    current_allocation_pct: str | None = None
    remaining_capital_usd: str | None = None
    orders: list[TradeOrder] = Field(default_factory=list)
    invalidation_conditions: list[Any] = Field(default_factory=list)
    data_quality: DataQuality = Field(default_factory=DataQuality)
    notes: str = ""
    warnings: list[str] = Field(default_factory=list)

    @field_validator(
        "target_allocation_pct",
        "current_allocation_pct",
        "remaining_capital_usd",
        mode="before",
    )
    @classmethod
    def normalize_numeric_strings(cls, value: object) -> object:
        return _numeric_string(value)


def _decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _thesis_stop(thesis_content: dict[str, Any] | None, action: str) -> str | None:
    content = thesis_content or {}
    intent = content.get("derivative_intent") or {}
    risk = content.get("risk") or {}
    explicit = (
        intent.get("long_stop_loss_price")
        if action in {"BUY", "OPEN_LONG", "INCREASE_LONG"}
        else intent.get("short_stop_loss_price")
    ) or risk.get("stop_loss_price")
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    return None


def normalize_daily_plan(
    plan: DailyPlanOutput,
    *,
    allowed_market_types: list[str],
    thesis_content: dict[str, Any] | None = None,
) -> list[str]:
    """Apply deterministic daily-plan constraints. Returns warnings for the user."""
    warnings: list[str] = []
    allowed = set(allowed_market_types or ["SPOT", "PERP"])

    kept: list[TradeOrder] = []
    for order in plan.orders:
        if order.action in {"HOLD", "NONE"}:
            continue
        if order.market_type not in allowed:
            warnings.append(
                f"dropped {order.market_type} order because current position type is "
                f"{', '.join(sorted(allowed))}"
            )
            continue
        if order.order_type != "LIMIT" and order.strategy not in {"STOP_LOSS", "EXIT"}:
            order.order_type = "LIMIT"
            warnings.append("daily plan orders are normalized to LIMIT")
        if not order.stop_loss or not order.stop_loss.price:
            explicit = _thesis_stop(thesis_content, order.action)
            if explicit is not None:
                order.stop_loss = StopLossPlan(price=explicit, source="USER")
        if not order.stop_loss or not order.stop_loss.price:
            if order.action in {
                "BUY",
                "OPEN_LONG",
                "OPEN_SHORT",
                "INCREASE_LONG",
                "INCREASE_SHORT",
            }:
                order.stop_loss = order.stop_loss or StopLossPlan(price=None, source="DERIVED")
                warning = "stop_loss.price missing; plan is incomplete"
                if warning not in order.stop_loss.warnings:
                    order.stop_loss.warnings.append(warning)
                if "stop_loss.price" not in plan.data_quality.missing:
                    plan.data_quality.missing.append("stop_loss.price")
                plan.data_quality.status = "DEGRADED"
                warnings.append(f"order missing stop_loss.price: action={order.action}")
            else:
                # Sells/reduces still need a protective/invalidation stop per user request.
                order.stop_loss = order.stop_loss or StopLossPlan(price=None, source="DERIVED")
                warning = "stop_loss.price missing; plan is incomplete"
                if warning not in order.stop_loss.warnings:
                    order.stop_loss.warnings.append(warning)
                if "stop_loss.price" not in plan.data_quality.missing:
                    plan.data_quality.missing.append("stop_loss.price")
                plan.data_quality.status = "DEGRADED"
                warnings.append(f"order missing stop_loss.price: action={order.action}")

        price = _decimal(order.price)
        stop_price = _decimal(order.stop_loss.price) if order.stop_loss else None
        if price is not None and stop_price is not None:
            invalid = (
                order.action in {"BUY", "OPEN_LONG", "INCREASE_LONG"} and stop_price >= price
            ) or (
                order.action in {"OPEN_SHORT", "INCREASE_SHORT"} and stop_price <= price
            )
            if invalid:
                plan.data_quality.status = "DEGRADED"
                warnings.append(
                    f"dropped order with invalid stop direction: action={order.action}"
                )
                continue
        if not order.price:
            plan.data_quality.status = "DEGRADED"
            if "price" not in plan.data_quality.missing:
                plan.data_quality.missing.append("price")
            warnings.append(f"order missing price: action={order.action}")
        if not order.quantity_base:
            plan.data_quality.status = "DEGRADED"
            if "quantity_base" not in plan.data_quality.missing:
                plan.data_quality.missing.append("quantity_base")
            warnings.append(f"order missing quantity_base: action={order.action}")
        kept.append(order)

    plan.orders = kept
    plan.warnings.extend(item for item in warnings if item not in plan.warnings)
    return plan.warnings

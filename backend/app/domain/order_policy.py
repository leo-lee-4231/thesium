from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from app.domain.decision import TradeOrder


def _decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _int(value: object, default: int) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def filter_orders_by_thesis(
    orders: list[TradeOrder],
    thesis_content: dict[str, Any],
    *,
    spot_quantity: Decimal = Decimal("0"),
    derivative_side: str | None = None,
    derivative_quantity: Decimal = Decimal("0"),
) -> list[str]:
    """Enforce Thesis position/derivative constraints by removing disallowed orders.

    Returns warnings describing removed orders. HOLD/NONE are retained.
    """
    intent = thesis_content.get("derivative_intent") or {}
    position = thesis_content.get("position_intent") or {}
    risk = thesis_content.get("risk") or {}
    allow_perpetual = intent.get("allow_perpetual")
    allow_short = intent.get("allow_short")
    allow_add = position.get("allow_add")
    allow_reduce = position.get("allow_reduce")
    avoid_full_exit = position.get("avoid_full_exit")
    max_concurrent = _int(risk.get("max_concurrent_positions"), 0)

    planned_spot = spot_quantity > 0
    planned_perp = derivative_quantity > 0
    kept: list[TradeOrder] = []
    warnings: list[str] = []

    def drop(order: TradeOrder, reason: str) -> None:
        warnings.append(f"dropped {order.market_type} {order.action}: {reason}")

    for order in orders:
        action = order.action
        if action in {"HOLD", "NONE"}:
            kept.append(order)
            continue
        if order.market_type == "PERP":
            opening = action in {"OPEN_LONG", "OPEN_SHORT"}
            increasing = action in {"INCREASE_LONG", "INCREASE_SHORT"}
            reducing = action in {"REDUCE_LONG", "REDUCE_SHORT"}
            closing = action in {"CLOSE_LONG", "CLOSE_SHORT"}
            if allow_perpetual is False and (opening or increasing or action == "ADJUST_MARGIN"):
                drop(order, "allow_perpetual=false")
                continue
            if allow_short is False and action in {"OPEN_SHORT", "INCREASE_SHORT"}:
                drop(order, "allow_short=false")
                continue
            if allow_add is False and increasing and derivative_quantity > 0:
                drop(order, "allow_add=false")
                continue
            if allow_reduce is False and reducing:
                drop(order, "allow_reduce=false")
                continue
            if avoid_full_exit is True and closing:
                drop(order, "avoid_full_exit=true")
                continue
            quantity = _decimal(order.quantity_base)
            if reducing and quantity is not None and derivative_quantity > 0:
                if quantity > derivative_quantity:
                    drop(order, "reduce quantity exceeds position")
                    continue
                if avoid_full_exit is True and quantity >= derivative_quantity:
                    drop(order, "avoid_full_exit=true")
                    continue
            if opening and not planned_perp:
                if (
                    max_concurrent > 0
                    and int(planned_spot) + int(planned_perp) + 1 > max_concurrent
                ):
                    drop(order, f"max_concurrent_positions={max_concurrent}")
                    continue
                planned_perp = True
        else:
            quantity = _decimal(order.quantity_base)
            if action == "BUY" and allow_add is False and spot_quantity > 0:
                drop(order, "allow_add=false")
                continue
            if action in {"SELL", "REDUCE"}:
                if spot_quantity <= 0:
                    drop(order, "no spot position")
                    continue
                if allow_reduce is False:
                    drop(order, "allow_reduce=false")
                    continue
                if quantity is not None and quantity > spot_quantity:
                    drop(order, "sell quantity exceeds position")
                    continue
                if avoid_full_exit is True and quantity is not None and quantity >= spot_quantity:
                    drop(order, "avoid_full_exit=true")
                    continue
            if action == "BUY" and not planned_spot:
                if (
                    max_concurrent > 0
                    and int(planned_spot) + int(planned_perp) + 1 > max_concurrent
                ):
                    drop(order, f"max_concurrent_positions={max_concurrent}")
                    continue
                planned_spot = True
        kept.append(order)

    orders[:] = kept
    return warnings

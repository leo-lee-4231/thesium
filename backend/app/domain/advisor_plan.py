from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from app.domain.decision import StopLossPlan, TradeOrder

_PRICE_QUANT = Decimal("0.00000001")
_DEFAULT_ATR_MULTIPLE = Decimal("1.5")
_MIN_STOP_PCT = Decimal("0.005")
_MIN_SIZE_FRACTION = Decimal("0.01")
_ENTRY_STRATEGIES = {
    "PULLBACK_ENTRY",
    "BREAKOUT_ENTRY",
    "SCALE_IN",
    "TREND_FOLLOW",
}
_EXIT_STRATEGIES = {"TAKE_PROFIT", "SCALE_OUT", "STOP_LOSS", "EXIT"}


def _decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _fmt(value: Decimal) -> str:
    return f"{value.quantize(_PRICE_QUANT, rounding=ROUND_HALF_UP):f}"


def _context_price(context: dict[str, Any], market_type: str) -> Decimal | None:
    market = context.get("market") or {}
    if market_type == "PERP":
        derivatives = market.get("derivatives") or {}
        mark = _decimal(derivatives.get("mark_price"))
        if mark is not None and mark > 0:
            return mark
    quote = market.get("quote") or {}
    return _decimal(quote.get("price"))


def _technical(context: dict[str, Any]) -> dict[str, Any]:
    market = context.get("market") or {}
    technical = market.get("technical") or {}
    return technical if isinstance(technical, dict) else {}


def _timeframe(context: dict[str, Any], name: str) -> dict[str, Any]:
    frames = _technical(context).get("timeframes") or {}
    value = frames.get(name) if isinstance(frames, dict) else None
    return value if isinstance(value, dict) else {}


def _atr(context: dict[str, Any], price: Decimal) -> Decimal:
    technical = _technical(context)
    frames = technical.get("timeframes") or {}
    candidates: list[Decimal] = []
    if isinstance(frames, dict):
        for name in ("4h", "1h", "1d"):
            value = _decimal((frames.get(name) or {}).get("atr14"))
            if value is not None and value > 0:
                candidates.append(value)
    if candidates:
        return candidates[0]
    return price * Decimal("0.02")


def _latest_indicator(context: dict[str, Any], key: str) -> Decimal | None:
    market = context.get("market") or {}
    bars_by_timeframe = market.get("recent_bars") or {}
    for name in ("1h", "4h", "1d"):
        bars = bars_by_timeframe.get(name) or []
        for bar in reversed(bars):
            value = _decimal(bar.get(key))
            if value is not None:
                return value
    return None


def _swing_prices(context: dict[str, Any], key: str) -> list[Decimal]:
    technical = _technical(context)
    frames = technical.get("timeframes") or {}
    values: list[Decimal] = []
    if isinstance(frames, dict):
        for frame in frames.values():
            if not isinstance(frame, dict):
                continue
            for item in frame.get(key) or []:
                if isinstance(item, dict):
                    price = _decimal(item.get("price"))
                    if price is not None and price > 0:
                        values.append(price)
    return values


def _nearest_below(values: list[Decimal], price: Decimal) -> Decimal | None:
    candidates = [value for value in values if value < price]
    return max(candidates) if candidates else None


def _nearest_above(values: list[Decimal], price: Decimal) -> Decimal | None:
    candidates = [value for value in values if value > price]
    return min(candidates) if candidates else None


def _thesis_target(
    context: dict[str, Any], price: Decimal, side: str
) -> Decimal | None:
    progress = context.get("thesis_progress") or {}
    targets = progress.get("targets") or []
    candidates: list[Decimal] = []
    for row in targets:
        if not isinstance(row, dict):
            continue
        target = _decimal(row.get("target_price"))
        if target is None or target <= 0:
            continue
        if side == "LONG" and target > price:
            candidates.append(target)
        if side == "SHORT" and target < price:
            candidates.append(target)
    if not candidates:
        return None
    return min(candidates) if side == "LONG" else max(candidates)


def _reference_price(
    order: TradeOrder,
    context: dict[str, Any],
    *,
    price: Decimal,
    side: str,
    strategy: str,
    atr: Decimal,
) -> Decimal | None:
    reference = (order.reference or "").upper()
    if reference == "CURRENT":
        return price
    if reference == "EMA20":
        return _latest_indicator(context, "ema20")
    if reference == "EMA50":
        return _latest_indicator(context, "ema50")
    if reference == "SUPPORT":
        return _nearest_below(_swing_prices(context, "swing_lows"), price)
    if reference == "RESISTANCE":
        return _nearest_above(_swing_prices(context, "swing_highs"), price)
    if reference == "RECENT_LOW":
        values = sorted(_swing_prices(context, "swing_lows"))
        return values[-1] if values else None
    if reference == "RECENT_HIGH":
        values = sorted(_swing_prices(context, "swing_highs"))
        return values[-1] if values else None
    if reference == "THESIS_TARGET":
        return _thesis_target(context, price, side)
    if reference == "ATR":
        return price - atr if side == "LONG" else price + atr
    if strategy in _EXIT_STRATEGIES:
        if side == "LONG":
            return _nearest_above(_swing_prices(context, "swing_highs"), price) or (
                price + atr
            )
        return _nearest_below(_swing_prices(context, "swing_lows"), price) or (
            price - atr
        )
    if strategy in {"BREAKOUT_ENTRY", "TREND_FOLLOW"}:
        if side == "LONG":
            level = _nearest_above(_swing_prices(context, "swing_highs"), price)
            return max(price, level) if level is not None else price
        level = _nearest_below(_swing_prices(context, "swing_lows"), price)
        return min(price, level) if level is not None else price
    # Pullback / scale-in: prefer a support below current, resistance above.
    if side == "LONG":
        return _nearest_below(_swing_prices(context, "swing_lows"), price)
    return _nearest_above(_swing_prices(context, "swing_highs"), price)


def _round_price(value: Decimal, tick: Decimal | None) -> Decimal:
    step = tick if tick is not None and tick > 0 else _PRICE_QUANT
    return (value / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step


def _tick(context: dict[str, Any], market_type: str) -> Decimal | None:
    market = context.get("market") or {}
    specs = market.get("instrument_specs") or {}
    key = "SWAP" if market_type == "PERP" else "SPOT"
    spec = specs.get(key) if isinstance(specs, dict) else None
    return _decimal(spec.get("tick_size")) if isinstance(spec, dict) else None


def _entry_price(
    order: TradeOrder,
    context: dict[str, Any],
    *,
    price: Decimal,
    side: str,
    strategy: str,
    atr: Decimal,
) -> tuple[Decimal, str]:
    if (order.trigger or "").upper() == "IMMEDIATE":
        return price, "market"

    if order.zone_low is not None or order.zone_high is not None:
        low = _decimal(order.zone_low)
        high = _decimal(order.zone_high)
        candidates = [value for value in (low, high) if value is not None and value > 0]
        if candidates:
            return sum(candidates) / Decimal(len(candidates)), "zone"

    reference_price = _decimal(order.reference_price)
    if reference_price is not None and reference_price > 0:
        return reference_price, "model_reference"

    reference = _reference_price(
        order, context, price=price, side=side, strategy=strategy, atr=atr
    )
    if reference is not None and reference > 0:
        return reference, "technical"

    if strategy in {"BREAKOUT_ENTRY", "TREND_FOLLOW"}:
        return price, "current"
    if strategy in _EXIT_STRATEGIES:
        return price, "current"
    return (price - atr * Decimal("0.5") if side == "LONG" else price + atr * Decimal("0.5"), "atr")


def _nearest_structure_below(context: dict[str, Any], price: Decimal) -> Decimal | None:
    return _nearest_below(_swing_prices(context, "swing_lows"), price)


def _nearest_structure_above(context: dict[str, Any], price: Decimal) -> Decimal | None:
    return _nearest_above(_swing_prices(context, "swing_highs"), price)


def _stop_price(
    order: TradeOrder,
    context: dict[str, Any],
    thesis_content: dict[str, Any],
    *,
    entry: Decimal,
    side: str,
    atr: Decimal,
) -> tuple[Decimal, str]:
    risk = thesis_content.get("risk") or {}
    intent = thesis_content.get("derivative_intent") or {}
    explicit = (
        intent.get("long_stop_loss_price")
        if side == "LONG"
        else intent.get("short_stop_loss_price")
    ) or risk.get("stop_loss_price")
    explicit_value = _decimal(explicit)
    if explicit_value is not None and explicit_value > 0:
        valid = (side == "LONG" and explicit_value < entry) or (
            side == "SHORT" and explicit_value > entry
        )
        if valid:
            return explicit_value, "USER"

    base_distance = max(atr * _DEFAULT_ATR_MULTIPLE, entry * _MIN_STOP_PCT)
    if side == "LONG":
        structure = _nearest_structure_below(context, entry)
        if (
            structure is not None
            and entry - atr * Decimal("3") <= structure <= entry - atr * Decimal("0.75")
        ):
            return structure - atr * Decimal("0.25"), "DERIVED"
        return entry - base_distance, "DERIVED"
    structure = _nearest_structure_above(context, entry)
    if (
        structure is not None
        and entry + atr * Decimal("0.75") <= structure <= entry + atr * Decimal("3")
    ):
        return structure + atr * Decimal("0.25"), "DERIVED"
    return entry + base_distance, "DERIVED"


def _target_price(
    context: dict[str, Any],
    *,
    entry: Decimal,
    side: str,
    stop: Decimal,
    atr: Decimal,
) -> Decimal | None:
    target = _thesis_target(context, entry, side)
    if target is not None:
        return target
    if side == "LONG":
        level = _nearest_structure_above(context, entry)
        if level is not None:
            return level
        return entry + abs(entry - stop) * Decimal("2")
    level = _nearest_structure_below(context, entry)
    if level is not None:
        return level
    return entry - abs(stop - entry) * Decimal("2")


def _max_leverage(thesis_content: dict[str, Any]) -> Decimal | None:
    intent = thesis_content.get("derivative_intent") or {}
    return _decimal(intent.get("max_leverage"))


def _current_quantity(context: dict[str, Any], market_type: str) -> Decimal:
    if market_type == "SPOT":
        state = (context.get("spot_position") or {}).get("state") or {}
        return _decimal(state.get("quantity")) or Decimal("0")
    state = (context.get("derivative_position") or {}).get("state") or {}
    return _decimal(state.get("quantity_base")) or Decimal("0")


def _fraction(order: TradeOrder, default: Decimal) -> Decimal:
    value = _decimal(order.size_fraction_pct)
    if value is None or value <= 0:
        return default
    return min(Decimal("100"), max(_MIN_SIZE_FRACTION, value))


def _is_entry_action(action: str) -> bool:
    return action in {"BUY", "OPEN_LONG", "OPEN_SHORT", "INCREASE_LONG", "INCREASE_SHORT"}


def _is_exit_action(action: str) -> bool:
    return action in {
        "SELL",
        "REDUCE",
        "REDUCE_LONG",
        "REDUCE_SHORT",
        "CLOSE_LONG",
        "CLOSE_SHORT",
        "EXIT",
    }


def _side(action: str) -> str:
    if action in {"OPEN_SHORT", "INCREASE_SHORT", "REDUCE_SHORT", "CLOSE_SHORT"}:
        return "SHORT"
    return "LONG"


def _default_fraction(action: str) -> Decimal:
    if action in {"SELL", "CLOSE_LONG", "CLOSE_SHORT"}:
        return Decimal("100")
    return Decimal("25")


def build_orders_from_intents(
    orders: list[TradeOrder],
    *,
    context: dict[str, Any],
    thesis_content: dict[str, Any],
) -> list[str]:
    """Turn model strategy intents into exact orders using deterministic tools.

    Only orders that carry a ``strategy`` are treated as intents. Legacy orders
    with explicit price/quantity/stop are left untouched for compatibility.
    """
    warnings: list[str] = []
    allocation = context.get("allocation") or {}
    for order in orders:
        action = order.action
        if action in {"HOLD", "NONE"}:
            continue
        if order.strategy in {"HOLD", "WAIT"}:
            continue
        if order.strategy is None:
            continue
        # The calculator owns all exact price/size/risk fields for intents.
        order.price = None
        order.quantity_base = None
        order.stop_loss = None
        order.take_profit_price = None
        order.order_type = "LIMIT"
        price_now = _context_price(context, order.market_type)
        if price_now is None or price_now <= 0:
            warnings.append("market price unavailable; intent not converted")
            continue
        strategy = order.strategy.upper()
        side = _side(action)
        atr = _atr(context, price_now)
        entry, entry_source = _entry_price(
            order, context, price=price_now, side=side, strategy=strategy, atr=atr
        )
        tick = _tick(context, order.market_type)
        entry = _round_price(entry, tick)
        if entry <= 0:
            warnings.append(f"computed invalid entry for {action}; skipped")
            continue

        stop, stop_source = _stop_price(
            order, context, thesis_content, entry=entry, side=side, atr=atr
        )
        stop = _round_price(stop, tick)
        if side == "LONG" and stop >= entry:
            stop = entry - (tick or Decimal("0.01"))
        if side == "SHORT" and stop <= entry:
            stop = entry + (tick or Decimal("0.01"))
        if stop <= 0:
            warnings.append(f"computed invalid stop for {action}; skipped")
            continue

        fraction = _fraction(order, _default_fraction(action))
        if _is_entry_action(action):
            budget_key = (
                "spot_remaining_capital_usd"
                if order.market_type == "SPOT"
                else "perp_remaining_capital_usd"
            )
            budget = _decimal(allocation.get(budget_key))
            if budget is None:
                budget = _decimal(allocation.get("remaining_capital_usd"))
            if budget is None or budget <= 0:
                warnings.append(f"no remaining capital budget for {action}; skipped")
                continue
            amount = budget * fraction / Decimal("100")
            if order.market_type == "SPOT":
                quantity = amount / entry
            else:
                state = (context.get("derivative_position") or {}).get("state") or {}
                current_leverage = _decimal(state.get("leverage"))
                leverage = (
                    _decimal(order.leverage)
                    or current_leverage
                    or _max_leverage(thesis_content)
                    or Decimal("1")
                )
                if leverage <= 0:
                    leverage = Decimal("1")
                quantity = (amount * leverage) / entry
                order.leverage = str(leverage)
            if quantity <= 0:
                warnings.append(f"computed zero quantity for {action}; skipped")
                continue
        elif _is_exit_action(action):
            current = _current_quantity(context, order.market_type)
            if current <= 0:
                warnings.append(f"no position to {action}; skipped")
                continue
            quantity = current * fraction / Decimal("100")
            if action in {"CLOSE_LONG", "CLOSE_SHORT", "SELL"}:
                quantity = current
        else:
            warnings.append(f"unsupported advisor action {action}; skipped")
            continue

        order.price = _fmt(entry)
        order.quantity_base = _fmt(quantity)
        order.stop_loss = StopLossPlan(
            price=_fmt(stop), source="USER" if stop_source == "USER" else "DERIVED"
        )
        if order.invalidation:
            order.stop_loss.warnings.append(str(order.invalidation))
        if _is_entry_action(action):
            target = _target_price(context, entry=entry, side=side, stop=stop, atr=atr)
            if target is not None:
                target = _round_price(target, tick)
                if (side == "LONG" and target > entry) or (side == "SHORT" and target < entry):
                    order.take_profit_price = _fmt(target)
        elif _is_exit_action(action):
            order.take_profit_price = None
        immediate = (order.trigger or "").upper() == "IMMEDIATE"
        if strategy == "STOP_LOSS":
            order.order_type = "MARKET" if immediate else "STOP"
        elif strategy == "EXIT":
            order.order_type = "MARKET" if immediate else "LIMIT"
        else:
            order.order_type = "LIMIT"
        order.strategy = strategy  # type: ignore[assignment]
        order.size_fraction_pct = _fmt(fraction)
        if entry_source == "atr":
            order.invalidation = order.invalidation or "entry derived from ATR fallback"
    orders[:] = [
        order
        for order in orders
        if not (
            order.strategy
            and order.strategy not in {"HOLD", "WAIT"}
            and (not order.price or not order.quantity_base)
        )
    ]
    return warnings

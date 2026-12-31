from __future__ import annotations

from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

from app.domain.decision import DecisionOutput, StopLossPlan, TradeOrder

_QTY_QUANT = Decimal("0.00000001")
_USD_QUANT = Decimal("0.01")
_PCT_QUANT = Decimal("0.01")
_MAINTENANCE_MARGIN_RATE = Decimal("0.005")
_LONG_ACTIONS = {"BUY", "OPEN_LONG", "INCREASE_LONG", "REDUCE_LONG", "CLOSE_LONG"}
_SHORT_ACTIONS = {"OPEN_SHORT", "INCREASE_SHORT", "REDUCE_SHORT", "CLOSE_SHORT"}


def _decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    text = str(value).strip().replace(",", "").replace("_", "")
    if text.lower().endswith("x"):
        text = text[:-1]
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _fmt(value: Decimal, quantum: Decimal) -> str:
    return f"{value.quantize(quantum, rounding=ROUND_DOWN):f}"


def _warn(recommendation: Any, message: str) -> None:
    stop = recommendation.stop_loss
    if stop is not None and message not in stop.warnings:
        stop.warnings.append(message)


def _existing_risk(
    derivative_position: dict[str, Any] | None,
    risk_plan: dict[str, Any] | None,
) -> tuple[Decimal, list[str]]:
    if derivative_position is None:
        return Decimal("0"), []

    warnings: list[str] = []
    consumed = Decimal("0")
    plan = risk_plan or {}
    stop_loss = _decimal(plan.get("loss_at_stop_usd")) or _decimal(
        plan.get("risk_amount_usd")
    )
    if stop_loss is not None and stop_loss > 0:
        consumed += stop_loss
    else:
        warnings.append("existing position risk is not quantified; remaining budget is approximate")

    metrics = derivative_position.get("metrics") or {}
    unrealized = _decimal(metrics.get("unrealized_pnl"))
    if unrealized is not None and unrealized < 0:
        consumed += abs(unrealized)
    return consumed, warnings


def apply_trade_plan(
    output: DecisionOutput,
    thesis_content: dict[str, Any],
    *,
    derivative_position: dict[str, Any] | None = None,
    risk_plan: dict[str, Any] | None = None,
) -> list[str]:
    """Replace model arithmetic with deterministic risk-budget sizing.

    The LLM still chooses direction, entry and invalidation. This function only
    derives position size and validates that those choices are internally
    consistent with the explicit Thesis risk limits.
    """
    recommendation = output.derivative_recommendation
    if recommendation is None or recommendation.action not in {"OPEN_LONG", "OPEN_SHORT"}:
        return []

    entry = _decimal(recommendation.entry_price)
    stop = _decimal(recommendation.stop_loss.price) if recommendation.stop_loss else None
    if entry is None or stop is None or entry <= 0 or stop <= 0:
        return ["entry_price and stop_loss.price are required to size the trade"]
    if recommendation.action == "OPEN_LONG" and stop >= entry:
        return ["OPEN_LONG stop_loss must be below entry_price"]
    if recommendation.action == "OPEN_SHORT" and stop <= entry:
        return ["OPEN_SHORT stop_loss must be above entry_price"]

    risk = thesis_content.get("risk") or {}
    intent = thesis_content.get("derivative_intent") or {}
    equity = _decimal(risk.get("account_equity_usd"))
    risk_budget = _decimal(risk.get("risk_budget_usd"))
    warnings: list[str] = []

    drawdown_pct = _decimal(risk.get("max_drawdown_pct"))
    max_account_risk = (
        equity * drawdown_pct / Decimal("100")
        if equity is not None and drawdown_pct is not None
        else None
    )
    explicit_risk = risk_budget
    if explicit_risk is None and equity is not None:
        risk_pct = _decimal(risk.get("max_risk_per_trade_pct"))
        if risk_pct is not None:
            explicit_risk = equity * risk_pct / Decimal("100")

    model_risk = (
        _decimal(recommendation.stop_loss.risk_amount_usd)
        if recommendation.stop_loss is not None
        else None
    )
    consumed, existing_warnings = _existing_risk(derivative_position, risk_plan)
    warnings.extend(existing_warnings)
    remaining_drawdown = (
        max_account_risk - consumed if max_account_risk is not None else None
    )
    budget_exhausted = False
    if derivative_position is None:
        # With no position, allow the account drawdown cap as the first trade's
        # risk budget when no explicit per-trade limit exists.
        risk_budget = explicit_risk or max_account_risk
        if risk_budget is not None and explicit_risk is None:
            warnings.append(
                "using max_drawdown_pct as the first trade risk budget; "
                "add max_risk_per_trade_pct or risk_budget_usd to tighten it"
            )
    else:
        # With a position, existing stop risk and unrealized loss consume the
        # account drawdown budget before a new trade can size itself.
        if remaining_drawdown is not None and remaining_drawdown <= 0:
            warnings.append("existing position consumes the full max_drawdown budget")
            risk_budget = None
            budget_exhausted = True
        elif remaining_drawdown is not None:
            risk_budget = (
                min(explicit_risk, remaining_drawdown)
                if explicit_risk is not None
                else remaining_drawdown
            )
            warnings.append(
                f"remaining drawdown budget after existing risk: "
                f"{_fmt(remaining_drawdown, _USD_QUANT)} USDT"
            )
        else:
            risk_budget = explicit_risk

    if risk_budget is None and not budget_exhausted and model_risk is not None:
        risk_budget = model_risk
        warnings.append(
            "using model-provided risk_amount_usd because Thesis risk budget/equity is incomplete"
        )

    if risk_budget is None or risk_budget <= 0:
        warnings.append("cannot size: missing account_equity_usd/risk_budget_usd")
        recommendation.quantity_base = None
        recommendation.notional_usd = None
        recommendation.margin_usd = None
        for message in warnings:
            _warn(recommendation, message)
        return warnings

    leverage = _decimal(recommendation.leverage) or _decimal(intent.get("max_leverage"))
    max_leverage = _decimal(intent.get("max_leverage"))
    if leverage is None or leverage <= 0:
        warnings.append("cannot size margin: missing leverage/max_leverage")
        leverage = None
    elif max_leverage is not None and leverage > max_leverage:
        leverage = max_leverage
        warnings.append(f"leverage capped at max_leverage={_fmt(max_leverage, _PCT_QUANT)}")

    distance = abs(entry - stop)
    quantity = risk_budget / distance
    notional = quantity * entry
    margin = notional / leverage if leverage is not None else None

    max_margin = _decimal(intent.get("max_margin_usd"))
    if margin is not None and max_margin is not None and margin > max_margin:
        margin = max_margin
        quantity = margin * leverage / entry
        notional = quantity * entry
        # The actual risk at the stop is now lower than the original budget.
        risk_budget = quantity * distance
        warnings.append(
            f"quantity reduced to respect max_margin_usd={_fmt(max_margin, _USD_QUANT)}"
        )

    recommendation.quantity_base = _fmt(quantity, _QTY_QUANT)
    recommendation.notional_usd = _fmt(notional, _USD_QUANT)
    recommendation.margin_usd = _fmt(margin, _USD_QUANT) if margin is not None else None
    if leverage is not None:
        recommendation.leverage = _fmt(leverage, _PCT_QUANT)

    if recommendation.stop_loss is not None:
        recommendation.stop_loss.risk_amount_usd = _fmt(risk_budget, _USD_QUANT)
        recommendation.stop_loss.distance_pct = _fmt(
            distance / entry * Decimal("100"), _PCT_QUANT
        )
        if equity is not None and equity > 0:
            recommendation.stop_loss.risk_pct_equity = _fmt(
                risk_budget / equity * Decimal("100"), _PCT_QUANT
            )
        for message in warnings:
            _warn(recommendation, message)

    return warnings


_ORDER_CAPITAL_ACTIONS = {
    "OPEN_LONG",
    "OPEN_SHORT",
    "INCREASE_LONG",
    "INCREASE_SHORT",
}
_RISK_ACTIONS = {"BUY", "OPEN_LONG", "OPEN_SHORT", "INCREASE_LONG", "INCREASE_SHORT"}


_FEE_RATE_PCT = Decimal("0.05")
_SLIPPAGE_PCT = Decimal("0.05")
_FUNDING_INTERVALS_PER_DAY = Decimal("3")


def _align_quantity(
    quantity: Decimal, spec: dict[str, Any] | None, is_perp: bool
) -> tuple[Decimal, Decimal | None]:
    if not spec:
        return quantity, None
    if is_perp:
        contract_size = _decimal(spec.get("contract_size"))
        step = _decimal(spec.get("size_step")) or Decimal("1")
        min_size = _decimal(spec.get("min_size")) or step
        if contract_size is None or contract_size <= 0 or step <= 0:
            return quantity, None
        raw_contracts = quantity / contract_size
        contracts = (raw_contracts / step).to_integral_value(rounding=ROUND_DOWN) * step
        if min_size is not None and contracts < min_size:
            return Decimal("0"), Decimal("0")
        return contracts * contract_size, contracts
    step = _decimal(spec.get("size_step"))
    min_size = _decimal(spec.get("min_size"))
    if step is not None and step > 0:
        quantity = (quantity / step).to_integral_value(rounding=ROUND_DOWN) * step
    if min_size is not None and quantity < min_size:
        return Decimal("0"), None
    return quantity, None


def _risk_components(
    quantity: Decimal,
    price: Decimal,
    stop: Decimal | None,
    notional: Decimal,
    is_perp: bool,
    funding_rate: Decimal | None,
) -> tuple[Decimal | None, Decimal, Decimal, Decimal, Decimal | None]:
    if stop is None:
        return None, Decimal("0"), Decimal("0"), Decimal("0"), None
    price_risk = quantity * abs(price - stop)
    fees = notional * _FEE_RATE_PCT / Decimal("100") * Decimal("2")
    slippage = notional * _SLIPPAGE_PCT / Decimal("100")
    funding_value = _decimal(funding_rate) or Decimal("0")
    funding = (
        abs(funding_value) * notional * _FUNDING_INTERVALS_PER_DAY
        if is_perp
        else Decimal("0")
    )
    total = price_risk + fees + slippage + funding
    return price_risk, fees, slippage, funding, total


def apply_order_plan(
    orders: list[TradeOrder],
    thesis_content: dict[str, Any],
    *,
    allocation: dict[str, Any] | None = None,
    derivative_position: dict[str, Any] | None = None,
    instrument_specs: dict[str, dict[str, Any]] | None = None,
    funding_rate: Decimal | None = None,
) -> list[str]:
    """Fill derived sizing fields on trade orders and enforce capital/risk caps.

    Model-provided quantities are preserved unless they would exceed the
    remaining capital or risk budget; in that case they are scaled down.
    All derived fields (notional/margin/contracts/risk) are owned by this function.
    """
    if not orders:
        return []

    risk = thesis_content.get("risk") or {}
    intent = thesis_content.get("derivative_intent") or {}
    equity = _decimal(risk.get("account_equity_usd"))
    max_leverage = _decimal(intent.get("max_leverage"))
    max_margin = _decimal(intent.get("max_margin_usd"))
    current_leverage = None
    if derivative_position:
        current_leverage = _decimal(
            (derivative_position.get("state") or {}).get("leverage")
        )

    remaining_capital = None
    remaining_by_market: dict[str, Decimal] = {}
    if allocation:
        remaining_capital = _decimal(allocation.get("remaining_capital_usd"))
        for market, key in (
            ("SPOT", "spot_remaining_capital_usd"),
            ("PERP", "perp_remaining_capital_usd"),
        ):
            value = _decimal(allocation.get(key))
            if value is not None:
                remaining_by_market[market] = value

    warnings: list[str] = []
    for order in orders:
        action = order.action
        # Derived fields are backend-owned; never trust model arithmetic.
        order.notional_usd = None
        order.margin_usd = None
        order.quantity_contracts = None
        order.contract_size = None
        order.min_size = None
        order.size_step = None
        order.tick_size = None
        order.estimated_liquidation_price = None
        if order.stop_loss is not None:
            order.stop_loss.risk_amount_usd = None
            order.stop_loss.risk_pct_equity = None
            order.stop_loss.distance_pct = None
            order.stop_loss.price_risk_usd = None
            order.stop_loss.fees_usd = None
            order.stop_loss.slippage_usd = None
            order.stop_loss.funding_usd = None
        if action in {"HOLD", "NONE"}:
            continue

        is_perp = order.market_type == "PERP"
        spec = (instrument_specs or {}).get("SWAP" if is_perp else "SPOT")
        if spec:
            order.instrument = spec.get("instrument")  # type: ignore[assignment]
            order.contract_size = _fmt(
                _decimal(spec.get("contract_size")) or Decimal("1"), _QTY_QUANT
            )
            order.min_size = (
                _fmt(_decimal(spec.get("min_size")) or Decimal("0"), _QTY_QUANT)
                if spec.get("min_size") is not None
                else None
            )
            order.size_step = (
                _fmt(_decimal(spec.get("size_step")) or Decimal("0"), _QTY_QUANT)
                if spec.get("size_step") is not None
                else None
            )
            order.tick_size = (
                _fmt(_decimal(spec.get("tick_size")) or Decimal("0"), _QTY_QUANT)
                if spec.get("tick_size") is not None
                else None
            )

        price = _decimal(order.price)
        if price is None or price <= 0:
            warnings.append(f"order missing valid price: action={action}")
            continue
        quantity = _decimal(order.quantity_base)
        stop = (
            _decimal(order.stop_loss.price)
            if order.stop_loss is not None and order.stop_loss.price
            else None
        )
        distance = abs(price - stop) if stop is not None and stop > 0 else None

        if quantity is None:
            warnings.append(f"order missing quantity_base: action={action}")
            continue
        if quantity <= 0:
            warnings.append(f"order quantity must be > 0: action={action}")
            continue

        quantity, contracts = _align_quantity(quantity, spec, is_perp)
        if quantity <= 0:
            warnings.append(f"order quantity below exchange minimum: action={action}")
            continue

        leverage = _decimal(order.leverage)
        if is_perp:
            if leverage is None:
                leverage = current_leverage or max_leverage
            if leverage is not None and leverage <= 0:
                leverage = None
            if max_leverage is not None and leverage is not None and leverage > max_leverage:
                leverage = max_leverage
                warnings.append(f"leverage capped at max_leverage={_fmt(max_leverage, _PCT_QUANT)}")
        if is_perp and order.margin_mode is None:
            order.margin_mode = "ISOLATED"
        if is_perp and action in {"REDUCE_LONG", "REDUCE_SHORT", "CLOSE_LONG", "CLOSE_SHORT"}:
            order.reduce_only = True

        if (
            is_perp
            and leverage is not None
            and leverage > 0
            and order.margin_mode == "ISOLATED"
            and action in _RISK_ACTIONS
        ):
            side = "LONG" if action in _LONG_ACTIONS else "SHORT"
            estimate = price * (
                Decimal("1") - Decimal("1") / leverage + _MAINTENANCE_MARGIN_RATE
                if side == "LONG"
                else Decimal("1") + Decimal("1") / leverage - _MAINTENANCE_MARGIN_RATE
            )
            order.estimated_liquidation_price = _fmt(estimate, _QTY_QUANT)
            if stop is not None and order.stop_loss is not None:
                invalid = (side == "LONG" and stop <= estimate) or (
                    side == "SHORT" and stop >= estimate
                )
                if invalid:
                    if side == "LONG":
                        new_stop = estimate + (price - estimate) * Decimal("0.2")
                        if new_stop >= price:
                            new_stop = price * Decimal("0.995")
                    else:
                        new_stop = estimate - (estimate - price) * Decimal("0.2")
                        if new_stop <= price:
                            new_stop = price * Decimal("1.005")
                    old_stop = stop
                    stop = new_stop
                    distance = abs(price - stop) if stop > 0 else None
                    order.stop_loss.price = _fmt(stop, _QTY_QUANT)
                    order.stop_loss.source = "DERIVED"
                    order.stop_loss.warnings.append(
                        f"建议止损 {_fmt(old_stop, _QTY_QUANT)} 位于估算强平价 "
                        f"{_fmt(estimate, _QTY_QUANT)} 之外，已调整为 {_fmt(stop, _QTY_QUANT)}"
                    )

        notional, margin = _order_amounts(quantity, price, is_perp, leverage)
        consumes_capital = (
            order.market_type == "SPOT" and action == "BUY"
        ) or (order.market_type == "PERP" and action in _ORDER_CAPITAL_ACTIONS)
        cost = notional if order.market_type == "SPOT" else margin

        # Cap by per-order margin limit for perpetual opening/increasing orders.
        if (
            is_perp
            and action in _ORDER_CAPITAL_ACTIONS
            and margin is not None
            and max_margin is not None
            and margin > max_margin
        ):
            quantity *= max_margin / margin
            quantity, contracts, notional, margin = _recalc_order(
                quantity, spec, is_perp, price, leverage
            )
            cost = margin
            warnings.append(
                f"quantity reduced to respect max_margin_usd={_fmt(max_margin, _USD_QUANT)}"
            )

        # Cap by market-specific budget when available, otherwise total capital.
        market_available = (
            remaining_by_market.get(order.market_type)
            if remaining_by_market
            else remaining_capital
        )
        if consumes_capital and cost is not None and market_available is not None:
            if market_available <= 0:
                warnings.append(f"no remaining capital for order action={action}")
                continue
            if cost > market_available:
                quantity *= market_available / cost
                quantity, contracts, notional, margin = _recalc_order(
                    quantity, spec, is_perp, price, leverage
                )
                cost = notional if order.market_type == "SPOT" else margin
                warnings.append(
                    f"order quantity scaled to remaining capital: action={action}"
                )

        price_risk, fees, slippage, funding, total_risk = _risk_components(
            quantity, price, stop, notional, is_perp, funding_rate
        )
        if quantity <= 0:
            warnings.append(f"order quantity below exchange minimum after sizing: {action}")
            continue

        if consumes_capital and cost is not None:
            if order.market_type in remaining_by_market:
                remaining_by_market[order.market_type] = max(
                    Decimal("0"), remaining_by_market[order.market_type] - cost
                )
            if remaining_capital is not None:
                remaining_capital = max(Decimal("0"), remaining_capital - cost)

        order.quantity_base = _fmt(quantity, _QTY_QUANT)
        order.quantity_contracts = (
            _fmt(contracts, _QTY_QUANT) if contracts is not None else None
        )
        order.notional_usd = _fmt(notional, _USD_QUANT)
        order.margin_usd = _fmt(margin, _USD_QUANT) if margin is not None else None
        if leverage is not None:
            order.leverage = _fmt(leverage, _PCT_QUANT)

        if order.stop_loss is None:
            order.stop_loss = StopLossPlan(price=None, source="DERIVED")
        if stop is not None and distance is not None:
            order.stop_loss.distance_pct = _fmt(
                distance / price * Decimal("100"), _PCT_QUANT
            )
            if action in _RISK_ACTIONS and total_risk is not None:
                order.stop_loss.price_risk_usd = _fmt(price_risk or Decimal("0"), _USD_QUANT)
                order.stop_loss.fees_usd = _fmt(fees, _USD_QUANT)
                order.stop_loss.slippage_usd = _fmt(slippage, _USD_QUANT)
                order.stop_loss.funding_usd = _fmt(funding, _USD_QUANT)
                order.stop_loss.risk_amount_usd = _fmt(total_risk, _USD_QUANT)
                if equity is not None and equity > 0:
                    order.stop_loss.risk_pct_equity = _fmt(
                        total_risk / equity * Decimal("100"), _PCT_QUANT
                    )
                cost_note = "risk_amount includes estimated fees/slippage/funding"
                if cost_note not in order.stop_loss.warnings:
                    order.stop_loss.warnings.append(cost_note)
                if (
                    is_perp
                    and order.margin_mode == "ISOLATED"
                    and margin is not None
                    and total_risk > margin
                ):
                    margin_warning = (
                        f"按止损价计算亏损 {_fmt(total_risk, _USD_QUANT)} USDT "
                        f"高于逐仓保证金 {_fmt(margin, _USD_QUANT)} USDT；"
                        f"{_fmt(leverage or Decimal('0'), _PCT_QUANT)}x 逐仓下价格通常会先强平，"
                        "实际最大亏损接近保证金（不含费用/滑点）。"
                    )
                    if margin_warning not in order.stop_loss.warnings:
                        order.stop_loss.warnings.append(margin_warning)

    return warnings


def _recalc_order(
    quantity: Decimal,
    spec: dict[str, Any] | None,
    is_perp: bool,
    price: Decimal,
    leverage: Decimal | None,
) -> tuple[Decimal, Decimal | None, Decimal, Decimal | None]:
    q, contracts = _align_quantity(quantity, spec, is_perp)
    notional, margin = _order_amounts(q, price, is_perp, leverage)
    return q, contracts, notional, margin


def _order_amounts(
    quantity: Decimal, price: Decimal, is_perp: bool, leverage: Decimal | None
) -> tuple[Decimal, Decimal | None]:
    notional = quantity * price
    margin = notional / leverage if is_perp and leverage is not None else None
    return notional, margin


def _remaining_risk(
    derivative_position: dict[str, Any] | None,
    risk_plan: dict[str, Any] | None,
    thesis_content: dict[str, Any],
) -> Decimal | None:
    risk = thesis_content.get("risk") or {}
    equity = _decimal(risk.get("account_equity_usd"))
    drawdown = _decimal(risk.get("max_drawdown_pct"))
    if equity is None or drawdown is None:
        return None
    total = equity * drawdown / Decimal("100")
    consumed, _ = _existing_risk(derivative_position, risk_plan)
    return max(Decimal("0"), total - consumed)

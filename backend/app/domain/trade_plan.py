from __future__ import annotations

from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any

from app.domain.decision import DecisionOutput

_QTY_QUANT = Decimal("0.00000001")
_USD_QUANT = Decimal("0.01")
_PCT_QUANT = Decimal("0.01")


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

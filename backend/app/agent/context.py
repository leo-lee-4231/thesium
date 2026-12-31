from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.daily_plan_service import DailyPlanService
from app.application.market_service import MarketService
from app.application.portfolio_service import PortfolioService
from app.application.thesis_service import ThesisService
from app.db.models import (
    Asset,
    DerivativePositionEvent,
    DerivativePositionSnapshot,
    Instrument,
    InvestmentDecision,
    InvestmentStream,
    InvestmentThesis,
    MarketSnapshot,
    PositionEvent,
    PositionSnapshot,
)
from app.domain.risk import RiskError, StopLossInput, derive_stop_loss
from app.infrastructure.market.base import Timeframe


class ContextError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class MonitorContext:
    stream: InvestmentStream
    asset: Asset
    thesis: InvestmentThesis | None
    quote: Any
    indicators: dict[str, dict[str, object]]
    recent_bars: dict[str, list[dict[str, object]]]
    instrument_specs: dict[str, dict[str, object]]
    derivatives: Any | None
    spot_position: dict[str, Any]
    derivative_position: dict[str, Any] | None
    risk_plan: dict[str, object] | None
    allocation: dict[str, object]
    daily_plan: dict[str, object] | None
    position_history: dict[str, object]
    recent_decisions: list[dict[str, object]]
    context: dict[str, Any]
    digest: str
    instrument: Instrument | None
    market_snapshot: MarketSnapshot | None
    position_snapshot: PositionSnapshot | None
    derivative_snapshot: DerivativePositionSnapshot | None


def _decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _int(value: object, default: int) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def quote_dict(quote: Any) -> dict[str, object]:
    return {
        "instrument": quote.instrument,
        "price": str(quote.price),
        "change_24h_pct": str(quote.change_24h_pct)
        if quote.change_24h_pct is not None
        else None,
        "high_24h": str(quote.high_24h) if quote.high_24h is not None else None,
        "low_24h": str(quote.low_24h) if quote.low_24h is not None else None,
        "volume_24h": str(quote.volume_24h) if quote.volume_24h is not None else None,
        "market_time": quote.market_time.isoformat(),
        "fetched_at": quote.fetched_at.isoformat(),
        "staleness": quote.staleness,
        "source": quote.source,
    }


def _bar_change_pct(bars: list[dict[str, object]]) -> Decimal | None:
    if len(bars) < 2:
        return None
    previous = _decimal(bars[-2].get("close"))
    latest = _decimal(bars[-1].get("close"))
    if previous is None or latest is None or previous <= 0:
        return None
    return (latest - previous) / previous * Decimal("100")


def market_movement(
    quote: Any, recent_bars: dict[str, list[dict[str, object]]]
) -> dict[str, object]:
    """Recent price-change data for the model; no forced alert/priority."""
    changes = {
        "1h": _bar_change_pct(recent_bars.get("1h") or []),
        "4h": _bar_change_pct(recent_bars.get("4h") or []),
        "24h": _decimal(quote.change_24h_pct)
        or _bar_change_pct(recent_bars.get("1d") or []),
    }
    price = _decimal(quote.price)
    high = _decimal(quote.high_24h)
    low = _decimal(quote.low_24h)
    return {
        "changes": {
            name: (str(change.quantize(Decimal("0.01"))) if change is not None else None)
            for name, change in changes.items()
        },
        "price": str(price) if price is not None else None,
        "from_high_24h_pct": str((price - high) / high * Decimal("100"))
        if price is not None and high is not None and high > 0
        else None,
        "from_low_24h_pct": str((price - low) / low * Decimal("100"))
        if price is not None and low is not None and low > 0
        else None,
        "note": "价格变动仅作参考；请结合成交量、趋势、RSI/MACD 和支撑阻力自行判断",
    }


def _volume_ratio(bars: list[dict[str, object]], period: int = 20) -> Decimal | None:
    if len(bars) < 2:
        return None
    current = _decimal(bars[-1].get("volume"))
    if current is None:
        return None
    previous = [
        value
        for bar in bars[:-1][-period:]
        if (value := _decimal(bar.get("volume"))) is not None
    ]
    if not previous:
        return None
    average = sum(previous) / Decimal(len(previous))
    if average <= 0:
        return None
    return current / average


def _swing_points(
    bars: list[dict[str, object]], lookback: int = 2, max_points: int = 3
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    usable = [bar for bar in bars if bar.get("confirmed", True)] or bars
    highs: list[dict[str, object]] = []
    lows: list[dict[str, object]] = []
    for index in range(lookback, len(usable) - lookback):
        high = _decimal(usable[index].get("high"))
        low = _decimal(usable[index].get("low"))
        if high is None or low is None:
            continue
        neighbor_highs = [
            _decimal(usable[j].get("high"))
            for j in range(index - lookback, index + lookback + 1)
            if j != index
        ]
        neighbor_lows = [
            _decimal(usable[j].get("low"))
            for j in range(index - lookback, index + lookback + 1)
            if j != index
        ]
        if all(value is not None and high > value for value in neighbor_highs):
            highs.append(
                {"price": str(high), "open_time": usable[index].get("open_time")}
            )
        if all(value is not None and low < value for value in neighbor_lows):
            lows.append(
                {"price": str(low), "open_time": usable[index].get("open_time")}
            )
    return highs[-max_points:], lows[-max_points:]


def technical_summary(recent_bars: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    """Generic OHLCV-derived context used by the advisor/calculator tools."""
    timeframes: dict[str, object] = {}
    for name in ("1h", "4h", "1d"):
        bars = recent_bars.get(name) or []
        last = bars[-1] if bars else {}
        atr = None
        for bar in reversed(bars):
            atr = _decimal(bar.get("atr14"))
            if atr is not None:
                break
        highs, lows = _swing_points(bars)
        timeframes[name] = {
            "bars": len(bars),
            "atr14": str(atr) if atr is not None else None,
            "volume_ratio": str(ratio) if (ratio := _volume_ratio(bars)) is not None else None,
            "ema20": last.get("ema20"),
            "ema50": last.get("ema50"),
            "swing_highs": highs,
            "swing_lows": lows,
        }
    return {
        "timeframes": timeframes,
        "note": (
            "仅使用 OHLCV 计算，适用于不同资产；数据不足时对应字段为空。"
            "ATR14 用于估算波动和止损距离，volume_ratio 为当前量/前 20 根均量，"
            "swing 点为近期局部高低点。"
        ),
    }


def thesis_progress(
    thesis: InvestmentThesis | None,
    quote_price: object,
    position_side: str | None = None,
) -> dict[str, object] | None:
    if thesis is None:
        return None
    price = _decimal(quote_price)
    content = thesis.structured_content or {}
    scenario_rows: list[dict[str, object]] = []
    for scenario in content.get("scenarios") or []:
        if not isinstance(scenario, dict):
            continue
        target = _decimal(scenario.get("target_price"))
        if target is None:
            continue
        direction = str(scenario.get("direction") or "").upper()
        distance: Decimal | None = None
        reached: bool | None = None
        if price is not None and price > 0:
            distance = (target - price) / price * Decimal("100")
            reached = (
                price >= target if direction == "UP" else price <= target
                if direction == "DOWN"
                else None
            )
        scenario_rows.append(
            {
                "id": scenario.get("id"),
                "direction": direction,
                "target_price": str(target),
                "distance_pct": str(distance.quantize(Decimal("0.01")))
                if distance is not None
                else None,
                "reached": reached,
                "time_horizon": scenario.get("time_horizon"),
                "description": scenario.get("description"),
            }
        )
    side = position_side or None
    if side == "SHORT":
        relevant = [row for row in scenario_rows if row.get("direction") == "DOWN"]
    elif side == "LONG":
        relevant = [row for row in scenario_rows if row.get("direction") == "UP"]
    else:
        relevant = scenario_rows
    if not relevant:
        relevant = scenario_rows
    nearest = None
    if relevant:
        with_distance = [
            row for row in relevant if row.get("distance_pct") not in (None, "")
        ]
        if with_distance:
            nearest = min(
                with_distance,
                key=lambda row: abs(Decimal(str(row["distance_pct"]))),
            )
    risk = content.get("risk") or {}
    take_profit = _decimal(risk.get("take_profit_price"))
    take_profit_reached = None
    if take_profit is not None and price is not None:
        take_profit_reached = (
            price <= take_profit if side == "SHORT" else price >= take_profit
        )
    target_reached = any(row.get("reached") is True for row in relevant) or bool(
        take_profit_reached
    )
    return {
        "position_side": side,
        "current_price": str(price) if price is not None else None,
        "targets": scenario_rows,
        "nearest_target": nearest,
        "target_reached": target_reached,
        "take_profit_price": str(take_profit) if take_profit is not None else None,
        "take_profit_reached": take_profit_reached,
        "note": "目标价和距离仅作参考；是否卖出/建仓需结合成交量、RSI/MACD、趋势和支撑阻力判断",
    }


def candle_dict(candle: Any) -> dict[str, object]:
    return {
        "open_time": candle.open_time.isoformat(),
        "open": str(candle.open),
        "high": str(candle.high),
        "low": str(candle.low),
        "close": str(candle.close),
        "volume": str(candle.volume),
        "confirmed": candle.confirmed,
    }


def recent_bar_payload(
    candles: list[Any], indicators: list[dict[str, object]], limit: int
) -> list[dict[str, object]]:
    """Merge OHLCV and indicator values into one row per bar."""
    if limit <= 0:
        return []
    indicators_by_time = {str(item.get("open_time")): item for item in indicators}
    rows: list[dict[str, object]] = []
    for candle in candles[-limit:]:
        row = candle_dict(candle)
        indicator = indicators_by_time.get(str(row["open_time"]), {})
        for key in (
            "ema20",
            "ema50",
            "rsi14",
            "macd",
            "macd_signal",
            "macd_hist",
            "volatility_pct",
            "atr14",
            "trend",
        ):
            if key in indicator:
                row[key] = indicator[key]
        rows.append(row)
    return rows


def derivatives_dict(overview: Any) -> dict[str, object]:
    return {
        "instrument": overview.instrument,
        "mark_price": str(overview.mark_price),
        "funding_rate": str(overview.funding_rate)
        if overview.funding_rate is not None
        else None,
        "next_funding_time": overview.next_funding_time.isoformat()
        if overview.next_funding_time
        else None,
        "open_interest": str(overview.open_interest)
        if overview.open_interest is not None
        else None,
        "market_time": overview.market_time.isoformat(),
        "staleness": overview.staleness,
    }


def thesis_dict(thesis: InvestmentThesis) -> dict[str, object]:
    content = dict(thesis.structured_content or {})
    risk = dict(content.get("risk") or {})
    # These optional bookkeeping fields are not trading constraints anymore.
    for key in ("max_drawdown_pct", "max_risk_per_trade_pct", "risk_budget_usd"):
        risk.pop(key, None)
    if risk:
        content["risk"] = risk
    else:
        content.pop("risk", None)
    return {
        "id": str(thesis.id),
        "version": thesis.version,
        "original_text": thesis.original_text,
        "final_text": thesis.final_text or thesis.original_text,
        "structured_content": content,
        "effective_from": thesis.effective_from.isoformat(),
    }


def risk_plan(thesis: InvestmentThesis | None, derivative: dict | None) -> dict[str, object] | None:
    if thesis is None or derivative is None:
        return None
    content = thesis.structured_content or {}
    risk = content.get("risk") or {}
    intent = content.get("derivative_intent") or {}
    state = derivative.get("state") or {}
    side = str(state.get("side", ""))
    if side not in {"LONG", "SHORT"}:
        return None

    equity = _decimal(risk.get("account_equity_usd"))
    max_drawdown = _decimal(risk.get("max_drawdown_pct"))
    if equity is None or max_drawdown is None:
        return {"error": "missing risk.account_equity_usd or max_drawdown_pct"}

    explicit = _decimal(
        intent.get("long_stop_loss_price")
        if side == "LONG"
        else intent.get("short_stop_loss_price")
    ) or _decimal(risk.get("stop_loss_price"))

    try:
        return derive_stop_loss(
            StopLossInput(
                side=side,
                entry_price=_decimal(state.get("entry_price")) or Decimal("0"),
                quantity_base=_decimal(state.get("quantity_base")) or Decimal("0"),
                account_equity_usd=equity,
                max_drawdown_pct=max_drawdown,
                max_concurrent_positions=_int(risk.get("max_concurrent_positions"), 5),
                max_risk_per_trade_pct=_decimal(risk.get("max_risk_per_trade_pct")),
                risk_budget_usd=_decimal(risk.get("risk_budget_usd")),
                explicit_stop=explicit,
                liquidation_price=_decimal(state.get("liquidation_price")),
            )
        )
    except RiskError as exc:
        return {"error": exc.message}


def _remaining_risk_budget(
    thesis: InvestmentThesis | None,
    derivative: dict[str, Any] | None,
    plan: dict[str, object] | None,
) -> Decimal | None:
    content = (thesis.structured_content or {}) if thesis else {}
    risk = content.get("risk") or {}
    equity = _decimal(risk.get("account_equity_usd"))
    drawdown = _decimal(risk.get("max_drawdown_pct"))
    if equity is None or drawdown is None:
        return None
    total = equity * drawdown / Decimal("100")
    consumed = Decimal("0")
    if isinstance(plan, dict):
        consumed += _decimal(plan.get("loss_at_stop_usd")) or Decimal("0")
        if not plan.get("loss_at_stop_usd"):
            consumed += _decimal(plan.get("risk_amount_usd")) or Decimal("0")
    metrics = (derivative or {}).get("metrics") or {}
    unrealized = _decimal(metrics.get("unrealized_pnl"))
    if unrealized is not None and unrealized < 0:
        consumed += abs(unrealized)
    return max(Decimal("0"), total - consumed)


def allocation_summary(
    thesis: InvestmentThesis | None,
    spot_position: dict[str, Any],
    derivative_position: dict[str, Any] | None,
    risk_plan_value: dict[str, object] | None,
) -> dict[str, object]:
    """Compute capital allocation deterministically for planning prompts.

    Basis: account equity from Thesis risk. Spot allocation is market value;
    perpetual allocation is margin (notional and leverage are reported separately).
    Target allocation supports separate spot/perp percentages, with the old
    preferred_position_pct kept as a fallback.
    """
    content = (thesis.structured_content or {}) if thesis else {}
    risk = content.get("risk") or {}
    intent = content.get("position_intent") or {}
    derivative_intent = content.get("derivative_intent") or {}
    equity = _decimal(risk.get("account_equity_usd"))
    spot_target_pct = _decimal(intent.get("spot_target_pct"))
    perp_target_pct = _decimal(intent.get("perp_target_margin_pct"))
    legacy_target_pct = _decimal(intent.get("preferred_position_pct"))
    split_targets = spot_target_pct is not None or perp_target_pct is not None
    warnings: list[str] = []

    if split_targets:
        spot_target_pct = spot_target_pct or Decimal("0")
        perp_target_pct = perp_target_pct or Decimal("0")
        target_pct = spot_target_pct + perp_target_pct
        target_source = "spot_perp_split"
    elif legacy_target_pct is not None:
        target_pct = legacy_target_pct
        target_source = "legacy_preferred_position_pct"
    else:
        target_pct = Decimal("100")
        target_source = "default_100"
        warnings.append("position_intent target pct missing; assuming 100%")

    max_position_pct = _decimal(risk.get("max_position_pct"))
    if (
        max_position_pct is not None
        and max_position_pct >= 0
        and target_pct > max_position_pct
    ):
        if split_targets and target_pct > 0:
            scale = max_position_pct / target_pct
            spot_target_pct = spot_target_pct * scale
            perp_target_pct = perp_target_pct * scale
        warnings.append(
            f"target allocation capped at risk.max_position_pct={max_position_pct}%"
        )
        target_pct = max_position_pct

    spot_state = spot_position.get("state") or {}
    spot_metrics = spot_position.get("metrics") or {}
    spot_qty = _decimal(spot_state.get("quantity")) or Decimal("0")
    spot_value = _decimal(spot_metrics.get("market_value")) or Decimal("0")

    derivative = derivative_position or {}
    derivative_state = derivative.get("state") or {}
    derivative_metrics = derivative.get("metrics") or {}
    perp_qty = _decimal(derivative_state.get("quantity_base")) or Decimal("0")
    perp_margin = _decimal(derivative_state.get("margin")) or Decimal("0")
    perp_notional = _decimal(derivative_metrics.get("notional")) or Decimal("0")
    open_position_count = int(spot_qty > 0) + int(perp_qty > 0)
    max_concurrent = _int(risk.get("max_concurrent_positions"), 0)
    if max_concurrent > 0 and open_position_count > max_concurrent:
        warnings.append(
            f"open positions {open_position_count} exceed "
            f"max_concurrent_positions={max_concurrent}"
        )

    min_liq_buffer = _decimal(derivative_intent.get("min_liquidation_buffer_pct"))
    if min_liq_buffer is not None:
        liq_price = derivative_state.get("liquidation_price")
        if liq_price in (None, ""):
            warnings.append(
                "min_liquidation_buffer_pct is set but no liquidation_price is recorded; "
                "cannot verify buffer for new positions"
            )

    allocated = spot_value + perp_margin
    current_pct: Decimal | None = None
    target_capital: Decimal | None = None
    remaining: Decimal | None = None
    remaining_pct: Decimal | None = None
    spot_target_capital: Decimal | None = None
    spot_remaining: Decimal | None = None
    perp_target_capital: Decimal | None = None
    perp_remaining: Decimal | None = None

    if equity is not None and equity > 0:
        current_pct = allocated / equity * Decimal("100")
        target_capital = equity * target_pct / Decimal("100")
        if split_targets:
            spot_target_capital = equity * spot_target_pct / Decimal("100")
            perp_target_capital = equity * perp_target_pct / Decimal("100")
            spot_remaining = max(Decimal("0"), spot_target_capital - spot_value)
            perp_remaining = max(Decimal("0"), perp_target_capital - perp_margin)
            remaining = spot_remaining + perp_remaining
        else:
            remaining = max(Decimal("0"), target_capital - allocated)
        remaining_pct = remaining / equity * Decimal("100")
    else:
        warnings.append("risk.account_equity_usd missing; capital allocation cannot be computed")

    if target_pct > Decimal("100"):
        warnings.append("total target allocation exceeds 100% of account equity")

    # Available markets: existing positions must remain editable; with no
    # position only markets with a positive target budget are suggested.
    allowed: list[str] = []
    if spot_qty > 0:
        allowed.append("SPOT")
    if perp_qty > 0:
        allowed.append("PERP")
    if not allowed:
        if split_targets:
            if spot_target_pct > 0:
                allowed.append("SPOT")
            if perp_target_pct > 0:
                allowed.append("PERP")
        if not allowed:
            allowed = ["SPOT", "PERP"]

    return {
        "basis": "account_equity_usd",
        "account_equity_usd": str(equity) if equity is not None else None,
        "target_position_pct": str(target_pct),
        "target_source": target_source,
        "target_capital_usd": str(target_capital) if target_capital is not None else None,
        "spot_target_pct": str(spot_target_pct) if split_targets else None,
        "spot_target_capital_usd": str(spot_target_capital)
        if spot_target_capital is not None
        else None,
        "spot_remaining_capital_usd": str(spot_remaining) if spot_remaining is not None else None,
        "perp_target_margin_pct": str(perp_target_pct) if split_targets else None,
        "perp_target_capital_usd": str(perp_target_capital)
        if perp_target_capital is not None
        else None,
        "perp_remaining_capital_usd": str(perp_remaining) if perp_remaining is not None else None,
        "spot_quantity": str(spot_qty),
        "spot_value_usd": str(spot_value),
        "perp_quantity_base": str(perp_qty),
        "perp_margin_usd": str(perp_margin),
        "perp_notional_usd": str(perp_notional),
        "allocated_capital_usd": str(allocated),
        "current_allocation_pct": f"{current_pct:.2f}" if current_pct is not None else None,
        "remaining_capital_usd": str(remaining) if remaining is not None else None,
        "remaining_allocation_pct": f"{remaining_pct:.2f}" if remaining_pct is not None else None,
        "allowed_market_types": allowed,
        "has_spot_position": spot_qty > 0,
        "has_perp_position": perp_qty > 0,
        "max_position_pct": str(max_position_pct) if max_position_pct is not None else None,
        "max_concurrent_positions": max_concurrent if max_concurrent > 0 else None,
        "open_position_count": open_position_count,
        "warnings": warnings,
    }


async def build_monitor_context(
    session: AsyncSession, market: MarketService, stream_id: UUID
) -> MonitorContext:
    stream = await session.get(InvestmentStream, stream_id)
    if stream is None:
        raise ContextError("NOT_FOUND", "investment stream not found")
    asset = await session.get(Asset, stream.asset_id)
    if asset is None:
        raise ContextError("NOT_FOUND", "asset not found")
    thesis = await ThesisService(session).active(stream_id)

    try:
        quote = await market.quote(asset.symbol, "SPOT")
    except Exception as exc:
        raise ContextError("MARKET_UNAVAILABLE", f"spot market unavailable: {exc}") from exc
    indicators = await market.indicators(
        asset.symbol, [Timeframe.H1, Timeframe.H4, Timeframe.D1], "SPOT"
    )
    recent_bars: dict[str, list[dict[str, object]]] = {}
    for timeframe, limit in (
        (Timeframe.H1, 24),
        (Timeframe.H4, 18),
        (Timeframe.D1, 14),
    ):
        bars = await market.recent_candles(asset.symbol, timeframe, limit, "SPOT")
        indicators_for_bars = await market.indicator_history(
            asset.symbol, timeframe, limit, "SPOT"
        )
        recent_bars[timeframe.value] = recent_bar_payload(bars, indicators_for_bars, limit)

    movement = market_movement(quote, recent_bars)
    instrument_specs: dict[str, dict[str, object]] = {}
    for market_type in ("SPOT", "SWAP"):
        try:
            instrument_specs[market_type] = await market.instrument_spec(
                asset.symbol, market_type
            )
        except Exception:  # noqa: BLE001 - specs are best-effort execution metadata
            continue

    derivatives = None
    try:
        derivatives = await market.derivatives(asset.symbol)
    except Exception:
        derivatives = None

    perp_mark = derivatives.mark_price if derivatives is not None else None
    portfolio = PortfolioService(session)
    spot_position = await portfolio.spot(stream_id, quote.price)
    derivative_position = await portfolio.derivative(stream_id, perp_mark)
    position_side = None
    if derivative_position is not None:
        position_side = ((derivative_position or {}).get("state") or {}).get("side")
    elif (_decimal(((spot_position or {}).get("state") or {}).get("quantity")) or Decimal("0")) > 0:
        position_side = "LONG"
    progress = thesis_progress(thesis, quote.price, position_side)
    plan = None
    allocation = allocation_summary(thesis, spot_position, derivative_position, plan)
    daily_plan_bundle = await DailyPlanService(session).latest(stream_id)
    daily_plan = None
    if daily_plan_bundle is not None and daily_plan_bundle.get("plan"):
        daily_plan = {
            "date": daily_plan_bundle.get("date"),
            "status": daily_plan_bundle.get("status"),
            "summary": (daily_plan_bundle["plan"] or {}).get("summary"),  # type: ignore[index]
            "orders": (daily_plan_bundle["plan"] or {}).get("orders", []),  # type: ignore[index]
            "invalidation_conditions": (
                daily_plan_bundle["plan"] or {}
            ).get("invalidation_conditions", []),  # type: ignore[index]
        }

    recent = await session.execute(
        select(InvestmentDecision)
        .where(InvestmentDecision.stream_id == stream_id)
        .order_by(InvestmentDecision.created_at.desc())
        .limit(3)
    )
    recent_decisions = [
        {
            "decision": decision.decision,
            "summary": decision.summary,
            "priority": decision.priority,
            "alignment": (decision.thesis_alignment or {}).get("status"),
            "created_at": decision.created_at.isoformat(),
        }
        for decision in recent.scalars().all()
    ]

    spot_event_rows = await session.execute(
        select(PositionEvent)
        .where(PositionEvent.stream_id == stream_id)
        .order_by(PositionEvent.occurred_at.desc(), PositionEvent.created_at.desc())
        .limit(20)
    )
    derivative_event_rows = await session.execute(
        select(DerivativePositionEvent)
        .where(DerivativePositionEvent.stream_id == stream_id)
        .order_by(
            DerivativePositionEvent.occurred_at.desc(),
            DerivativePositionEvent.created_at.desc(),
        )
        .limit(20)
    )
    spot_history = [
        {
            "kind": event.kind,
            "quantity": str(event.quantity) if event.quantity is not None else None,
            "price": str(event.price) if event.price is not None else None,
            "fee": str(event.fee),
            "occurred_at": event.occurred_at.isoformat(),
            "note": event.note,
            "after": event.after_state,
        }
        for event in spot_event_rows.scalars().all()
    ]
    derivative_history = [
        {
            "kind": event.kind,
            "side": event.side,
            "quantity_base": str(event.quantity_base)
            if event.quantity_base is not None
            else None,
            "price": str(event.price) if event.price is not None else None,
            "fee": str(event.fee),
            "margin_delta": str(event.margin_delta)
            if event.margin_delta is not None
            else None,
            "funding_amount": str(event.funding_amount)
            if event.funding_amount is not None
            else None,
            "occurred_at": event.occurred_at.isoformat(),
            "note": event.note,
            "after": event.after_state,
        }
        for event in derivative_event_rows.scalars().all()
    ]
    position_history = {
        "note": (
            "recent fill/adjustment events, newest first; "
            "use this to avoid repeating already-filled prices"
        ),
        "spot_events": spot_history,
        "derivative_events": derivative_history,
        "current_spot_quantity": str(
            ((spot_position or {}).get("state") or {}).get("quantity", "0")
        ),
        "current_spot_avg_cost": str(
            ((spot_position or {}).get("state") or {}).get("avg_cost", "0")
        ),
        "current_derivative_quantity_base": str(
            ((derivative_position or {}).get("state") or {}).get("quantity_base", "0")
        ),
        "current_derivative_entry_price": str(
            ((derivative_position or {}).get("state") or {}).get("entry_price", "0")
        ),
    }

    context = {
        "stream": {
            "id": str(stream.id),
            "name": stream.name,
            "timezone": stream.timezone,
            "monitor_interval_minutes": stream.monitor_interval_minutes,
        },
        "asset": {"symbol": asset.symbol, "name": asset.name, "kind": asset.kind},
        "market": {
            "quote": quote_dict(quote),
            "indicators": indicators,
            "recent_bars": recent_bars,
            "movement": movement,
            "technical": technical_summary(recent_bars),
            "instrument_specs": instrument_specs,
            "derivatives": derivatives_dict(derivatives) if derivatives else None,
        },
        "thesis": thesis_dict(thesis) if thesis is not None else None,
        "has_thesis": thesis is not None,
        "spot": spot_position,
        "derivative": derivative_position,
        "risk_plan": plan,
        "allocation": allocation,
        "daily_plan": daily_plan,
        "thesis_progress": progress,
        "position_history": position_history,
        "recent_decisions": recent_decisions,
        "data_quality": {
            "quote_staleness": quote.staleness,
            "derivatives_staleness": derivatives.staleness if derivatives else None,
        },
    }
    digest = hashlib.sha256(
        json.dumps(context, sort_keys=True, default=str, ensure_ascii=False).encode()
    ).hexdigest()

    instrument = await session.get(Instrument, stream.primary_instrument_id)
    market_snapshot = (
        await session.scalar(
            select(MarketSnapshot)
            .where(MarketSnapshot.instrument_id == instrument.id)
            .order_by(MarketSnapshot.created_at.desc())
            .limit(1)
        )
        if instrument is not None
        else None
    )
    position_snapshot = await session.scalar(
        select(PositionSnapshot)
        .where(PositionSnapshot.stream_id == stream_id)
        .order_by(PositionSnapshot.created_at.desc())
        .limit(1)
    )
    derivative_snapshot = await session.scalar(
        select(DerivativePositionSnapshot)
        .where(DerivativePositionSnapshot.stream_id == stream_id)
        .order_by(DerivativePositionSnapshot.created_at.desc())
        .limit(1)
    )
    return MonitorContext(
        stream=stream,
        asset=asset,
        thesis=thesis,
        quote=quote,
        indicators=indicators,
        recent_bars=recent_bars,
        instrument_specs=instrument_specs,
        derivatives=derivatives,
        spot_position=spot_position,
        derivative_position=derivative_position,
        risk_plan=plan,
        allocation=allocation,
        daily_plan=daily_plan,
        position_history=position_history,
        recent_decisions=recent_decisions,
        context=context,
        digest=digest,
        instrument=instrument,
        market_snapshot=market_snapshot,
        position_snapshot=position_snapshot,
        derivative_snapshot=derivative_snapshot,
    )


def source_list(ctx: MonitorContext) -> list[dict[str, object]]:
    """Read-only tools/sources that actually contributed to a chat context."""

    sources: list[dict[str, object]] = [
        {
            "tool": "get_asset_overview",
            "label": "OKX 现货行情",
            "as_of": ctx.quote.market_time.isoformat(),
            "staleness": ctx.quote.staleness,
        },
        {
            "tool": "get_technical_indicators",
            "label": "1h/4h/1d 指标",
            "as_of": ctx.indicators.get("1h", {}).get("as_of"),
        },
        {
            "tool": "get_recent_bars",
            "label": "最近 1h/4h/1d K线+指标",
            "as_of": ctx.recent_bars.get("1h", [{}])[-1].get("open_time")
            if ctx.recent_bars.get("1h")
            else None,
        },
        {
            "tool": "get_portfolio",
            "label": "现货/永续持仓",
            "as_of": datetime.now(UTC).isoformat(),
        },
        {
            "tool": "get_allocation",
            "label": "目标仓位与可用资金",
            "as_of": datetime.now(UTC).isoformat(),
        },
        {
            "tool": "get_position_history",
            "label": "最近成交/加仓/减仓记录",
            "as_of": ctx.position_history.get("derivative_events", [{}])[0].get("occurred_at")
            if ctx.position_history.get("derivative_events")
            else ctx.position_history.get("spot_events", [{}])[0].get("occurred_at")
            if ctx.position_history.get("spot_events")
            else None,
        },
    ]
    if ctx.derivatives is not None:
        sources.append(
            {
                "tool": "get_derivatives_observation",
                "label": "OKX 合约观察",
                "as_of": ctx.derivatives.market_time.isoformat(),
                "staleness": ctx.derivatives.staleness,
            }
        )
    if ctx.thesis is not None:
        sources.append(
            {
                "tool": "get_active_thesis",
                "label": f"ACTIVE Thesis v{ctx.thesis.version}",
                "as_of": ctx.thesis.effective_from.isoformat(),
            }
        )
    if ctx.recent_decisions:
        sources.append(
            {
                "tool": "get_recent_decisions",
                "label": "最近 Decision",
                "as_of": ctx.recent_decisions[0]["created_at"],
            }
        )
    return sources
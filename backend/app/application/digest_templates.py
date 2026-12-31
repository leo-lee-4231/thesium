from __future__ import annotations

import html
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import get_settings
from app.db.models import Asset, InvestmentStream

DECISION_LABELS = {
    "BUY": "建议买入 / 建仓",
    "SELL": "建议卖出 / 退出",
    "REDUCE": "建议降低仓位",
    "HOLD": "维持当前仓位",
    "WAIT": "暂不行动",
    "REVIEW": "需要重新审视计划",
}


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value))


def _local(value: datetime | None, timezone: str) -> str:
    if value is None:
        return "—"
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("Asia/Shanghai")
    return value.astimezone(zone).strftime("%m-%d %H:%M")


def _fmt(value: object, digits: int = 2) -> str:
    if value is None or value == "":
        return "—"
    try:
        return f"{float(str(value)):,.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _funding(value: object) -> str:
    if value is None or value == "":
        return "—"
    try:
        return f"{float(str(value)) * 100:+.4f}%"
    except (TypeError, ValueError):
        return str(value)


def _pct(value: object) -> str:
    if value is None or value == "":
        return "—"
    try:
        number = float(str(value))
        return f"{number:+.2f}%"
    except (TypeError, ValueError):
        return str(value)


def _market_lines(context: dict[str, Any] | None, ops: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    market = (context or {}).get("market") or {}
    quote = market.get("quote") or {}
    if quote:
        lines.append(
            f"- 现货 {quote.get('instrument', '—')}：{_fmt(quote.get('price'))} USDT，"
            f"24h {_pct(quote.get('change_24h_pct'))} · {quote.get('staleness', 'UNKNOWN')}"
        )
        indicators = market.get("indicators") or {}
        for timeframe in ("1h", "4h", "1d"):
            snapshot = indicators.get(timeframe) or {}
            if not snapshot:
                continue
            lines.append(
                f"- {timeframe.upper()}：趋势 {snapshot.get('trend', '—')}，"
                f"RSI14 {_fmt(snapshot.get('rsi14'), 2)}，EMA20 {_fmt(snapshot.get('ema20'))}，"
                f"MACD hist {_fmt(snapshot.get('macd_hist'), 2)}"
                f"（as_of {snapshot.get('as_of') or '—'}）"
            )
        derivatives = market.get("derivatives") or {}
        if derivatives:
            lines.append(
                f"- 永续观察：标记价 {_fmt(derivatives.get('mark_price'))}，"
                f"资金费率 {_funding(derivatives.get('funding_rate'))}，"
                f"{derivatives.get('staleness', 'UNKNOWN')}"
            )
    else:
        market_ops = ops.get("market") or {}
        lines.append(
            f"- 最近行情快照：{_fmt(market_ops.get('price'))} USDT，"
            f"{market_ops.get('staleness', 'UNKNOWN')}，"
            f"时间 {market_ops.get('last_snapshot_at') or '—'}"
        )
    return lines


def _position_lines(context: dict[str, Any] | None) -> list[str]:
    context = context or {}
    spot = context.get("spot") or {}
    spot_state = spot.get("state") or {}
    spot_metrics = spot.get("metrics") or {}
    derivative = context.get("derivative") or None
    lines = [
        f"- 现货：数量 {_fmt(spot_state.get('quantity'), 6)}，"
        f"均价 {_fmt(spot_state.get('avg_cost'))}，"
        f"市值 {_fmt(spot_metrics.get('market_value'))}，"
        f"浮盈亏 {_fmt(spot_metrics.get('unrealized_pnl'))}"
    ]
    if derivative:
        state = derivative.get("state") or {}
        metrics = derivative.get("metrics") or {}
        lines.append(
            f"- 永续：{state.get('side', '—')} {_fmt(state.get('quantity_base'), 6)}，"
            f"入场 {_fmt(state.get('entry_price'))}，"
            f"uPnL {_fmt(metrics.get('unrealized_pnl'))}，"
            f"ROE {_pct(metrics.get('roe'))}，"
            f"距清算价 {_pct(metrics.get('liq_distance_pct'))}"
        )
    else:
        lines.append("- 永续：无持仓")
    plan = context.get("risk_plan")
    if isinstance(plan, dict):
        if plan.get("error"):
            lines.append(f"- 风险计划：{plan['error']}")
        else:
            stop_price = (
                plan.get("effective_stop") or plan.get("derived_stop") or "—"
            )
            lines.append(
                f"- 风险计划：止损 {stop_price}，"
                f"单笔风险 {_pct(plan.get('risk_pct_equity'))}，"
                f"预算内 {plan.get('within_budget')}"
            )
    return lines


def _health_lines(ops: dict[str, Any]) -> list[str]:
    runs = ops.get("runs") or {}
    jobs = ops.get("jobs") or {}
    decisions = ops.get("decisions") or {}
    notifications = ops.get("notifications") or {}
    stream = ops.get("stream") or {}
    lines = [
        f"- 调度器：{'开启' if ops.get('scheduler_enabled') else '关闭'}；"
        f"上次分析 {_local_text(stream.get('last_monitored_at'))}；"
        f"下次计划 {_local_text(stream.get('next_monitor_at'))}"
    ]
    lines.append(
        f"- 过去 24h Run：{_status_text(runs.get('last_24h'))}；"
        f"Decision {decisions.get('last_24h', 0)} 条"
    )
    last_failed = runs.get("last_failed") or {}
    if last_failed:
        lines.append(
            f"- 最近失败：{last_failed.get('started_at')} · "
            f"{last_failed.get('error_code') or last_failed.get('status')} · "
            f"{last_failed.get('error_message') or '—'}"
        )
    lines.append(
        f"- 任务队列：待处理/运行中 {jobs.get('pending_or_running', 0)}；"
        f"24h 失败 {jobs.get('failed_24h', 0)}"
    )
    lines.append(
        f"- 通知（7 天）：{_status_text(notifications.get('last_7d'))}"
    )
    return lines


def _local_text(value: object) -> str:
    if not value:
        return "—"
    return str(value).replace("T", " ")[:16]


def _status_text(counts: dict[str, int] | None) -> str:
    if not counts:
        return "无记录"
    return " / ".join(f"{key} {value}" for key, value in sorted(counts.items()))


ORDER_ACTION_LABELS = {
    "BUY": "买入",
    "SELL": "卖出",
    "REDUCE": "减仓",
    "OPEN_LONG": "开多",
    "INCREASE_LONG": "加多",
    "REDUCE_LONG": "减多",
    "CLOSE_LONG": "平多",
    "OPEN_SHORT": "开空",
    "INCREASE_SHORT": "加空",
    "REDUCE_SHORT": "减空",
    "CLOSE_SHORT": "平空",
    "ADJUST_MARGIN": "调整保证金",
    "HOLD": "持有观察",
    "NONE": "不操作",
}


def _order_action_label(action: object) -> str:
    return ORDER_ACTION_LABELS.get(str(action or ""), str(action or "操作"))


def _plain_action_lines(plan: dict[str, Any] | None) -> list[str]:
    orders = (plan or {}).get("orders") or []
    if not orders:
        return ["- 今天没有建议挂单，继续观察。"]
    lines: list[str] = []
    for index, order in enumerate(orders, start=1):
        market = "现货" if order.get("market_type") == "SPOT" else "永续"
        action = _order_action_label(order.get("action"))
        price = _fmt(order.get("price"))
        quantity = _fmt(order.get("quantity_base"), 8)
        order_type = str(order.get("order_type") or "LIMIT").upper()
        if order_type == "MARKET":
            execution = f"按市价在现价附近{action}"
        elif order_type in {"STOP", "STOP_LIMIT"}:
            execution = f"设置止损触发单，触发价 {price}"
        else:
            execution = f"在 {price} 挂限价单"
        line = f"- {index}. {market}{action}：{execution}，数量 {quantity} BTC"
        if order.get("notional_usd") is not None:
            line += f"（约 {_fmt(order.get('notional_usd'))} USDT）"
        if order.get("margin_usd") is not None:
            line += f"，保证金约 {_fmt(order.get('margin_usd'))} USDT"
        if order.get("leverage") is not None:
            line += f"，{_fmt(order.get('leverage'), 2)}x 杠杆"
        stop = order.get("stop_loss") or {}
        if stop.get("price") is not None:
            line += f"；成交后止损 {_fmt(stop.get('price'))}"
            if stop.get("risk_amount_usd") is not None:
                line += f"，按止损价亏损约 {_fmt(stop.get('risk_amount_usd'))} USDT"
        if order.get("take_profit_price") is not None:
            line += f"；目标 {_fmt(order.get('take_profit_price'))}"
        lines.append(line)
    lines.append("- 价格没有到就不成交；若计划失效，取消未成交挂单，下个日报重新评估。")
    return lines


def _allocation_lines(context: dict[str, Any] | None) -> list[str]:
    allocation = (context or {}).get("allocation") or {}
    if not allocation:
        return ["- 当前没有可用的资金分配信息"]
    lines = [
        f"- 总资金（账户权益）：{_fmt(allocation.get('account_equity_usd'))} USDT",
        f"- 目标仓位：{_fmt(allocation.get('target_position_pct'), 0)}% · "
        f"{_fmt(allocation.get('target_capital_usd'))} USDT",
        f"- 当前占用：{_fmt(allocation.get('current_allocation_pct'))}% · "
        f"{_fmt(allocation.get('allocated_capital_usd'))} USDT"
        f"（现货市值 {_fmt(allocation.get('spot_value_usd'))} + "
        f"永续保证金 {_fmt(allocation.get('perp_margin_usd'))}；"
        f"永续名义 {_fmt(allocation.get('perp_notional_usd'))}）",
        f"- 剩余可用：{_fmt(allocation.get('remaining_allocation_pct'))}% · "
        f"{_fmt(allocation.get('remaining_capital_usd'))} USDT",
        f"- 可建议市场：{', '.join(allocation.get('allowed_market_types') or [])}",
    ]
    if allocation.get("spot_target_pct") is not None:
        lines.append(
            f"- 现货目标：{_fmt(allocation.get('spot_target_pct'))}% · "
            f"{_fmt(allocation.get('spot_target_capital_usd'))} USDT；"
            f"剩余 {_fmt(allocation.get('spot_remaining_capital_usd'))} USDT"
        )
    if allocation.get("perp_target_margin_pct") is not None:
        lines.append(
            f"- 永续保证金目标：{_fmt(allocation.get('perp_target_margin_pct'))}% · "
            f"{_fmt(allocation.get('perp_target_capital_usd'))} USDT；"
            f"剩余 {_fmt(allocation.get('perp_remaining_capital_usd'))} USDT"
        )
    for warning in allocation.get("warnings") or []:
        lines.append(f"- 注意：{warning}")
    return lines


def _order_lines(plan: dict[str, Any] | None) -> list[str]:
    orders = (plan or {}).get("orders") or []
    if not orders:
        return ["- 今日没有建议挂单"]
    lines: list[str] = []
    for index, order in enumerate(orders, start=1):
        market = "现货" if order.get("market_type") == "SPOT" else "永续"
        parts = [
            f"{index}. [{market}] {order.get('action')} {order.get('order_type', 'LIMIT')}",
            f"价格 {_fmt(order.get('price'))}",
            f"数量 {_fmt(order.get('quantity_base'), 8)} BTC",
        ]
        if order.get("notional_usd") is not None:
            parts.append(f"名义 {_fmt(order.get('notional_usd'))} USDT")
        if order.get("margin_usd") is not None:
            parts.append(f"保证金 {_fmt(order.get('margin_usd'))} USDT")
        if order.get("leverage") is not None:
            parts.append(f"杠杆 {_fmt(order.get('leverage'), 2)}x")
        if order.get("estimated_liquidation_price") is not None:
            parts.append(
                f"估算强平价 {_fmt(order.get('estimated_liquidation_price'))}"
            )
        stop = order.get("stop_loss") or {}
        if stop.get("price") is not None:
            parts.append(
                f"止损 {_fmt(stop.get('price'))}"
                f"（{stop.get('source', '—')}，"
                f"风险 {_fmt(stop.get('risk_amount_usd'))} USDT / "
                f"{_fmt(stop.get('risk_pct_equity'))}% 权益）"
            )
        if order.get("take_profit_price") is not None:
            parts.append(f"目标 {_fmt(order.get('take_profit_price'))}")
        if order.get("instrument"):
            parts.append(f"合约/标的 {order.get('instrument')}")
        if order.get("quantity_contracts") is not None:
            parts.append(f"张数 {order.get('quantity_contracts')}")
        if order.get("time_in_force"):
            parts.append(f"TIF {order.get('time_in_force')}")
        if order.get("reduce_only"):
            parts.append("reduce-only")
        if order.get("margin_mode"):
            parts.append(str(order.get("margin_mode")))
        if order.get("valid_until"):
            parts.append(f"有效至 {order.get('valid_until')}")
        line = "- " + " · ".join(parts)
        if order.get("rationale"):
            line += f" — {order['rationale']}"
        lines.append(line)
        for warning in stop.get("warnings") or []:
            lines.append(f"  - 提示：{warning}")
    return lines


def _plan_invalidation_lines(plan: dict[str, Any] | None) -> list[str]:
    lines: list[str] = []
    for item in (plan or {}).get("invalidation_conditions") or []:
        if isinstance(item, dict):
            condition = item.get("condition") or item.get("threshold")
        else:
            condition = item
        if condition:
            lines.append(f"- {condition}")
    return lines


def _orders_html(orders: list[dict[str, Any]]) -> str:
    if not orders:
        return "<p>今日没有建议挂单。</p>"
    rows: list[str] = []
    for index, order in enumerate(orders, start=1):
        stop = order.get("stop_loss") or {}
        market = "现货" if order.get("market_type") == "SPOT" else "永续"
        rows.append(
            "<tr>"
            f"<td>{index}</td>"
            f"<td>{_esc(market)}</td>"
            f"<td>{_esc(order.get('action'))}</td>"
            f"<td>{_esc(order.get('order_type', 'LIMIT'))}</td>"
            f"<td>{_esc(_fmt(order.get('price')))}</td>"
            f"<td>{_esc(_fmt(order.get('quantity_base'), 8))}</td>"
            f"<td>{_esc(_fmt(order.get('notional_usd')))}</td>"
            f"<td>{_esc(_fmt(order.get('margin_usd')))}</td>"
            f"<td>{_esc(_fmt(order.get('leverage'), 2))}</td>"
            f"<td>{_esc(_fmt(stop.get('price')))}</td>"
            f"<td>{_esc(_fmt(order.get('take_profit_price')))}</td>"
            f"<td>{_esc(order.get('rationale', ''))}</td>"
            "</tr>"
        )
    return (
        "<table style='border-collapse:collapse;width:100%;font-size:13px' border='1'>"
        "<thead><tr>"
        "<th>#</th><th>市场</th><th>动作</th><th>类型</th><th>价格</th>"
        "<th>数量(BTC)</th><th>名义(USDT)</th><th>保证金(USDT)</th><th>杠杆</th>"
        "<th>止损</th><th>目标</th><th>理由</th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def build_daily_digest(
    *,
    stream: InvestmentStream,
    asset: Asset,
    context: dict[str, Any] | None,
    plan: dict[str, Any] | None,
    analysis_error: str | None,
    ops: dict[str, Any],
    scheduled_for: datetime,
) -> tuple[str, str, str]:
    timezone = stream.timezone
    time_label = _local(scheduled_for, timezone)
    date_label = scheduled_for.astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%d")
    settings = get_settings()
    subject = f"[Thesium] {asset.symbol} 每日挂单计划 · {date_label} {time_label[-5:]}"

    market_lines = _market_lines(context, ops)
    position_lines = _position_lines(context)
    health_lines = _health_lines(ops)
    allocation_lines = _allocation_lines(context)
    plain_action_lines = _plain_action_lines(plan)
    order_lines = _order_lines(plan)
    invalidation_lines = _plan_invalidation_lines(plan)
    summary = (plan or {}).get("summary") or ""
    plan_notes = (plan or {}).get("notes") or ""
    plan_warnings = (plan or {}).get("warnings") or []

    text_lines: list[str] = [
        f"{asset.name}（{asset.symbol}）每日挂单计划 · {date_label} {time_label[-5:]}",
        "",
        "一、今日计划",
    ]
    if analysis_error:
        text_lines.append(f"- 计划生成失败：{analysis_error}")
    elif plan:
        text_lines.append("今天做什么：")
        text_lines.extend(plain_action_lines)
        text_lines.append(f"- 计划说明：{summary}")
        if plan_notes:
            text_lines.append(f"- {plan_notes}")
        for warning in plan_warnings:
            text_lines.append(f"- 提示：{warning}")
    else:
        text_lines.append("- 今日没有生成计划")

    text_lines.extend(["", "二、资金与仓位", *allocation_lines])
    text_lines.extend(["", "三、挂单明细", *order_lines])
    if invalidation_lines:
        text_lines.extend(["", "四、失效/取消条件", *invalidation_lines])
    text_lines.extend(
        [
            "",
            "五、行情与指标",
            *market_lines,
            "",
            "六、持仓与风险",
            *position_lines,
            "",
            "七、系统健康度",
            *health_lines,
            "",
            f"产品页：{settings.web_base_url.rstrip('/')}/products/{asset.symbol.lower()}",
            f"系统状态：{settings.web_base_url.rstrip('/')}/system",
            "",
            "仅供个人参考，不构成投资建议；Thesium 不执行任何交易。",
        ]
    )
    text = "\n".join(text_lines)

    def li(items: list[str]) -> str:
        parts: list[str] = []
        for item in items:
            value = item[2:] if item.startswith("- ") else item
            parts.append(f"<li>{_esc(value)}</li>")
        return "".join(parts)

    product_url = settings.web_base_url.rstrip("/") + "/products/" + asset.symbol.lower()
    system_url = settings.web_base_url.rstrip("/") + "/system"
    if analysis_error:
        plan_html = f"<p style='color:#b91c1c'>计划生成失败：{_esc(analysis_error)}</p>"
    elif plan:
        plan_html = (
            f"<p><strong>{_esc(summary)}</strong></p>"
            + (f"<p>{_esc(plan_notes)}</p>" if plan_notes else "")
            + (
                "<ul>" + "".join(f"<li>{_esc(w)}</li>" for w in plan_warnings) + "</ul>"
                if plan_warnings
                else ""
            )
        )
    else:
        plan_html = "<p>今日没有生成计划。</p>"

    invalidation_html = "".join(f"<li>{_esc(line[2:])}</li>" for line in invalidation_lines)
    plain_html = "".join(f"<li>{_esc(line[2:])}</li>" for line in plain_action_lines)
    plain_section = (
        f"<h3>今天做什么</h3><ul>{plain_html}</ul>"
        if plan and not analysis_error
        else ""
    )
    body_html = f"""<!doctype html>
<html lang="zh-CN"><body style="font-family:system-ui,sans-serif;line-height:1.7;color:#1f2937">
<h2>{_esc(asset.name)}（{_esc(asset.symbol)}）每日挂单计划 · {_esc(date_label)}</h2>
{plain_section}
<h3>一、今日计划</h3>{plan_html}
<h3>二、资金与仓位</h3><ul>{li(allocation_lines)}</ul>
<h3>三、挂单明细</h3>{_orders_html((plan or {}).get("orders") or [])}
{('<h3>四、失效/取消条件</h3><ul>' + invalidation_html + '</ul>') if invalidation_html else ''}
<h3>五、行情与指标</h3><ul>{li(market_lines)}</ul>
<h3>六、持仓与风险</h3><ul>{li(position_lines)}</ul>
<h3>七、系统健康度</h3><ul>{li(health_lines)}</ul>
<p><a href="{_esc(product_url)}">产品页</a> ·
<a href="{_esc(system_url)}">系统状态</a></p>
<p style="color:#9ca3af;font-size:12px">仅供个人参考，不构成投资建议；Thesium 不执行任何交易。</p>
</body></html>"""
    return subject, text, body_html

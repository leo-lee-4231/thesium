from types import SimpleNamespace

from app.agent.context import allocation_summary
from app.domain.daily_plan import DailyPlanOutput, normalize_daily_plan
from app.domain.decision import TradeOrder
from app.domain.trade_plan import apply_order_plan


def thesis(
    *,
    equity: str = "5800",
    drawdown: str = "10",
    target_pct: str | None = "100",
    max_leverage: str = "5",
    max_margin: str = "5800",
) -> SimpleNamespace:
    position_intent = {}
    if target_pct is not None:
        position_intent["preferred_position_pct"] = target_pct
    return SimpleNamespace(
        structured_content={
            "risk": {
                "account_equity_usd": equity,
                "max_drawdown_pct": drawdown,
            },
            "position_intent": position_intent,
            "derivative_intent": {
                "max_leverage": max_leverage,
                "max_margin_usd": max_margin,
            },
        }
    )


def spot(*, quantity: str = "0", market_value: str = "0") -> dict:
    return {
        "state": {"quantity": quantity, "avg_cost": "0"},
        "metrics": {"market_value": market_value, "unrealized_pnl": "0"},
    }


def derivative(*, quantity: str = "0", margin: str = "0", notional: str = "0") -> dict:
    return {
        "state": {"quantity_base": quantity, "margin": margin, "side": "LONG"},
        "metrics": {"notional": notional, "unrealized_pnl": "0"},
    }


def test_allocation_no_position_allows_both_markets() -> None:
    allocation = allocation_summary(thesis(), spot(), None, None)
    assert allocation["current_allocation_pct"] == "0.00"
    assert allocation["remaining_capital_usd"] == "5800"
    assert allocation["allowed_market_types"] == ["SPOT", "PERP"]
    assert "remaining_risk_budget_usd" not in allocation


def test_allocation_with_spot_position_only_allows_spot() -> None:
    allocation = allocation_summary(
        thesis(), spot(quantity="0.01", market_value="1450"), None, None
    )
    assert allocation["current_allocation_pct"] == "25.00"
    assert allocation["remaining_capital_usd"] == "4350"
    assert allocation["allowed_market_types"] == ["SPOT"]


def test_allocation_with_perp_position_only_allows_perp() -> None:
    allocation = allocation_summary(
        thesis(), spot(), derivative(quantity="0.1", margin="1000", notional="3000"), None
    )
    assert allocation["current_allocation_pct"] == "17.24"
    assert allocation["allowed_market_types"] == ["PERP"]
    assert allocation["perp_notional_usd"] == "3000"


def test_normalize_daily_plan_drops_disallowed_market_and_normalizes_limit() -> None:
    plan = DailyPlanOutput.model_validate(
        {
            "summary": "test",
            "orders": [
                {
                    "market_type": "SPOT",
                    "action": "BUY",
                    "order_type": "MARKET",
                    "price": "50000",
                    "quantity_base": "0.01",
                    "stop_loss": {"price": "47000", "source": "DERIVED"},
                },
                {
                    "market_type": "PERP",
                    "action": "OPEN_LONG",
                    "order_type": "MARKET",
                    "price": "50000",
                    "quantity_base": "0.01",
                    "leverage": "3",
                    "stop_loss": {"price": "47000", "source": "DERIVED"},
                },
            ],
        }
    )
    warnings = normalize_daily_plan(
        plan, allowed_market_types=["PERP"], thesis_content=thesis().structured_content
    )
    assert len(plan.orders) == 1
    assert plan.orders[0].order_type == "LIMIT"
    assert any("dropped SPOT" in warning for warning in warnings)


def test_normalize_daily_plan_fills_stop_from_thesis() -> None:
    plan = DailyPlanOutput.model_validate(
        {
            "summary": "test",
            "orders": [
                {
                    "market_type": "PERP",
                    "action": "OPEN_SHORT",
                    "order_type": "LIMIT",
                    "price": "56000",
                    "quantity_base": "0.01",
                    "leverage": "3",
                    "stop_loss": {"price": None, "source": "DERIVED"},
                }
            ],
        }
    )
    content = thesis().structured_content
    content["derivative_intent"]["short_stop_loss_price"] = "58300"
    normalize_daily_plan(plan, allowed_market_types=["PERP"], thesis_content=content)
    assert plan.orders[0].stop_loss is not None
    assert plan.orders[0].stop_loss.price == "58300"
    assert plan.orders[0].stop_loss.source == "USER"


def test_apply_order_plan_scales_spot_buys_to_remaining_capital() -> None:
    orders = [
        TradeOrder(
            market_type="SPOT",
            action="BUY",
            order_type="LIMIT",
            price="50000",
            quantity_base="0.03",
            stop_loss={"price": "47000", "source": "DERIVED"},
        ),
        TradeOrder(
            market_type="SPOT",
            action="BUY",
            order_type="LIMIT",
            price="50000",
            quantity_base="0.10",
            stop_loss={"price": "47000", "source": "DERIVED"},
        ),
    ]
    allocation = {"remaining_capital_usd": "4350", "remaining_risk_budget_usd": "580"}
    warnings = apply_order_plan(orders, thesis().structured_content, allocation=allocation)
    assert orders[0].notional_usd == "1500.00"
    assert orders[1].notional_usd == "2850.00"
    assert any("remaining capital" in warning for warning in warnings)


def test_apply_order_plan_scales_perp_margin_and_caps_leverage() -> None:
    order = TradeOrder(
        market_type="PERP",
        action="OPEN_SHORT",
        order_type="LIMIT",
        price="56000",
        quantity_base="0.5",
        leverage="10",
        stop_loss={"price": "58300", "source": "DERIVED"},
    )
    allocation = {"remaining_capital_usd": "4350", "remaining_risk_budget_usd": "5000"}
    warnings = apply_order_plan([order], thesis().structured_content, allocation=allocation)
    assert order.leverage == "5.00"
    assert order.margin_usd is not None
    assert float(order.margin_usd) <= 4350
    assert any("max_leverage" in warning for warning in warnings)
    assert any("remaining capital" in warning for warning in warnings)


def test_split_targets_report_separate_budgets() -> None:
    content = {
        "risk": {"account_equity_usd": "5800", "max_drawdown_pct": "10"},
        "position_intent": {
            "spot_target_pct": "50",
            "perp_target_margin_pct": "50",
        },
        "derivative_intent": {"max_leverage": "5", "max_margin_usd": "5800"},
    }
    allocation = allocation_summary(SimpleNamespace(structured_content=content), spot(), None, None)
    assert allocation["target_source"] == "spot_perp_split"
    assert allocation["spot_target_capital_usd"] == "2900"
    assert allocation["perp_target_capital_usd"] == "2900"
    assert allocation["spot_remaining_capital_usd"] == "2900"
    assert allocation["perp_remaining_capital_usd"] == "2900"
    assert allocation["remaining_capital_usd"] == "5800"


def test_allocation_ignores_max_drawdown_for_order_gating() -> None:
    content = thesis().structured_content
    content["risk"]["max_risk_per_trade_pct"] = "2"
    allocation = allocation_summary(SimpleNamespace(structured_content=content), spot(), None, None)
    assert "risk_budget_rule" not in allocation
    assert "per_trade_risk_cap_usd" not in allocation


def test_order_plan_respects_capital_but_not_risk_cap() -> None:
    spot_order = TradeOrder(
        market_type="SPOT",
        action="BUY",
        order_type="LIMIT",
        price="50000",
        quantity_base="0.1",
        stop_loss={"price": "47000", "source": "DERIVED"},
    )
    perp_order = TradeOrder(
        market_type="PERP",
        action="OPEN_LONG",
        order_type="LIMIT",
        price="50000",
        quantity_base="0.3",
        leverage="5",
        stop_loss={"price": "47000", "source": "DERIVED"},
    )
    allocation = {
        "remaining_capital_usd": "5800",
        "spot_remaining_capital_usd": "1000",
        "perp_remaining_capital_usd": "1000",
        "remaining_risk_budget_usd": "580",
        "per_trade_risk_cap_usd": "116",
    }
    content = thesis().structured_content
    apply_order_plan(
        [spot_order, perp_order], content, allocation=allocation
    )
    assert spot_order.notional_usd == "1000.00"
    assert float(perp_order.margin_usd or 0) <= 1000
    assert spot_order.stop_loss is not None
    assert perp_order.stop_loss is not None
    assert float(perp_order.stop_loss.risk_amount_usd or 0) > 116


def test_order_plan_computes_contracts_and_cost_breakdown() -> None:
    order = TradeOrder(
        market_type="PERP",
        action="OPEN_SHORT",
        order_type="LIMIT",
        price="56000",
        quantity_base="0.24",
        leverage="3",
        stop_loss={"price": "58300", "source": "DERIVED"},
    )
    specs = {
        "SWAP": {
            "instrument": "BTC-USDT-SWAP",
            "contract_size": "0.01",
            "min_size": "1",
            "size_step": "1",
            "tick_size": "0.1",
        }
    }
    allocation = {
        "remaining_capital_usd": "5800",
        "perp_remaining_capital_usd": "5800",
        "remaining_risk_budget_usd": "580",
        "per_trade_risk_cap_usd": "580",
    }
    content = thesis().structured_content
    apply_order_plan(
        [order],
        content,
        allocation=allocation,
        instrument_specs=specs,
        funding_rate=0.0001,
    )
    assert order.instrument == "BTC-USDT-SWAP"
    assert order.quantity_contracts == "24.00000000"
    assert order.contract_size == "0.01000000"
    assert order.tick_size == "0.10000000"
    assert order.reduce_only is False
    assert order.stop_loss is not None
    assert order.stop_loss.price_risk_usd is not None
    assert order.stop_loss.fees_usd is not None
    assert order.stop_loss.slippage_usd is not None
    assert order.stop_loss.funding_usd is not None
    assert order.stop_loss.risk_amount_usd is not None
    assert float(order.stop_loss.risk_amount_usd) > float(order.stop_loss.price_risk_usd)


def test_max_position_pct_caps_split_targets() -> None:
    content = {
        "risk": {
            "account_equity_usd": "5800",
            "max_drawdown_pct": "10",
            "max_position_pct": "50",
        },
        "position_intent": {
            "spot_target_pct": "50",
            "perp_target_margin_pct": "50",
        },
        "derivative_intent": {"max_leverage": "3"},
    }
    allocation = allocation_summary(SimpleNamespace(structured_content=content), spot(), None, None)
    assert allocation["target_capital_usd"] == "2900"
    assert allocation["spot_target_pct"] == "25.0"
    assert allocation["perp_target_margin_pct"] == "25.0"
    assert any("max_position_pct" in warning for warning in allocation["warnings"])


def test_order_plan_moves_stop_above_estimated_liquidation() -> None:
    order = TradeOrder(
        market_type="PERP",
        action="INCREASE_LONG",
        order_type="LIMIT",
        price="48300",
        quantity_base="0.05",
        leverage="5",
        stop_loss={"price": "30000", "source": "DERIVED"},
    )
    apply_order_plan(
        [order],
        thesis().structured_content,
        allocation={"remaining_capital_usd": "10000", "perp_remaining_capital_usd": "10000"},
    )
    assert order.margin_usd is not None
    assert order.estimated_liquidation_price is not None
    assert order.stop_loss is not None
    assert order.stop_loss.price is not None
    assert float(order.stop_loss.price) > float(order.estimated_liquidation_price)
    assert float(order.stop_loss.price) < 48300
    assert any("估算强平价" in warning for warning in order.stop_loss.warnings)
    assert not any("逐仓保证金" in warning for warning in order.stop_loss.warnings)

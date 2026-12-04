from app.domain.decision import DecisionOutput
from app.domain.trade_plan import apply_trade_plan


def output(*, leverage: str = "5") -> DecisionOutput:
    return DecisionOutput.model_validate(
        {
            "decision": "SELL",
            "confidence": 0.6,
            "priority": "NORMAL",
            "summary": "test",
            "thesis_alignment": {"status": "ALIGNED"},
            "data_quality": {"status": "GOOD", "staleness": "FRESH"},
            "derivative_recommendation": {
                "action": "OPEN_SHORT",
                "entry_price": "56000",
                "leverage": leverage,
                "stop_loss": {"price": "58300", "source": "DERIVED"},
            },
        }
    )


def test_sizes_short_from_risk_budget() -> None:
    decision = output()
    warnings = apply_trade_plan(
        decision,
        {
            "risk": {"account_equity_usd": "5800", "max_drawdown_pct": "10"},
            "derivative_intent": {"max_leverage": "5", "max_margin_usd": "5800"},
        },
    )
    recommendation = decision.derivative_recommendation
    assert recommendation is not None
    assert recommendation.quantity_base == "0.25217391"
    assert recommendation.notional_usd == "14121.73"
    assert recommendation.margin_usd == "2824.34"
    assert recommendation.stop_loss is not None
    assert recommendation.stop_loss.risk_amount_usd == "580.00"
    assert recommendation.stop_loss.risk_pct_equity == "10.00"
    assert recommendation.stop_loss.distance_pct == "4.10"
    assert warnings


def test_caps_quantity_at_max_margin() -> None:
    decision = output()
    apply_trade_plan(
        decision,
        {
            "risk": {"account_equity_usd": "5800", "risk_budget_usd": "580"},
            "derivative_intent": {"max_leverage": "5", "max_margin_usd": "1000"},
        },
    )
    recommendation = decision.derivative_recommendation
    assert recommendation is not None
    assert recommendation.margin_usd == "1000.00"
    assert recommendation.notional_usd == "5000.00"
    assert recommendation.stop_loss is not None
    assert recommendation.stop_loss.risk_amount_usd == "205.35"


def test_missing_risk_budget_does_not_invent_size() -> None:
    decision = output()
    warnings = apply_trade_plan(decision, {})
    recommendation = decision.derivative_recommendation
    assert recommendation is not None
    assert recommendation.quantity_base is None
    assert recommendation.notional_usd is None
    assert recommendation.margin_usd is None
    assert any("cannot size" in warning for warning in warnings)


def test_existing_position_reduces_new_trade_budget() -> None:
    decision = output()
    apply_trade_plan(
        decision,
        {
            "risk": {"account_equity_usd": "5800", "max_drawdown_pct": "10"},
            "derivative_intent": {"max_leverage": "5", "max_margin_usd": "5800"},
        },
        derivative_position={"metrics": {"unrealized_pnl": "0"}},
        risk_plan={"loss_at_stop_usd": "300"},
    )
    recommendation = decision.derivative_recommendation
    assert recommendation is not None
    assert recommendation.stop_loss is not None
    assert recommendation.stop_loss.risk_amount_usd == "280.00"
    assert recommendation.quantity_base == "0.12173913"


def test_existing_position_can_exhaust_budget() -> None:
    decision = output()
    warnings = apply_trade_plan(
        decision,
        {
            "risk": {"account_equity_usd": "5800", "max_drawdown_pct": "10"},
            "derivative_intent": {"max_leverage": "5"},
        },
        derivative_position={"metrics": {"unrealized_pnl": "0"}},
        risk_plan={"loss_at_stop_usd": "600"},
    )
    recommendation = decision.derivative_recommendation
    assert recommendation is not None
    assert recommendation.quantity_base is None
    assert any("consumes the full" in warning for warning in warnings)


def test_falls_back_to_model_risk_amount_when_thesis_budget_missing() -> None:
    decision = output()
    assert decision.derivative_recommendation is not None
    assert decision.derivative_recommendation.stop_loss is not None
    decision.derivative_recommendation.stop_loss.risk_amount_usd = "580"
    warnings = apply_trade_plan(decision, {})
    recommendation = decision.derivative_recommendation
    assert recommendation is not None
    assert recommendation.quantity_base == "0.25217391"
    assert recommendation.stop_loss is not None
    assert recommendation.stop_loss.risk_amount_usd == "580.00"
    assert any("model-provided risk_amount_usd" in warning for warning in warnings)

from app.domain.decision import (
    DecisionOutput,
    Evidence,
    PositionImpact,
    StopLossPlan,
    repair_missing_stop,
    validate_decision,
)


def base_output(**overrides):  # type: ignore[no-untyped-def]
    values = {
        "decision": "WAIT",
        "confidence": 0.6,
        "priority": "NORMAL",
        "summary": "短期动能偏弱，等待确认。",
        "thesis_alignment": {"status": "UNKNOWN", "explanation": "no thesis"},
        "data_quality": {"status": "GOOD", "staleness": "FRESH"},
    }
    values.update(overrides)
    return DecisionOutput.model_validate(values)


def test_no_thesis_requires_wait_or_review() -> None:
    output = base_output(decision="BUY")
    errors = validate_decision(
        output, has_thesis=False, has_derivative=False, derivative_side=None, allow_short=None
    )
    assert any("WAIT" in error for error in errors)


def test_insufficient_data_cannot_notify() -> None:
    output = base_output(
        decision="WAIT",
        confidence=0.8,
        data_quality={"status": "INSUFFICIENT", "staleness": "STALE"},
        notification_recommendation={"notify": True},
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=None
    )
    assert any("confidence" in error for error in errors)
    assert any("notify" in error for error in errors)


def test_derivative_action_must_match_side() -> None:
    output = base_output(
        decision="HOLD",
        thesis_alignment={"status": "ALIGNED"},
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "stop_loss": {"price": "95000", "source": "USER"},
        },
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=True, derivative_side="LONG", allow_short=True
    )
    assert any("match LONG" in error for error in errors)


def test_open_without_stop_is_kept_for_incomplete_plan_review() -> None:
    output = base_output(
        decision="BUY",
        thesis_alignment={"status": "ALIGNED"},
        derivative_recommendation={"action": "OPEN_LONG"},
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=False
    )
    assert errors == []
    repair_missing_stop(output, {})
    assert output.derivative_recommendation is not None
    assert output.data_quality.status == "DEGRADED"


def test_open_short_requires_permission() -> None:
    output = base_output(
        decision="SELL",
        thesis_alignment={"status": "ALIGNED"},
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "stop_loss": {"price": "95000", "source": "USER"},
        },
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=False
    )
    assert any("allow_short" in error for error in errors)


def test_open_short_with_stop_and_permission_is_valid() -> None:
    output = base_output(
        decision="SELL",
        thesis_alignment={"status": "ALIGNED"},
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "stop_loss": {"price": "95000", "source": "USER"},
        },
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=True
    )
    assert errors == []


def test_evidence_strength_accepts_high_as_strong() -> None:
    assert Evidence(claim="x", strength="HIGH").strength == "STRONG"


def test_evidence_strength_accepts_medium_and_low_aliases() -> None:
    assert Evidence(claim="x", strength="medium").strength == "MODERATE"
    assert Evidence(claim="x", strength="LOW").strength == "WEAK"


def test_decision_accepts_high_evidence_strength() -> None:
    output = base_output(evidence_for=[{"claim": "x", "strength": "HIGH"}])
    assert output.evidence_for[0].strength == "STRONG"


def test_position_impact_accepts_no_position_no_exposure_alias() -> None:
    impact = PositionImpact(assessment="NO_POSITION_NO_EXPOSURE")
    assert impact.assessment == "NO_POSITION"


def test_position_impact_normalizes_lowercase_and_spaces() -> None:
    impact = PositionImpact(assessment="existing position aligned")
    assert impact.assessment == "EXISTING_POSITION_ALIGNED"


def test_open_short_accepts_derived_stop_and_entry() -> None:
    output = base_output(
        decision="SELL",
        thesis_alignment={"status": "ALIGNED"},
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "entry_price": "53000",
            "stop_loss": {"price": "56000", "source": "DERIVED"},
        },
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=True
    )
    assert errors == []


def test_open_short_rejects_stop_below_entry() -> None:
    output = base_output(
        decision="SELL",
        thesis_alignment={"status": "ALIGNED"},
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "entry_price": "53000",
            "stop_loss": {"price": "52000", "source": "DERIVED"},
        },
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=True
    )
    assert any("above entry_price" in error for error in errors)


def test_open_long_rejects_stop_above_entry() -> None:
    output = base_output(
        decision="BUY",
        thesis_alignment={"status": "ALIGNED"},
        derivative_recommendation={
            "action": "OPEN_LONG",
            "entry_price": "53000",
            "stop_loss": {"price": "54000", "source": "DERIVED"},
        },
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=True
    )
    assert any("below entry_price" in error for error in errors)


def test_decision_accepts_numeric_trade_plan_values() -> None:
    output = base_output(
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "entry_price": 53600,
            "take_profit_price": 50000,
            "leverage": 5,
            "quantity_base": 0.464,
            "notional_usd": 24870.4,
            "margin_usd": 4974.08,
            "size_change_pct": 100,
            "stop_loss": {
                "price": 54850,
                "source": "DERIVED",
                "risk_amount_usd": 580,
                "risk_pct_equity": 10,
                "distance_pct": 2.33,
            },
        }
    )
    recommendation = output.derivative_recommendation
    assert recommendation is not None
    assert recommendation.entry_price == "53600"
    assert recommendation.leverage == "5"
    assert recommendation.quantity_base == "0.464"
    assert recommendation.stop_loss is not None
    assert recommendation.stop_loss.price == "54850"
    assert recommendation.stop_loss.risk_amount_usd == "580"


def test_stop_loss_warnings_accept_single_string() -> None:
    stop = StopLossPlan(
        price="52000",
        source="DERIVED",
        warnings="该止损基于 4h EMA20，建议连续止损后复盘。",
    )
    assert stop.warnings == ["该止损基于 4h EMA20，建议连续止损后复盘。"]


def test_stop_loss_warnings_accept_none() -> None:
    stop = StopLossPlan(price="52000", source="DERIVED", warnings=None)  # type: ignore[arg-type]
    assert stop.warnings == []


def test_missing_stop_is_filled_from_thesis() -> None:
    output = base_output(
        decision="SELL",
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "entry_price": "54000",
            "stop_loss": {"price": None, "source": "DERIVED"},
        },
    )
    result = repair_missing_stop(
        output, {"derivative_intent": {"short_stop_loss_price": "57000"}}
    )
    assert result == "filled missing stop from Thesis"
    recommendation = output.derivative_recommendation
    assert recommendation is not None
    assert recommendation.stop_loss is not None
    assert recommendation.stop_loss.price == "57000"
    assert recommendation.stop_loss.source == "USER"


def test_missing_stop_without_thesis_fallback_marks_plan_incomplete() -> None:
    output = base_output(
        decision="SELL",
        derivative_recommendation={
            "action": "OPEN_SHORT",
            "entry_price": "54000",
            "stop_loss": {"price": None, "source": "DERIVED"},
        },
    )
    result = repair_missing_stop(output, {})
    assert result == "marked incomplete plan; kept decision for review"
    assert output.decision == "SELL"
    assert output.derivative_recommendation is not None
    assert output.data_quality.status == "DEGRADED"
    stop = output.derivative_recommendation.stop_loss
    assert stop is not None
    assert stop.price is None
    assert any("plan is incomplete" in warning for warning in stop.warnings)


def test_orders_validate_direction_and_stop() -> None:
    output = base_output(
        decision="SELL",
        orders=[
            {
                "market_type": "PERP",
                "action": "OPEN_SHORT",
                "order_type": "LIMIT",
                "price": "56000",
                "quantity_base": "0.01",
                "leverage": "3",
                "stop_loss": {"price": "58300", "source": "DERIVED"},
            }
        ],
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=True
    )
    assert errors == []


def test_orders_reject_invalid_stop_direction() -> None:
    output = base_output(
        decision="SELL",
        orders=[
            {
                "market_type": "PERP",
                "action": "OPEN_SHORT",
                "order_type": "LIMIT",
                "price": "56000",
                "quantity_base": "0.01",
                "leverage": "3",
                "stop_loss": {"price": "55000", "source": "DERIVED"},
            }
        ],
    )
    errors = validate_decision(
        output, has_thesis=True, has_derivative=False, derivative_side=None, allow_short=True
    )
    assert any("stop_loss must be above price" in error for error in errors)


def test_orders_missing_stop_are_marked_incomplete() -> None:
    output = base_output(
        decision="BUY",
        orders=[
            {
                "market_type": "SPOT",
                "action": "BUY",
                "order_type": "LIMIT",
                "price": "50000",
                "quantity_base": "0.01",
            }
        ],
    )
    repair_missing_stop(output, {})
    assert output.orders[0].stop_loss is not None
    assert output.orders[0].stop_loss.price is None
    assert output.data_quality.status == "DEGRADED"

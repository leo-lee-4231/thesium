from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.application.portfolio_service import (
    _apply_derivative_command,
    _apply_spot_event,
    _derivative_command_from_event,
)
from app.domain.portfolio import (
    DerivativeState,
    PortfolioError,
    SpotState,
)


def spot_event(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "kind": "BUY",
        "quantity": Decimal("0.01"),
        "price": Decimal("100"),
        "fee": Decimal("0"),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def derivative_event(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "kind": "OPEN",
        "side": "LONG",
        "quantity_base": Decimal("0.1"),
        "price": Decimal("100"),
        "fee": Decimal("0"),
        "margin_delta": None,
        "funding_amount": None,
        "occurred_at": datetime(2026, 12, 24, tzinfo=UTC),
        "note": None,
        "before_state": {},
        "after_state": {
            "leverage": "2",
            "margin": "5",
            "liquidation_price": None,
        },
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_spot_replay_buy_then_sell() -> None:
    state = _apply_spot_event(SpotState(), spot_event())
    assert state.quantity == Decimal("0.01")
    assert state.avg_cost == Decimal("100")

    state = _apply_spot_event(
        state,
        spot_event(kind="SELL", quantity=Decimal("0.005"), price=Decimal("120")),
    )
    assert state.quantity == Decimal("0.005")
    assert state.realized_pnl == Decimal("0.10")


def test_spot_replay_rejects_invalid_sequence() -> None:
    with pytest.raises(PortfolioError):
        _apply_spot_event(SpotState(), spot_event(kind="SELL"))


def test_derivative_event_reconstructs_and_replays_open_increase_reduce() -> None:
    open_event = derivative_event()
    command = _derivative_command_from_event(open_event)  # type: ignore[arg-type]
    state = _apply_derivative_command(
        DerivativeState(), command, has_position=False
    )
    assert state.quantity_base == Decimal("0.1")
    assert state.entry_price == Decimal("100")
    assert state.leverage == Decimal("2")
    assert state.margin == Decimal("5")

    increase_event = derivative_event(
        kind="INCREASE",
        quantity_base=Decimal("0.1"),
        price=Decimal("120"),
        margin_delta=Decimal("2"),
        before_state={"margin": "5"},
        after_state={"margin": "7", "leverage": "2"},
    )
    state = _apply_derivative_command(
        state,
        _derivative_command_from_event(increase_event),  # type: ignore[arg-type]
        has_position=True,
    )
    assert state.quantity_base == Decimal("0.2")
    assert state.entry_price == Decimal("110")
    assert state.margin == Decimal("7")

    reduce_event = derivative_event(
        kind="REDUCE",
        quantity_base=Decimal("0.05"),
        price=Decimal("130"),
        before_state={"margin": "7"},
        after_state={"margin": "7", "leverage": "2"},
    )
    state = _apply_derivative_command(
        state,
        _derivative_command_from_event(reduce_event),  # type: ignore[arg-type]
        has_position=True,
    )
    assert state.quantity_base == Decimal("0.15")
    assert state.realized_pnl > 0


def test_derivative_replay_rejects_side_conflict() -> None:
    state = DerivativeState(side="LONG", quantity_base=Decimal("0.1"), entry_price=Decimal("100"))
    event = derivative_event(
        kind="INCREASE",
        side="SHORT",
        quantity_base=Decimal("0.1"),
        price=Decimal("120"),
    )
    with pytest.raises(PortfolioError) as exc:
        _apply_derivative_command(
            state,
            _derivative_command_from_event(event),  # type: ignore[arg-type]
            has_position=True,
        )
    assert exc.value.code == "POSITION_SIDE_CONFLICT"

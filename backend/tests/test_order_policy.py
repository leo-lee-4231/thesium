from decimal import Decimal

from app.domain.decision import TradeOrder
from app.domain.order_policy import filter_orders_by_thesis


def order(**overrides: object) -> TradeOrder:
    values: dict[str, object] = {
        "market_type": "PERP",
        "action": "OPEN_SHORT",
        "order_type": "LIMIT",
        "price": "56000",
        "quantity_base": "0.01",
        "leverage": "3",
        "stop_loss": {"price": "58300", "source": "DERIVED"},
    }
    values.update(overrides)
    return TradeOrder(**values)  # type: ignore[arg-type]


def test_allow_perpetual_false_drops_open_but_keeps_close() -> None:
    orders = [
        order(action="OPEN_SHORT"),
        order(action="CLOSE_LONG"),
    ]
    warnings = filter_orders_by_thesis(
        orders,
        {"derivative_intent": {"allow_perpetual": False}},
        spot_quantity=Decimal("0"),
        derivative_side="LONG",
        derivative_quantity=Decimal("0.1"),
    )
    assert [item.action for item in orders] == ["CLOSE_LONG"]
    assert any("allow_perpetual" in warning for warning in warnings)


def test_allow_short_false_drops_short_actions() -> None:
    orders = [order(action="OPEN_SHORT"), order(action="REDUCE_SHORT")]
    warnings = filter_orders_by_thesis(
        orders,
        {"derivative_intent": {"allow_short": False}},
        spot_quantity=Decimal("0"),
        derivative_side="SHORT",
        derivative_quantity=Decimal("0.1"),
    )
    assert [item.action for item in orders] == ["REDUCE_SHORT"]
    assert any("allow_short" in warning for warning in warnings)


def test_avoid_full_exit_blocks_close_and_full_spot_sell() -> None:
    orders = [
        order(action="CLOSE_LONG"),
        TradeOrder(
            market_type="SPOT",
            action="SELL",
            order_type="LIMIT",
            price="56000",
            quantity_base="0.01",
            stop_loss={"price": "50000", "source": "DERIVED"},
        ),
    ]
    warnings = filter_orders_by_thesis(
        orders,
        {"position_intent": {"avoid_full_exit": True}},
        spot_quantity=Decimal("0.01"),
        derivative_side="LONG",
        derivative_quantity=Decimal("0.1"),
    )
    assert orders == []
    assert sum("avoid_full_exit" in warning for warning in warnings) == 2


def test_sell_quantity_cannot_exceed_position() -> None:
    orders = [
        TradeOrder(
            market_type="SPOT",
            action="SELL",
            order_type="LIMIT",
            price="56000",
            quantity_base="0.02",
            stop_loss={"price": "50000", "source": "DERIVED"},
        )
    ]
    warnings = filter_orders_by_thesis(
        orders,
        {},
        spot_quantity=Decimal("0.01"),
    )
    assert orders == []
    assert any("exceeds position" in warning for warning in warnings)

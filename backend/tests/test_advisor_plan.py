from decimal import Decimal

from app.domain.advisor_plan import build_orders_from_intents
from app.domain.decision import TradeOrder


def context() -> dict:
    return {
        "market": {
            "quote": {"price": "50000"},
            "technical": {
                "timeframes": {
                    "4h": {
                        "atr14": "1000",
                        "swing_lows": [{"price": "48000"}],
                        "swing_highs": [{"price": "52000"}],
                    },
                    "1h": {"atr14": "800"},
                    "1d": {"atr14": "1500"},
                }
            },
            "recent_bars": {
                "1h": [{"ema20": "49500", "ema50": "49000"}],
                "4h": [{"ema20": "49500", "ema50": "49000"}],
                "1d": [{"ema20": "49000", "ema50": "48000"}],
            },
            "instrument_specs": {
                "SPOT": {"tick_size": "0.1"},
                "SWAP": {"tick_size": "0.1"},
            },
        },
        "thesis_progress": {
            "targets": [
                {"direction": "UP", "target_price": "55000", "reached": False},
                {"direction": "DOWN", "target_price": "42000", "reached": False},
            ]
        },
        "allocation": {
            "spot_remaining_capital_usd": "4000",
            "perp_remaining_capital_usd": "5000",
            "remaining_capital_usd": "9000",
        },
        "spot_position": {"state": {"quantity": "0"}},
        "derivative_position": {
            "state": {
                "side": "LONG",
                "quantity_base": "0.1",
                "entry_price": "48000",
                "leverage": "3",
            }
        },
    }


def test_pullback_entry_derives_price_stop_target_and_quantity() -> None:
    order = TradeOrder(
        market_type="SPOT",
        action="BUY",
        strategy="PULLBACK_ENTRY",
        trigger="PRICE_ZONE",
        reference="SUPPORT",
        size_fraction_pct="25",
        rationale="回踩支撑分批买入",
    )
    themes = {"derivative_intent": {"long_stop_loss_price": "47000"}}
    warnings = build_orders_from_intents([order], context=context(), thesis_content=themes)
    assert warnings == []
    assert order.price is not None
    assert order.quantity_base is not None
    assert order.stop_loss is not None
    assert order.stop_loss.price is not None
    assert order.stop_loss.price == "47000.00000000"
    assert order.stop_loss.source == "USER"
    assert order.take_profit_price is not None
    assert abs(
        Decimal(order.quantity_base)
        - Decimal("4000") * Decimal("0.25") / Decimal(order.price)
    ) < Decimal("0.00000001")
    assert order.order_type == "LIMIT"


def test_reduce_uses_fraction_of_current_position() -> None:
    order = TradeOrder(
        market_type="PERP",
        action="REDUCE_LONG",
        strategy="TAKE_PROFIT",
        trigger="PRICE_ZONE",
        reference="RESISTANCE",
        size_fraction_pct="50",
        rationale="反弹到阻力位先减半",
    )
    warnings = build_orders_from_intents([order], context=context(), thesis_content={})
    assert warnings == []
    assert order.quantity_base == "0.05000000"
    assert order.order_type == "LIMIT"
    assert order.take_profit_price is None


def test_entry_skips_when_remaining_budget_is_zero() -> None:
    ctx = context()
    ctx["allocation"]["spot_remaining_capital_usd"] = "0"
    order = TradeOrder(
        market_type="SPOT",
        action="BUY",
        strategy="PULLBACK_ENTRY",
        size_fraction_pct="25",
    )
    warnings = build_orders_from_intents([order], context=ctx, thesis_content={})
    assert warnings
    assert order.price is None

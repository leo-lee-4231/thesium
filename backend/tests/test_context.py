from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.agent.context import (
    candle_dict,
    market_movement,
    recent_bar_payload,
    technical_summary,
    thesis_dict,
    thesis_progress,
)
from app.infrastructure.market.base import Candle


def make_candle(index: int, close: str = "58000") -> Candle:
    return Candle(
        open_time=datetime(2026, 11, 1, tzinfo=UTC) + timedelta(days=index),
        open=Decimal(close),
        high=Decimal("59000"),
        low=Decimal("57000"),
        close=Decimal(close),
        volume=Decimal("12.5"),
        confirmed=index % 2 == 0,
    )


def make_indicator(candle: Candle, rsi: float) -> dict[str, object]:
    return {
        "open_time": candle.open_time.isoformat(),
        "close": str(candle.close),
        "ema20": "58100",
        "ema50": "57900",
        "rsi14": rsi,
        "macd": "12.5",
        "macd_signal": "10.0",
        "macd_hist": "2.5",
        "volatility_pct": "0.02",
        "trend": "UP",
    }


def test_candle_dict_serializes_ohlc() -> None:
    payload = candle_dict(make_candle(0))
    assert payload["open_time"] == "2026-11-01T00:00:00+00:00"
    assert payload["open"] == "58000"
    assert payload["high"] == "59000"
    assert payload["low"] == "57000"
    assert payload["close"] == "58000"
    assert payload["volume"] == "12.5"
    assert payload["confirmed"] is True


def test_recent_bar_payload_merges_ohlc_and_indicators() -> None:
    candles = [make_candle(index, str(57000 + index)) for index in range(20)]
    indicators = [make_indicator(candle, float(index)) for index, candle in enumerate(candles)]
    payload = recent_bar_payload(candles, indicators, 3)
    assert len(payload) == 3
    assert [item["close"] for item in payload] == ["57017", "57018", "57019"]
    assert [item["rsi14"] for item in payload] == [17.0, 18.0, 19.0]
    assert payload[-1]["trend"] == "UP"
    assert payload[-1]["ema20"] == "58100"


def test_recent_bar_payload_zero_limit() -> None:
    assert recent_bar_payload([make_candle(0)], [], 0) == []


def test_thesis_dict_strips_risk_budget_fields() -> None:
    thesis = SimpleNamespace(
        id=uuid4(),
        version=1,
        original_text="x",
        final_text="x",
        structured_content={
            "risk": {
                "account_equity_usd": "1000",
                "max_drawdown_pct": "100",
                "max_risk_per_trade_pct": "2",
                "risk_budget_usd": "50",
            },
            "position_intent": {"spot_target_pct": "50"},
        },
        effective_from=datetime(2026, 11, 1, tzinfo=UTC),
    )
    result = thesis_dict(thesis)  # type: ignore[arg-type]
    content = result["structured_content"]
    assert isinstance(content, dict)
    risk = content["risk"]
    assert "max_drawdown_pct" not in risk
    assert "max_risk_per_trade_pct" not in risk
    assert "risk_budget_usd" not in risk
    assert risk["account_equity_usd"] == "1000"


def test_market_movement_reports_recent_changes_without_forced_alert() -> None:
    quote = SimpleNamespace(
        price=Decimal("52000"),
        change_24h_pct=Decimal("1"),
        high_24h=Decimal("53000"),
        low_24h=Decimal("50000"),
    )
    bars = {
        "1h": [{"close": "50000"}, {"close": "52000"}],
        "4h": [{"close": "51000"}, {"close": "52000"}],
        "1d": [{"close": "51500"}, {"close": "52000"}],
    }
    movement = market_movement(quote, bars)
    assert movement["changes"]["1h"] == "4.00"
    assert movement["changes"]["4h"] == "1.96"
    assert movement["changes"]["24h"] == "1.00"
    assert "alert" not in movement
    assert "severity" not in movement


def test_market_movement_handles_down_move() -> None:
    quote = SimpleNamespace(
        price=Decimal("47000"),
        change_24h_pct=None,
        high_24h=Decimal("50000"),
        low_24h=Decimal("46000"),
    )
    bars = {
        "1h": [{"close": "50000"}, {"close": "47000"}],
        "4h": [{"close": "52000"}, {"close": "47000"}],
        "1d": [{"close": "48000"}, {"close": "47000"}],
    }
    movement = market_movement(quote, bars)
    assert movement["changes"]["1h"] == "-6.00"
    assert movement["changes"]["4h"] == "-9.62"
    assert "from_high_24h_pct" in movement


def test_thesis_progress_reports_target_distance_and_reached() -> None:
    thesis = SimpleNamespace(
        structured_content={
            "scenarios": [
                {"id": "base", "direction": "UP", "target_price": "55000"},
                {"id": "bear", "direction": "DOWN", "target_price": "50000"},
            ],
            "risk": {"take_profit_price": "56000"},
        }
    )
    progress = thesis_progress(thesis, Decimal("52000"), "LONG")  # type: ignore[arg-type]
    assert progress is not None
    assert progress["target_reached"] is False
    assert progress["nearest_target"]["target_price"] == "55000"
    assert progress["nearest_target"]["distance_pct"] == "5.77"

    reached = thesis_progress(thesis, Decimal("56000"), "LONG")  # type: ignore[arg-type]
    assert reached is not None
    assert reached["target_reached"] is True
    assert reached["take_profit_reached"] is True


def test_technical_summary_uses_ohlcv_only() -> None:
    bars = {
        "1h": [
            {
                "high": "101",
                "low": "99",
                "volume": "10",
                "confirmed": True,
                "atr14": "1.2",
                "open_time": "t1",
            },
            {
                "high": "105",
                "low": "100",
                "volume": "20",
                "confirmed": True,
                "atr14": "1.4",
                "open_time": "t2",
            },
            {
                "high": "110",
                "low": "96",
                "volume": "30",
                "confirmed": True,
                "atr14": "1.6",
                "open_time": "t3",
            },
            {
                "high": "102",
                "low": "97",
                "volume": "40",
                "confirmed": True,
                "atr14": "1.8",
                "open_time": "t4",
            },
            {
                "high": "104",
                "low": "99",
                "volume": "50",
                "confirmed": True,
                "atr14": "2.0",
                "open_time": "t5",
            },
        ],
        "4h": [],
        "1d": [],
    }
    summary = technical_summary(bars)
    frame = summary["timeframes"]["1h"]
    assert frame["atr14"] == "2.0"
    assert frame["volume_ratio"] == "2"
    assert len(frame["swing_highs"]) >= 1
    assert "仅使用 OHLCV" in summary["note"]

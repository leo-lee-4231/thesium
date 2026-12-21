from datetime import UTC, datetime

from app.application.digest_templates import build_daily_digest
from app.db.models import Asset, InvestmentStream


def test_build_digest_contains_plan_and_health_without_news() -> None:
    stream = InvestmentStream(
        name="BTC 产品",
        timezone="Asia/Shanghai",
        monitor_interval_minutes=60,
        agent_enabled=True,
        created_at=datetime(2026, 11, 15, 0, 0, tzinfo=UTC),
    )
    asset = Asset(symbol="BTC", name="Bitcoin", kind="CRYPTO")
    context = {
        "allocation": {
            "account_equity_usd": "5800",
            "target_position_pct": "100",
            "target_capital_usd": "5800",
            "allocated_capital_usd": "1450",
            "current_allocation_pct": "25",
            "remaining_allocation_pct": "75",
            "remaining_capital_usd": "4350",
            "spot_value_usd": "1450",
            "perp_margin_usd": "0",
            "perp_notional_usd": "0",
            "allowed_market_types": ["SPOT", "PERP"],
            "remaining_risk_budget_usd": "580",
            "warnings": [],
        },
        "market": {
            "quote": {
                "instrument": "BTC-USDT",
                "price": "64000",
                "change_24h_pct": "-2.5",
                "staleness": "FRESH",
            },
            "indicators": {
                "1h": {
                    "trend": "DOWN",
                    "rsi14": 41.2,
                    "ema20": 65000,
                    "macd_hist": -10.5,
                    "as_of": "2026-11-15T03:00:00Z",
                }
            },
            "derivatives": None,
        },
        "spot": {
            "state": {"quantity": "0", "avg_cost": "0"},
            "metrics": {"market_value": "0", "unrealized_pnl": "0"},
        },
        "derivative": None,
        "risk_plan": None,
    }
    ops = {
        "scheduler_enabled": True,
        "stream": {
            "last_monitored_at": "2026-11-15T00:00:00Z",
            "next_monitor_at": "2026-11-15T01:00:00Z",
        },
        "runs": {"last_24h": {"SUCCEEDED": 3}, "last_failed": None},
        "jobs": {"pending_or_running": 0, "failed_24h": 0},
        "decisions": {"last_24h": 1},
        "notifications": {"last_7d": {"SENT": 1, "SKIPPED": 4}},
        "market": {"price": "64000", "staleness": "FRESH", "last_snapshot_at": None},
    }
    plan = {
        "summary": "当前已建仓 25%，回踩支撑分批买入。",
        "orders": [
            {
                "sequence": 1,
                "market_type": "SPOT",
                "action": "BUY",
                "order_type": "LIMIT",
                "price": "50000",
                "quantity_base": "0.03",
                "notional_usd": "1500.00",
                "stop_loss": {
                    "price": "47000",
                    "source": "DERIVED",
                    "risk_amount_usd": "90.00",
                    "risk_pct_equity": "1.55",
                    "warnings": ["跌破日线支撑后计划失效"],
                },
                "rationale": "回踩 50,000 高概率止跌区",
            }
        ],
        "invalidation_conditions": [{"condition": "跌破 47,000"}],
        "notes": "未用满剩余资金。",
        "warnings": [],
    }
    subject, text, body_html = build_daily_digest(
        stream=stream,
        asset=asset,
        context=context,
        plan=plan,
        analysis_error=None,
        ops=ops,
        scheduled_for=datetime(2026, 11, 15, 0, 0, tzinfo=UTC),
    )
    assert "每日挂单计划" in subject
    assert "今日计划" in text
    assert "今天做什么" in text
    assert "买入" in text
    assert "资金与仓位" in text
    assert "50,000" in text
    assert "系统健康度" in text
    assert "新闻" not in text
    assert "Bitcoin moves" not in body_html
    assert "0.03" in body_html

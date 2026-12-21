from datetime import date
from types import SimpleNamespace

from app.application.daily_plan_service import effective_plan_status


def digest(status: str = "SENT", plan: object = None, local_date: date | None = None):
    return SimpleNamespace(
        status=status,
        plan=plan,
        local_date=local_date or date(2026, 12, 21),
    )


def test_plan_status_without_digest() -> None:
    assert effective_plan_status(None, date(2026, 12, 21)) == "UNAVAILABLE"


def test_plan_status_failed_and_pending() -> None:
    assert effective_plan_status(digest(status="FAILED"), date(2026, 12, 21)) == "FAILED"
    assert effective_plan_status(digest(status="PENDING"), date(2026, 12, 21)) == "PENDING"


def test_plan_status_active_and_expired() -> None:
    plan = {"orders": []}
    assert effective_plan_status(digest(plan=plan), date(2026, 12, 21)) == "ACTIVE"
    assert effective_plan_status(
        digest(plan=plan, local_date=date(2026, 12, 20)), date(2026, 12, 21)
    ) == "EXPIRED"

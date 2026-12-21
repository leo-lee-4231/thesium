from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DailyDigest, InvestmentStream


def effective_plan_status(digest: DailyDigest | None, today: date) -> str:
    if digest is None:
        return "UNAVAILABLE"
    if digest.status == "FAILED":
        return "FAILED"
    if digest.status != "SENT":
        return "PENDING"
    if not digest.plan:
        return "UNAVAILABLE"
    if digest.local_date < today:
        return "EXPIRED"
    return "ACTIVE"


class DailyPlanService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def latest(self, stream_id: UUID) -> dict[str, object] | None:
        stream = await self._session.get(InvestmentStream, stream_id)
        if stream is None:
            return None
        digest = await self._session.scalar(
            select(DailyDigest)
            .where(DailyDigest.stream_id == stream_id)
            .order_by(DailyDigest.local_date.desc(), DailyDigest.created_at.desc())
            .limit(1)
        )
        try:
            zone = ZoneInfo(stream.timezone)
        except ZoneInfoNotFoundError:
            zone = ZoneInfo("Asia/Shanghai")
        today = datetime.now(UTC).astimezone(zone).date()
        status = effective_plan_status(digest, today)
        return {
            "stream_id": stream_id,
            "date": digest.local_date.isoformat() if digest is not None else None,
            "status": status,
            "sent_at": digest.sent_at if digest is not None else None,
            "generated_at": digest.created_at if digest is not None else None,
            "error": digest.error if digest is not None else None,
            "plan": digest.plan if digest is not None else None,
        }

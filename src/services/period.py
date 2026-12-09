from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.database.financial_models import FinancialTransaction

PeriodName = Literal["this_month", "last_month", "3m", "6m", "12m", "ytd", "all", "custom", "latest"]


@dataclass(frozen=True)
class ResolvedPeriod:
    start: date | None
    end: date | None
    previous_start: date | None
    previous_end: date | None
    requested_period: str
    label: str
    first_date: date | None
    last_date: date | None
    is_stale: bool
    anchored_to: date | None
    has_data: bool
    reason: str | None

    def metadata(self) -> dict:
        return {
            "period": {
                "label": self.label,
                "start": self.start.isoformat() if self.start else None,
                "end": self.end.isoformat() if self.end else None,
            },
            "requestedPeriod": self.requested_period,
            "dataRange": {
                "first": self.first_date.isoformat() if self.first_date else None,
                "last": self.last_date.isoformat() if self.last_date else None,
            },
            "isStale": self.is_stale,
            "anchoredTo": self.anchored_to.isoformat() if self.anchored_to else None,
            "hasData": self.has_data,
            "reason": self.reason,
        }


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _add_months(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 + months
    year, month0 = divmod(month_index, 12)
    month = month0 + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def _period_bounds(
    period: str,
    today: date,
    first_date: date | None,
    last_date: date | None,
    start_date: date | None,
    end_date: date | None,
) -> tuple[date | None, date | None]:
    if period == "custom":
        if not start_date or not end_date or start_date > end_date:
            raise ValueError("custom period requires start_date <= end_date")
        return start_date, end_date
    if period == "all":
        return first_date, last_date
    if period == "latest":
        anchor = last_date or today
        start = _month_start(anchor)
        return start, date(anchor.year, anchor.month, monthrange(anchor.year, anchor.month)[1])
    if period == "this_month":
        anchor = today
        start = _month_start(anchor)
        return start, date(anchor.year, anchor.month, monthrange(anchor.year, anchor.month)[1])
    if period == "last_month":
        anchor = _add_months(_month_start(today), -1)
        return anchor, date(anchor.year, anchor.month, monthrange(anchor.year, anchor.month)[1])
    if period == "ytd":
        return date(today.year, 1, 1), today
    if period in {"3m", "6m", "12m"}:
        count = int(period[:-1])
        end = today
        return _month_start(_add_months(_month_start(end), -(count - 1))), end
    raise ValueError(f"Unsupported period: {period}")


def resolve_period(
    db: Session,
    user_id: int,
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    anchor: Literal["auto", "fixed"] = "auto",
    today: date | None = None,
) -> ResolvedPeriod:
    today = today or date.today()
    first_dt, last_dt = db.execute(
        select(func.min(FinancialTransaction.transaction_date), func.max(FinancialTransaction.transaction_date))
        .where(FinancialTransaction.user_id == user_id)
    ).one()
    first = first_dt.date() if first_dt else None
    last = last_dt.date() if last_dt else None
    start, end = _period_bounds(period, today, first, last, start_date, end_date)
    has_data = False
    if start and end:
        has_data = bool(
            db.scalar(
                select(FinancialTransaction.id)
                .where(
                    FinancialTransaction.user_id == user_id,
                    FinancialTransaction.transaction_date >= start,
                    FinancialTransaction.transaction_date < end + timedelta(days=1),
                )
                .limit(1)
            )
        )

    stale = False
    anchored_to = None
    if not has_data and last and anchor == "auto" and period != "all":
        if period == "custom":
            length = (end - start).days + 1 if start and end else 1
            end = last
            start = end - timedelta(days=length - 1)
            stale = True
            anchored_to = last
        elif period == "ytd":
            effective = date(last.year, 1, 1), last
            start, end = effective
            stale = last.year != today.year
            anchored_to = last if stale else None
        else:
            start = _month_start(last)
            end = date(last.year, last.month, monthrange(last.year, last.month)[1])
            stale = last < today.replace(day=1)
            anchored_to = last if stale or period == "latest" else None
        has_data = True
    elif period == "latest" and last and last < today.replace(day=1):
        stale = True
        anchored_to = last

    if period == "all":
        previous_start = previous_end = None
    elif start and end:
        length = (end - start).days + 1
        previous_end = start - timedelta(days=1)
        previous_start = previous_end - timedelta(days=length - 1)
    else:
        previous_start = previous_end = None

    if not first:
        reason = "NO_DATA_AT_ALL"
    elif not has_data:
        reason = "NO_DATA_IN_PERIOD"
    else:
        reason = None
    if start and end and start.month == end.month:
        label = start.strftime("%b %Y")
    elif start and end:
        label = f"{start.strftime('%d %b %Y')} – {end.strftime('%d %b %Y')}"
    else:
        label = "All time" if period == "all" else "No data"
    return ResolvedPeriod(
        start=start,
        end=end,
        previous_start=previous_start,
        previous_end=previous_end,
        requested_period=period,
        label=label,
        first_date=first,
        last_date=last,
        is_stale=stale,
        anchored_to=anchored_to,
        has_data=has_data,
        reason=reason,
    )

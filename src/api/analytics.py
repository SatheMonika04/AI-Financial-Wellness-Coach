from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from statistics import mean
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.api.auth import current_user, get_db
from src.database.financial_models import (
    FinancialAnomalyReview,
    FinancialBudget,
    FinancialTransaction,
    UserPreferences,
)
from src.database.models import User
from src.services.period import ResolvedPeriod, resolve_period

router = APIRouter(prefix="/api/analytics", tags=["analytics"])
insights_router = APIRouter(prefix="/api", tags=["analytics"])
PeriodName = Literal["this_month", "last_month", "3m", "6m", "12m", "ytd", "all", "custom", "latest"]
_ESSENTIAL_CATEGORIES = {"housing", "utilities", "insurance", "emi", "loans"}


def _transactions(
    db: Session,
    user_id: int,
    start: date | None,
    end: date | None,
) -> list[FinancialTransaction]:
    statement = select(FinancialTransaction).where(FinancialTransaction.user_id == user_id)
    if start:
        statement = statement.where(FinancialTransaction.transaction_date >= start)
    if end:
        statement = statement.where(FinancialTransaction.transaction_date < end + timedelta(days=1))
    return db.scalars(statement.order_by(FinancialTransaction.transaction_date.asc())).all()


def _period(
    db: Session,
    user_id: int,
    period: PeriodName,
    start_date: date | None,
    end_date: date | None,
) -> ResolvedPeriod:
    try:
        return resolve_period(db, user_id, period, start_date, end_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _months_covered(start: date | None, end: date | None) -> int:
    if not start or not end:
        return 0
    return (end.year - start.year) * 12 + end.month - start.month + 1


def _money(rows: list[FinancialTransaction], kind: str) -> Decimal:
    return sum(
        (Decimal(row.amount) for row in rows if row.transaction_type == kind),
        Decimal("0"),
    )


def _metrics(
    rows: list[FinancialTransaction],
    start: date | None = None,
    end: date | None = None,
) -> dict[str, Decimal | int | float | None]:
    income = _money(rows, "income")
    expenses = _money(rows, "expense")
    expenses_rows = [row for row in rows if row.transaction_type == "expense"]
    net = income - expenses
    category_totals: dict[str, Decimal] = defaultdict(Decimal)
    for row in expenses_rows:
        category_totals[row.category] += Decimal(row.amount)
    weekdays = [row for row in expenses_rows if row.transaction_date.weekday() < 5]
    weekends = [row for row in expenses_rows if row.transaction_date.weekday() >= 5]
    if start and end:
        begin, finish = start, end
    elif rows:
        date_values = [row.transaction_date.date() for row in rows]
        begin, finish = min(date_values), max(date_values)
    else:
        begin = finish = None
    if begin and finish:
        weekday_counts = sum(1 for n in range((finish - begin).days + 1) if (begin + timedelta(days=n)).weekday() < 5)
        weekend_counts = (finish - begin).days + 1 - weekday_counts
    else:
        weekday_counts = weekend_counts = 0
    return {
        "income": income,
        "expenses": expenses,
        "netCashFlow": net,
        "savingsRate": float(net / income) if income else None,
        "transactionCount": len(rows),
        "avgTransaction": expenses / len(expenses_rows) if expenses_rows else None,
        "weekdayAvgPerDay": float(sum((Decimal(row.amount) for row in weekdays), Decimal(0)) / weekday_counts) if weekday_counts else None,
        "weekendAvgPerDay": float(sum((Decimal(row.amount) for row in weekends), Decimal(0)) / weekend_counts) if weekend_counts else None,
        "topCategory": max(category_totals, key=category_totals.get) if category_totals else None,
    }


def _metric_pair(value, previous, current_has_data: bool, previous_has_data: bool) -> dict:
    current_value = float(value) if isinstance(value, Decimal) else value
    previous_value = float(previous) if isinstance(previous, Decimal) else previous
    change = None
    if previous_has_data and previous_value not in (None, 0) and current_value is not None:
        change = (current_value - previous_value) / abs(previous_value) * 100
    elif previous_has_data and previous_value == 0 and current_value is not None:
        change = 0.0 if current_value == 0 else None
    return {
        "value": current_value if current_has_data else None,
        "previous": previous_value if previous_has_data else None,
        "changePct": round(change, 2) if change is not None else None,
    }


def _resolved_data(db: Session, user: User, resolved: ResolvedPeriod):
    rows = _transactions(db, user.id, resolved.start, resolved.end)
    previous = (
        _transactions(db, user.id, resolved.previous_start, resolved.previous_end)
        if resolved.previous_start and resolved.previous_end
        else []
    )
    return rows, previous


def _kpis(db: Session, user: User, resolved: ResolvedPeriod) -> dict:
    rows, previous = _resolved_data(db, user, resolved)
    current = _metrics(rows, resolved.start, resolved.end)
    prior = _metrics(previous, resolved.previous_start, resolved.previous_end)
    all_to_end = _transactions(db, user.id, resolved.first_date, resolved.end)
    all_to_previous_end = _transactions(db, user.id, resolved.first_date, resolved.previous_end)
    current_savings = _money(all_to_end, "income") - _money(all_to_end, "expense")
    previous_savings = _money(all_to_previous_end, "income") - _money(all_to_previous_end, "expense")
    metrics = {}
    for key in ("income", "expenses", "netCashFlow", "savingsRate", "transactionCount", "avgTransaction", "weekdayAvgPerDay", "weekendAvgPerDay"):
        metrics[key] = _metric_pair(current[key], prior[key], bool(rows), bool(previous))
    metrics["currentSavings"] = _metric_pair(current_savings, previous_savings, bool(all_to_end), bool(all_to_previous_end))
    metrics["topCategory"] = {
        "value": current["topCategory"] if rows else None,
        "previous": prior["topCategory"] if previous else None,
        "changePct": None,
    }
    return {"metrics": metrics, "meta": resolved.metadata()}


def _monthly(db: Session, user: User, months: int) -> list[dict]:
    resolved = resolve_period(db, user.id, "latest")
    if not resolved.last_date:
        return []
    month_index = resolved.last_date.year * 12 + resolved.last_date.month - 1 - (months - 1)
    first_year, month0 = divmod(month_index, 12)
    first_month = date(first_year, month0 + 1, 1)
    start = first_month
    end = date(resolved.last_date.year, resolved.last_date.month, 1)
    rows = _transactions(db, user.id, start, resolved.last_date)
    grouped: dict[str, list[FinancialTransaction]] = defaultdict(list)
    for row in rows:
        grouped[row.transaction_date.strftime("%Y-%m")].append(row)
    values = []
    cursor = start
    while cursor <= end:
        key = cursor.strftime("%Y-%m")
        month_rows = grouped.get(key, [])
        income, expenses = _money(month_rows, "income"), _money(month_rows, "expense")
        values.append({
            "month": key,
            "label": cursor.strftime("%b %y"),
            "income": float(income),
            "expenses": float(expenses),
            "net": float(income - expenses),
            "savingsRate": float((income - expenses) / income) if income else None,
        })
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
    return values


def _category_rows(rows, prior_rows):
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    counts: dict[str, int] = defaultdict(int)
    previous: dict[str, Decimal] = defaultdict(Decimal)
    for row in rows:
        if row.transaction_type == "expense":
            amounts[row.category] += Decimal(row.amount)
            counts[row.category] += 1
    for row in prior_rows:
        if row.transaction_type == "expense":
            previous[row.category] += Decimal(row.amount)
    total = sum(amounts.values(), Decimal(0))
    return [
        {
            "category": category,
            "amount": float(amount),
            "percent": float(amount / total * 100) if total else 0.0,
            "count": counts[category],
            "previousAmount": float(previous[category]),
            "changePct": round(float((amount - previous[category]) / previous[category] * 100), 2) if previous[category] else None,
        }
        for category, amount in sorted(amounts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _normalized_merchant(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", value.casefold())).strip()


def _recurring(rows: list[FinancialTransaction]) -> list[dict]:
    merchants: dict[str, list[FinancialTransaction]] = defaultdict(list)
    for row in rows:
        if row.transaction_type == "expense":
            merchants[_normalized_merchant(row.merchant)].append(row)
    recurring = []
    cadence_days = (7, 14, 30, 90, 365)
    for name, entries in merchants.items():
        entries.sort(key=lambda item: item.transaction_date)
        if len(entries) < 3:
            continue
        recent_cluster: list[FinancialTransaction] = [entries[0]]
        for item in entries[1:]:
            center = mean(float(row.amount) for row in recent_cluster)
            interval = (item.transaction_date.date() - recent_cluster[-1].transaction_date.date()).days
            if center and abs(float(item.amount) - center) / center <= 0.1 and any(abs(interval - expected) <= max(2, expected * 0.1) for expected in cadence_days):
                recent_cluster.append(item)
            else:
                recent_cluster = [item]
        if len(recent_cluster) < 3:
            continue
        intervals = [(b.transaction_date.date() - a.transaction_date.date()).days for a, b in zip(recent_cluster, recent_cluster[1:])]
        avg_interval = round(mean(intervals))
        cadence = min(cadence_days, key=lambda expected: abs(expected - avg_interval))
        amount = mean(float(row.amount) for row in recent_cluster)
        monthly_cost = amount * (30 / cadence)
        next_date = recent_cluster[-1].transaction_date.date() + timedelta(days=cadence)
        recurring.append({
            "merchant": recent_cluster[-1].merchant,
            "normalizedMerchant": name,
            "category": recent_cluster[-1].category,
            "amount": round(amount, 2),
            "occurrences": len(recent_cluster),
            "cadenceDays": cadence,
            "cadence": {7: "weekly", 14: "biweekly", 30: "monthly", 90: "quarterly", 365: "yearly"}[cadence],
            "nextExpectedDate": next_date.isoformat(),
            "monthlyCost": round(monthly_cost, 2),
        })
    return sorted(recurring, key=lambda item: item["monthlyCost"], reverse=True)


def _weekday(rows: list[FinancialTransaction], start: date | None, end: date | None, all_rows: list[FinancialTransaction]):
    recurring_ids = {
        _normalized_merchant(item["normalizedMerchant"])
        for item in _recurring(all_rows)
    }
    daily: dict[date, Decimal] = defaultdict(Decimal)
    for row in rows:
        category = row.category.casefold()
        if row.transaction_type != "expense" or category in _ESSENTIAL_CATEGORIES or _normalized_merchant(row.merchant) in recurring_ids:
            continue
        daily[row.transaction_date.date()] += Decimal(row.amount)
    if not start or not end:
        return [{"weekday": idx, "label": name, "average": None, "occurrences": 0} for idx, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))]
    totals = [Decimal(0) for _ in range(7)]
    occurrences = [0 for _ in range(7)]
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        weekday = day.weekday()
        totals[weekday] += daily.get(day, Decimal(0))
        occurrences[weekday] += 1
    labels = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    return [
        {"weekday": idx, "label": labels[idx], "average": float(totals[idx] / occurrences[idx]) if occurrences[idx] else None, "occurrences": occurrences[idx]}
        for idx in range(7)
    ]


def _trend(rows: list[FinancialTransaction], period: ResolvedPeriod):
    spend: dict[date, Decimal] = defaultdict(Decimal)
    for row in rows:
        if row.transaction_type == "expense":
            spend[row.transaction_date.date()] += Decimal(row.amount)
    if not period.start or not period.end:
        return []
    points = []
    cumulative = Decimal(0)
    window: list[Decimal] = []
    for offset in range((period.end - period.start).days + 1):
        day = period.start + timedelta(days=offset)
        amount = spend.get(day, Decimal(0))
        cumulative += amount
        window.append(amount)
        if len(window) > 7:
            window.pop(0)
        points.append({"date": day.isoformat(), "amount": float(amount), "cumulative": float(cumulative), "rolling7DayAverage": float(sum(window, Decimal(0)) / len(window))})
    return points


def _narrative(kpis: dict) -> dict:
    expense = kpis["metrics"]["expenses"]
    if expense["previous"] is None or expense["changePct"] is None:
        return {"text": "There is not enough prior-period data to compare spending yet.", "hasComparison": False}
    change = expense["value"] - expense["previous"]
    direction = "increased" if change > 0 else "decreased" if change < 0 else "stayed the same"
    return {
        "text": f"Spending {direction} by ₹{abs(change):,.2f} ({abs(expense['changePct']):.1f}%) to ₹{expense['value']:,.2f}.",
        "hasComparison": True,
        "changeAmount": round(change, 2),
        "changePct": expense["changePct"],
    }


def _query_period(
    user: User,
    db: Session,
    period: PeriodName,
    start_date: date | None,
    end_date: date | None,
) -> ResolvedPeriod:
    return _period(db, user.id, period, start_date, end_date)


@router.get("/kpis")
def analytics_kpis(
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    return _kpis(db, user, _query_period(user, db, period, start_date, end_date))


@router.get("/monthly")
def analytics_monthly(
    months: int = Query(default=6, ge=3, le=12),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    if months not in {3, 6, 12}:
        raise HTTPException(status_code=422, detail="months must be one of 3, 6, or 12")
    resolved = resolve_period(db, user.id, "latest")
    return {"items": _monthly(db, user, months), "meta": resolved.metadata()}


@router.get("/categories")
def analytics_categories(
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    category: str | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, prior = _resolved_data(db, user, resolved)
    items = _category_rows(rows, prior)
    selected = next((item for item in items if item["category"] == category), None) if category else None
    transactions = [
        {
            "id": str(row.id),
            "date": row.transaction_date.isoformat(timespec="minutes"),
            "merchant": row.merchant,
            "description": row.description,
            "category": row.category,
            "type": row.transaction_type,
            "amount": float(row.amount),
        }
        for row in rows
        if row.category == category and row.transaction_type == "expense"
    ] if category else []
    return {"items": items, "selectedCategory": selected, "transactions": transactions, "meta": resolved.metadata()}


@router.get("/weekday")
def analytics_weekday(
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, previous_rows = _resolved_data(db, user, resolved)
    history = _transactions(db, user.id, resolved.first_date, resolved.last_date)
    return {
        "items": _weekday(rows, resolved.start, resolved.end, history),
        "excludedCategories": ["Housing", "Utilities", "Insurance", "EMI", "Loans", "detected recurring bills"],
        "meta": resolved.metadata(),
    }


@router.get("/trend")
def analytics_trend(
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, _ = _resolved_data(db, user, resolved)
    return {"items": _trend(rows, resolved), "meta": resolved.metadata()}


@router.get("/merchants")
def analytics_merchants(
    limit: int = Query(default=10, ge=1, le=50),
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, _ = _resolved_data(db, user, resolved)
    totals: dict[str, list[Decimal | int]] = defaultdict(lambda: [Decimal(0), 0])
    display: dict[str, str] = {}
    categories: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for row in rows:
        if row.transaction_type == "expense":
            key = _normalized_merchant(row.merchant)
            display.setdefault(key, row.merchant)
            totals[key][0] += Decimal(row.amount)
            totals[key][1] += 1
            categories[key][row.category] += Decimal(row.amount)
    items = sorted(
        [
            {"merchant": display[key], "total": float(values[0]), "count": int(values[1]), "avgTicket": float(values[0] / values[1]), "category": max(categories[key], key=categories[key].get)}
            for key, values in totals.items()
        ],
        key=lambda item: item["total"],
        reverse=True,
    )[:limit]
    return {"items": items, "meta": resolved.metadata()}


@router.get("/largest")
def analytics_largest(
    limit: int = Query(default=10, ge=1, le=50),
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, _ = _resolved_data(db, user, resolved)
    items = sorted(
        (row for row in rows if row.transaction_type == "expense"),
        key=lambda row: Decimal(row.amount),
        reverse=True,
    )[:limit]
    return {
        "items": [
            {"id": str(row.id), "date": row.transaction_date.isoformat(timespec="minutes"), "merchant": row.merchant, "description": row.description, "category": row.category, "amount": float(row.amount)}
            for row in items
        ],
        "meta": resolved.metadata(),
    }


@router.get("/recurring")
def analytics_recurring(
    period: PeriodName = "all",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, _ = _resolved_data(db, user, resolved)
    return {"items": _recurring(rows), "meta": resolved.metadata()}


@router.get("/narrative")
def analytics_narrative(
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    return {**_narrative(_kpis(db, user, resolved)), "meta": resolved.metadata()}


@router.get("/insights")
@insights_router.get("/insights")
def analytics_insights(
    period: PeriodName = "this_month",
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, prior = _resolved_data(db, user, resolved)
    insights = []
    categories = _category_rows(rows, prior)
    changed = [item for item in categories if item["previousAmount"] > 0]
    if changed:
        top_change = max(changed, key=lambda item: abs(item["changePct"] or 0))
        insights.append({"id": "category-change", "type": "change", "title": f"{top_change['category']} spending changed", "body": f"Spending changed by {top_change['changePct']:.1f}% versus the previous period.", "severity": "medium", "metric": "changePct", "value": top_change["changePct"], "period": resolved.label})
    by_day: dict[date, Decimal] = defaultdict(Decimal)
    for row in rows:
        if row.transaction_type == "expense":
            by_day[row.transaction_date.date()] += Decimal(row.amount)
    if by_day:
        day, amount = max(by_day.items(), key=lambda item: item[1])
        insights.append({"id": "highest-day", "type": "spending", "title": "Highest-spend day", "body": f"Your highest recorded spend was on {day.isoformat()}.", "severity": "info", "metric": "amount", "value": float(amount), "period": resolved.label})
    recurring = _recurring(_transactions(db, user.id, resolved.first_date, resolved.last_date))
    if recurring:
        monthly_cost = sum(item["monthlyCost"] for item in recurring)
        insights.append({"id": "recurring-cost", "type": "recurring", "title": "Recurring payments detected", "body": f"{len(recurring)} recurring payment patterns total about ₹{monthly_cost:,.2f} per month.", "severity": "info", "metric": "monthlyCost", "value": round(monthly_cost, 2), "period": resolved.label})
    kpis = _kpis(db, user, resolved)["metrics"]
    if kpis["savingsRate"]["value"] is not None:
        insights.append({"id": "savings-rate", "type": "savings", "title": "Savings rate", "body": f"Savings rate for this period is {kpis['savingsRate']['value'] * 100:.1f}%.", "severity": "info", "metric": "savingsRate", "value": kpis["savingsRate"]["value"], "period": resolved.label})
    budgets = db.scalars(select(FinancialBudget).where(FinancialBudget.user_id == user.id)).all()
    spent_by_category: dict[str, Decimal] = defaultdict(Decimal)
    budget_months = _months_covered(resolved.start, resolved.end)
    for row in rows:
        if row.transaction_type == "expense":
            spent_by_category[row.category] += Decimal(row.amount)
    for budget in budgets:
        limit = Decimal(budget.monthly_limit) * budget_months
        spent = spent_by_category[budget.category]
        if limit and spent >= limit * Decimal("0.85"):
            insights.append({"id": f"budget-risk-{budget.category}", "type": "budget", "title": f"{budget.category} budget at risk", "body": f"Spending is {float(spent / limit * 100):.0f}% of the saved limit.", "severity": "high" if spent >= limit else "medium", "metric": "percentUsed", "value": round(float(spent / limit), 3), "period": resolved.label})
    anomalies = db.scalars(
        select(FinancialAnomalyReview).join(
            FinancialTransaction, FinancialTransaction.id == FinancialAnomalyReview.transaction_id
        ).where(
            FinancialAnomalyReview.user_id == user.id,
            FinancialAnomalyReview.flagged.is_(True),
            FinancialTransaction.transaction_date >= resolved.start if resolved.start else True,
            FinancialTransaction.transaction_date < resolved.end + timedelta(days=1) if resolved.end else True,
        ).order_by(FinancialAnomalyReview.detected_at.desc()).limit(1)
    ).first()
    if anomalies:
        insights.append({"id": f"anomaly-{anomalies.transaction_id}", "type": "anomaly", "title": "Unusual transaction flagged", "body": (anomalies.reasons or ["Review a transaction marked unusual."])[0], "severity": anomalies.severity or "medium", "metric": "transactionId", "value": str(anomalies.transaction_id), "period": resolved.label})
    return {"items": insights[:6], "reason": "NO_DATA_AT_ALL" if not resolved.first_date else None, "meta": resolved.metadata()}


@router.get("/overview")
def analytics_overview(
    period: PeriodName = "this_month",
    months: int = Query(default=6, ge=3, le=12),
    start_date: date | None = None,
    end_date: date | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    resolved = _query_period(user, db, period, start_date, end_date)
    rows, previous_rows = _resolved_data(db, user, resolved)
    recent = _transactions(db, user.id, resolved.first_date, resolved.last_date)[-7:][::-1]
    meta = resolved.metadata()
    anomaly_rows = db.scalars(
        select(FinancialAnomalyReview)
        .join(FinancialTransaction, FinancialTransaction.id == FinancialAnomalyReview.transaction_id)
        .where(
            FinancialAnomalyReview.user_id == user.id,
            FinancialAnomalyReview.flagged.is_(True),
            FinancialTransaction.transaction_date >= resolved.start if resolved.start else True,
            FinancialTransaction.transaction_date < resolved.end + timedelta(days=1) if resolved.end else True,
        )
    ).all()
    preference = db.get(UserPreferences, user.id)
    profile = preference.profile if preference else {}
    estimated_income = None
    income_months: dict[str, Decimal] = defaultdict(Decimal)
    all_income = _transactions(db, user.id, resolved.first_date, resolved.last_date)
    for row in all_income:
        if row.transaction_type == "income":
            income_months[row.transaction_date.strftime("%Y-%m")] += Decimal(row.amount)
    if income_months:
        last_three = sorted(income_months.items())[-3:]
        estimated_income = float(sum((value for _, value in last_three), Decimal(0)) / len(last_three))
    profile_income = profile.get("monthlyIncome")
    budget_rows = db.scalars(select(FinancialBudget).where(FinancialBudget.user_id == user.id)).all()
    limits = {row.category: float(row.monthly_limit) for row in budget_rows}
    period_months = _months_covered(resolved.start, resolved.end)
    spend = defaultdict(float)
    for row in rows:
        if row.transaction_type == "expense":
            spend[row.category] += float(row.amount)
    budget_categories = []
    for category in sorted(set(spend) | set(limits)):
        limit = limits.get(category, 0.0) * period_months
        amount = spend.get(category, 0.0)
        ratio = amount / limit if limit else 0.0
        budget_categories.append({
            "category": category,
            "spent": amount,
            "limit": limit or None,
            "remaining": limit - amount if limit else None,
            "percentUsed": ratio if limit else None,
            "status": "no_limit" if not limit else "over" if ratio > 1 else "warning" if ratio >= 0.85 else "ok",
        })
    forecast_rows = (
        _transactions(db, user.id, max(resolved.last_date - timedelta(days=55), resolved.first_date), resolved.last_date)
        if resolved.last_date and resolved.first_date
        else []
    )
    expense_days = {
        row.transaction_date.date()
        for row in forecast_rows
        if row.transaction_type == "expense"
    }
    forecast_preview: dict
    if len(expense_days) < 30:
        forecast_preview = {
            "status": "insufficient_data",
            "reason": "INSUFFICIENT_HISTORY",
            "daysAvailable": len(expense_days),
            "daysRequired": 30,
            "points": [],
        }
    else:
        from src.Forecating.spending_forecasting_pipeline import forecast_weekday_baseline
        import pandas as pd

        forecast_preview = {
            "status": "ready",
            "forecastStartsOn": (resolved.last_date + timedelta(days=1)).isoformat(),
            "isStale": resolved.is_stale,
            "points": forecast_weekday_baseline(
                pd.DataFrame([{"transaction_date": row.transaction_date, "amount": float(row.amount)} for row in forecast_rows if row.transaction_type == "expense"]),
                7,
            ),
        }
    return {
        "kpis": _kpis(db, user, resolved),
        "monthly": {"items": _monthly(db, user, months), "meta": meta},
        "categories": {"items": _category_rows(rows, previous_rows), "meta": meta},
        "trend": {"items": _trend(rows, resolved), "meta": meta},
        "recentTransactions": [
            {"id": str(row.id), "date": row.transaction_date.isoformat(timespec="minutes"), "merchant": row.merchant, "description": row.description, "category": row.category, "type": row.transaction_type, "amount": float(row.amount), "paymentMethod": row.payment_method, "status": row.status}
            for row in recent
        ],
        "topAnomalies": [{"transactionId": str(row.transaction_id), "severity": row.severity, "reasons": row.reasons or []} for row in anomaly_rows[:5]],
        "anomalyCount": len(anomaly_rows),
        "budgetHealth": {"totalBudget": sum(limits.values()) * period_months, "totalSpent": sum(spend.values()), "categories": budget_categories, "monthlyIncome": {"value": profile_income or estimated_income, "source": "profile" if profile_income else "estimated_from_transactions" if estimated_income is not None else None}},
        "forecastPreview": forecast_preview,
        "insights": analytics_insights(period=period, start_date=start_date, end_date=end_date, user=user, db=db)["items"],
        "meta": meta,
    }

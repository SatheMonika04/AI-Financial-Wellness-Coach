from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from src.database.financial_models import FinancialTransaction, FinancialBudget


def _period_bounds(period: str) -> tuple[datetime | None, datetime | None, str]:
    today = date.today()
    if period == "last_month":
        first_this = today.replace(day=1)
        end_day = first_this - timedelta(days=1)
        start_day = end_day.replace(day=1)
        return datetime.combine(start_day, datetime.min.time()), datetime.combine(first_this, datetime.min.time()), "last month"
    if period in {"3m", "6m", "12m"}:
        months = int(period[:-1])
        month_index = today.year * 12 + today.month - 1 - (months - 1)
        year, month0 = divmod(month_index, 12)
        start_day = date(year, month0 + 1, 1)
        return datetime.combine(start_day, datetime.min.time()), datetime.combine(today + timedelta(days=1), datetime.min.time()), f"last {months} months"
    if period == "all":
        return None, datetime.combine(today + timedelta(days=1), datetime.min.time()), "all recorded time"
    start_day = today.replace(day=1)
    return datetime.combine(start_day, datetime.min.time()), datetime.combine(today + timedelta(days=1), datetime.min.time()), "this month"


def build_financial_context(db: Session, user_id: int, period: str) -> dict[str, Any]:
    start, end, label = _period_bounds(period)
    filters = [FinancialTransaction.user_id == user_id]
    if start:
        filters.append(FinancialTransaction.transaction_date >= start)
    if end:
        filters.append(FinancialTransaction.transaction_date < end)

    rows = db.scalars(
        select(FinancialTransaction)
        .where(*filters)
        .order_by(FinancialTransaction.transaction_date.desc())
        .limit(5000)
    ).all()

    income = sum((Decimal(row.amount) for row in rows if row.transaction_type == "income"), Decimal("0"))
    expenses = sum((Decimal(row.amount) for row in rows if row.transaction_type == "expense"), Decimal("0"))
    categories: dict[str, Decimal] = {}
    merchants: dict[str, Decimal] = {}
    for row in rows:
        if row.transaction_type != "expense":
            continue
        categories[row.category] = categories.get(row.category, Decimal("0")) + Decimal(row.amount)
        merchants[row.merchant] = merchants.get(row.merchant, Decimal("0")) + Decimal(row.amount)

    budgets = db.scalars(
        select(FinancialBudget).where(FinancialBudget.user_id == user_id)
    ).all()
    budget_context = []
    for budget in budgets:
        spent = categories.get(budget.category, Decimal("0"))
        limit = Decimal(budget.monthly_limit)
        budget_context.append({
            "category": budget.category,
            "monthly_limit": float(limit),
            "period_spend": float(spent),
            "percent_used": round(float(spent / limit * 100), 1) if limit else None,
        })

    largest = [
        {
            "date": row.transaction_date.date().isoformat(),
            "merchant": row.merchant,
            "category": row.category,
            "amount": float(row.amount),
        }
        for row in sorted(
            (r for r in rows if r.transaction_type == "expense"),
            key=lambda r: Decimal(r.amount),
            reverse=True,
        )[:5]
    ]

    return {
        "period": label,
        "currency": "INR",
        "income": float(income),
        "expenses": float(expenses),
        "net_cash_flow": float(income - expenses),
        "savings_rate_percent": round(float((income - expenses) / income * 100), 1) if income else None,
        "transaction_count": len(rows),
        "category_spending": [
            {"category": name, "amount": float(amount)}
            for name, amount in sorted(categories.items(), key=lambda item: item[1], reverse=True)
        ],
        "top_merchants": [
            {"merchant": name, "amount": float(amount)}
            for name, amount in sorted(merchants.items(), key=lambda item: item[1], reverse=True)[:5]
        ],
        "largest_expenses": largest,
        "budgets": budget_context,
        "has_data": bool(rows),
    }

import json
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Integer, select
from sqlalchemy.orm import Session

from src.api.auth import current_user, get_db
from src.database.models import User
from src.database.financial_models import FinancialAnomalyReview, FinancialBudget, FinancialTransaction, UserPreferences
from src.anomaly.pipeline import predict_anomalies
from src.Forecating.spending_forecasting_pipeline import MIN_DAYS_NEEDED, forecast_weekday_baseline
from src.Expense_Categorization.expense_categorization_pipeline_v2 import categorize_dataframe

router = APIRouter(prefix="/api/ml", tags=["machine learning"])
MODEL_PATH = Path(__file__).resolve().parents[1] / "models" / "expense_classifier_pipeline_v6.pkl"
FORECAST_MODEL_PATH = Path(__file__).resolve().parents[1] / "models" / "spending_forecaster.pkl"
FORECAST_METADATA_PATH = Path(__file__).resolve().parents[1] / "models" / "model_metadata.pkl"
CATEGORIES = {
    "Bills": "Utilities", "Entertainment": "Entertainment", "Food": "Dining",
    "Fuel": "Transportation", "Groceries": "Groceries", "Healthcare": "Healthcare",
    "Insurance": "Other", "Miscellaneous": "Other", "Other": "Other",
    "Personal Transfer": "Other", "Rent": "Housing", "Salary": "Income",
    "Shopping": "Shopping", "Subscription": "Entertainment", "Transport": "Transportation",
    "Travel": "Other", "Investment": "Other",
}
REVIEW_LABELS = {"Insurance", "Miscellaneous", "Personal Transfer", "Travel", "Investment"}
ANOMALY_ARTIFACT_DIR = Path(__file__).resolve().parents[1] / "anomaly" / "artifacts"
BUDGET_MODEL_PATH = Path(__file__).resolve().parents[2] / "models" / "budget_recommendation_model.pkl"


class CategorizationItem(BaseModel):
    description: str = Field(max_length=2000)
    amount: float = Field(gt=0, le=1_000_000_000)
    type: Literal["income", "expense"]
    paymentMethod: str | None = Field(default=None, max_length=40)


class CategorizationRequest(BaseModel):
    items: list[CategorizationItem] = Field(min_length=1, max_length=1000)


class CategoryPrediction(BaseModel):
    predictedCategory: str
    confidence: float
    needsReview: bool


class AnomalyRunRequest(BaseModel):
    transaction_ids: list[str] = Field(min_length=1, max_length=500)


class AnomalyResult(BaseModel):
    id: str
    flagged: bool
    score: float
    threshold: float
    severity: Literal["low", "medium", "high"]
    reasons: list[str]
    reviewStatus: Literal["new", "reviewed", "dismissed"]
    reviewHistory: list[dict]
    detectedAt: str
    source: Literal["model"]


class AnomalyRunResponse(BaseModel):
    analyzed: int
    flagged: int
    ranAt: str
    source: Literal["model"]
    results: list[AnomalyResult]


@router.get("/anomalies")
def list_anomaly_results(
    details: bool = False,
    period: str = "all",
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    from src.services.period import resolve_period

    try:
        resolved = resolve_period(db, user.id, period)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    statement = (
        select(FinancialAnomalyReview)
        .join(FinancialTransaction, FinancialTransaction.id == FinancialAnomalyReview.transaction_id)
        .where(
            FinancialAnomalyReview.user_id == user.id,
            FinancialTransaction.user_id == user.id,
        )
    )
    if details:
        statement = statement.where(FinancialAnomalyReview.flagged.is_(True))
        if resolved.start:
            statement = statement.where(FinancialTransaction.transaction_date >= resolved.start)
        if resolved.end:
            statement = statement.where(FinancialTransaction.transaction_date < resolved.end + timedelta(days=1))
    rows = db.scalars(
        statement.order_by(FinancialAnomalyReview.detected_at.desc().nullslast())
    ).all()
    results = [
        AnomalyResult(
            id=str(row.transaction_id), flagged=bool(row.flagged), score=float(row.score), threshold=float(row.threshold),
            severity=row.severity or "low", reasons=row.reasons or [], reviewStatus=row.review_status,
            reviewHistory=([{"at": row.updated_at.isoformat(timespec="minutes"), "action": row.review_status, "note": row.note}]
                           if row.review_status != "new" else []),
            detectedAt=(row.detected_at or row.updated_at).isoformat(timespec="minutes"), source="model",
        )
        for row in rows if row.flagged is not None and row.score is not None and row.threshold is not None
    ]
    return {"items": results, "totalCount": len(results), "meta": resolved.metadata()} if details else results


@router.get("/anomalies/runs")
def list_anomaly_runs(
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> list[dict]:
    from sqlalchemy import func

    rows = db.execute(
        select(
            FinancialAnomalyReview.detected_at,
            func.count(FinancialAnomalyReview.id),
            func.sum(FinancialAnomalyReview.flagged.cast(Integer)),
        )
        .where(
            FinancialAnomalyReview.user_id == user.id,
            FinancialAnomalyReview.detected_at.is_not(None),
        )
        .group_by(FinancialAnomalyReview.detected_at)
        .order_by(FinancialAnomalyReview.detected_at.desc())
    ).all()
    return [
        {"ranAt": detected.isoformat(timespec="seconds"), "analyzed": count, "flagged": int(flagged or 0)}
        for detected, count, flagged in rows
    ]


class AnomalyReviewInput(BaseModel):
    status: Literal["reviewed", "dismissed"]
    note: str | None = Field(default=None, max_length=500)


class ForecastRequest(BaseModel):
    horizonDays: int = Field(default=30, ge=1, le=90)


@lru_cache(maxsize=2)
def _load_budget_model(path: str):
    import joblib

    return joblib.load(path)


@router.post("/categorize", response_model=list[CategoryPrediction])
def categorize(
    payload: CategorizationRequest,
    _user: User = Depends(current_user),
    _db: Session = Depends(get_db),
) -> list[CategoryPrediction]:
    if not MODEL_PATH.is_file():
        raise HTTPException(status_code=503, detail="Expense categorization model artifact is unavailable")
    data = pd.DataFrame(
        [
            {
                "description": item.description,
                "amount": item.amount,
                "transaction_type": "Credit" if item.type == "income" else "Debit",
                "payment_method": item.paymentMethod or "Unknown",
            }
            for item in payload.items
        ]
    )
    try:
        result = categorize_dataframe(data, model_path=MODEL_PATH)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise HTTPException(status_code=503, detail=f"Categorization is unavailable: {exc}") from None
    except Exception:
        raise HTTPException(status_code=503, detail="Categorization model could not process this request") from None

    predictions: list[CategoryPrediction] = []
    for _, row in result.iterrows():
        label = str(row.get("model_prediction", row["predicted_category"]))
        confidence = float(row.get("category_confidence", 0.0))
        predictions.append(
            CategoryPrediction(
                predictedCategory=CATEGORIES.get(label, "Other"),
                confidence=confidence,
                needsReview=confidence < 0.6 or label in REVIEW_LABELS or label not in CATEGORIES,
            )
        )
    return predictions


@router.post("/anomalies", response_model=AnomalyRunResponse)
def detect_anomalies(
    payload: AnomalyRunRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> AnomalyRunResponse:
    if any(not value.isdigit() for value in payload.transaction_ids):
        raise HTTPException(status_code=422, detail="Transaction IDs must be numeric")
    try:
        transactions = db.scalars(
            select(FinancialTransaction).where(
                FinancialTransaction.user_id == user.id,
                FinancialTransaction.id.in_([int(value) for value in payload.transaction_ids]),
            ).order_by(FinancialTransaction.transaction_date.asc())
        ).all()
    except ValueError:
        raise HTTPException(status_code=422, detail="Transaction IDs must be numeric") from None
    if not transactions:
        return AnomalyRunResponse(analyzed=0, flagged=0, ranAt=datetime.utcnow().isoformat(), source="model", results=[])
    frame = pd.DataFrame(
        [
            {
                "transaction_id": str(row.id),
                "transaction_date": row.transaction_date.date().isoformat(),
                "transaction_time": row.transaction_date.time().isoformat(timespec="seconds"),
                "merchant": row.merchant,
                "description": row.description,
                "amount": float(row.amount),
                "category": row.category,
                "payment_method": row.payment_method or "Unknown",
            }
            for row in transactions
        ]
    )
    try:
        predicted = predict_anomalies(frame, artifact_dir=ANOMALY_ARTIFACT_DIR)
        threshold = float(json.loads((ANOMALY_ARTIFACT_DIR / "threshold.json").read_text(encoding="utf-8"))["threshold"])
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail="Anomaly detection model artifacts are unavailable") from None
    except Exception:
        raise HTTPException(status_code=503, detail="Anomaly detection could not process these transactions") from None
    reviews = {
        str(review.transaction_id): review
        for review in db.scalars(
            select(FinancialAnomalyReview).where(
                FinancialAnomalyReview.user_id == user.id,
                FinancialAnomalyReview.transaction_id.in_([row.id for row in transactions]),
            )
        ).all()
    }
    results: list[AnomalyResult] = []
    detected_at = datetime.utcnow()
    for _, prediction in predicted.iterrows():
        tx_id = str(prediction["transaction_id"])
        score = float(prediction["anomaly_score"])
        flagged = prediction["anomaly_label"] == "Unusual Transaction"
        ratio = score / threshold if threshold > 0 else 0.0
        severity: Literal["low", "medium", "high"] = "high" if ratio >= 2 else "medium" if ratio >= 1.25 else "low"
        review = reviews.get(tx_id)
        if review is None:
            review = FinancialAnomalyReview(
                user_id=user.id,
                transaction_id=int(tx_id),
                review_status="new",
            )
            db.add(review)
            reviews[tx_id] = review
        previous_updated_at = review.updated_at
        reasons = [str(prediction["anomaly_explanation"])] if flagged else []
        review.flagged = flagged
        review.score = score
        review.threshold = threshold
        review.severity = severity
        review.reasons = reasons
        review.detected_at = detected_at
        # Re-running detection should not rewrite the timestamp of the user's review.
        if previous_updated_at is not None:
            review.updated_at = previous_updated_at
        history = []
        if review.review_status != "new":
            history = [{"at": review.updated_at.isoformat(timespec="minutes"), "action": review.review_status, "note": review.note}]
        results.append(
            AnomalyResult(
                id=tx_id, flagged=flagged, score=score, threshold=threshold, severity=severity,
                reasons=reasons,
                reviewStatus=review.review_status, reviewHistory=history,
                detectedAt=detected_at.isoformat(timespec="minutes"), source="model",
            )
        )
    db.commit()
    return AnomalyRunResponse(
        analyzed=len(results), flagged=sum(item.flagged for item in results),
        ranAt=datetime.utcnow().isoformat(timespec="seconds"), source="model", results=results,
    )


@router.patch("/anomalies/{transaction_id}/review", status_code=204)
def update_anomaly_review(
    transaction_id: int,
    payload: AnomalyReviewInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> None:
    transaction = db.scalar(
        select(FinancialTransaction).where(
            FinancialTransaction.id == transaction_id,
            FinancialTransaction.user_id == user.id,
        )
    )
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    row = db.scalar(
        select(FinancialAnomalyReview).where(
            FinancialAnomalyReview.user_id == user.id,
            FinancialAnomalyReview.transaction_id == transaction_id,
        )
    )
    if row is None:
        row = FinancialAnomalyReview(user_id=user.id, transaction_id=transaction_id, review_status=payload.status, note=payload.note)
        db.add(row)
    else:
        row.review_status = payload.status
        row.note = payload.note
    db.commit()


@router.post("/forecast")
def forecast(
    payload: ForecastRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    rows = db.scalars(
        select(FinancialTransaction).where(
            FinancialTransaction.user_id == user.id,
            FinancialTransaction.transaction_type == "expense",
        ).order_by(FinancialTransaction.transaction_date.asc())
    ).all()
    generated = datetime.utcnow().isoformat(timespec="seconds")
    dates = [row.transaction_date.date() for row in rows]
    last_date = max(dates) if dates else None
    window_start = last_date - timedelta(days=55) if last_date else None
    recent_rows = [
        row for row in rows
        if window_start and last_date
        and window_start <= row.transaction_date.date() <= last_date
    ]
    available_days = len({row.transaction_date.date() for row in recent_rows})
    history_days = (last_date - min(dates)).days + 1 if dates and last_date else 0
    is_stale = bool(last_date and last_date < datetime.utcnow().date())
    common = {
        "source": "calculation",
        "forecastMethod": "weekday_baseline",
        "generatedAt": generated,
        "horizonDays": payload.horizonDays,
        "minHistoryDays": MIN_DAYS_NEEDED,
        "history": {"start": min(dates).isoformat() if dates else None, "end": max(dates).isoformat() if dates else None, "days": history_days},
        "daysAvailable": available_days,
        "daysRequired": MIN_DAYS_NEEDED,
        "isStale": is_stale,
        "forecastStartsOn": (last_date + timedelta(days=1)).isoformat() if last_date else None,
        "points": [],
        "featuresUsed": ["same-weekday spending average from up to 8 recent weeks", "historical 10th-90th percentile range"],
    }
    if available_days < MIN_DAYS_NEEDED:
        missing_days = MIN_DAYS_NEEDED - available_days
        return {
            **common,
            "status": "insufficient_data",
            "reason": "INSUFFICIENT_HISTORY",
            "categoryForecasts": [],
            "missingDays": missing_days,
            "explanation": f"Your latest {available_days} days of recorded expense activity do not provide the {MIN_DAYS_NEEDED} distinct days required for a forecast.",
        }

    import pandas as pd

    transaction_frame = pd.DataFrame(
        [
            {"transaction_date": row.transaction_date, "amount": float(row.amount)}
            for row in recent_rows
        ]
    )
    baseline_points = forecast_weekday_baseline(
        transaction_frame,
        max(payload.horizonDays, 30),
    )
    points = baseline_points[:payload.horizonDays]
    last_30_start = last_date - timedelta(days=29)
    category_totals: dict[str, float] = {}
    for row in recent_rows:
        if row.transaction_date.date() >= last_30_start:
            category_totals[row.category] = category_totals.get(row.category, 0.0) + float(row.amount)

    recent_category_total = sum(category_totals.values())
    next_30_total = sum(point["predicted"] for point in baseline_points[:30])
    category_forecasts = [
        {
            "category": category,
            "last30": round(amount, 2),
            "next30": round(next_30_total * amount / recent_category_total, 2) if recent_category_total else 0.0,
        }
        for category, amount in sorted(category_totals.items())
    ]
    return {
        **common,
        "status": "ready",
        "points": points,
        "categoryForecasts": category_forecasts,
        "explanation": (
            "This baseline averages your recent spending for each weekday (up to eight weeks) "
            "and repeats that weekly pattern. The shaded range uses the historical 10th-90th "
            "percentiles; it is an indicative range, not a calibrated confidence interval."
        ),
    }


@router.get("/budget-recommendations")
def budget_recommendations(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    preference = db.get(UserPreferences, user.id)
    profile = preference.profile if preference else {}
    required = ("age", "occupation", "savingsGoal", "financialGoal", "creditScore", "totalDebt")
    missing = [key for key in required if profile.get(key) is None or profile.get(key) == ""]
    latest = db.scalar(
        select(FinancialTransaction.transaction_date)
        .where(FinancialTransaction.user_id == user.id)
        .order_by(FinancialTransaction.transaction_date.desc())
        .limit(1)
    )
    anchor = latest or datetime.utcnow()
    txs = db.scalars(
        select(FinancialTransaction).where(
            FinancialTransaction.user_id == user.id,
            FinancialTransaction.transaction_date >= anchor - timedelta(days=92),
            FinancialTransaction.transaction_date <= anchor,
        )
    ).all()
    months = 3
    category_totals: dict[str, float] = {}
    for row in txs:
        if row.transaction_type == "expense":
            category_totals[row.category] = category_totals.get(row.category, 0.0) + float(row.amount)
    monthly_category_spend = {category: amount / months for category, amount in category_totals.items()}
    monthly_expenses = sum(monthly_category_spend.values())
    category_names = {
        "Housing": "Rent", "Groceries": "Groceries", "Transportation": "Transport",
        "Dining": "Food", "Shopping": "Shopping", "Healthcare": "Healthcare",
        "Utilities": "Bills", "Entertainment": "Entertainment", "Education": "Other", "Other": "Other",
    }
    stored_budgets = {
        row.category: float(row.monthly_limit)
        for row in db.scalars(select(FinancialBudget).where(FinancialBudget.user_id == user.id)).all()
    }
    profile_income = float(profile.get("monthlyIncome") or 0)
    income_by_month: dict[str, float] = {}
    for row in txs:
        if row.transaction_type == "income":
            key = row.transaction_date.strftime("%Y-%m")
            income_by_month[key] = income_by_month.get(key, 0.0) + float(row.amount)
    recent_income = sorted(income_by_month.items())[-3:]
    estimated_income = sum(amount for _, amount in recent_income) / len(recent_income) if recent_income else 0.0
    monthly_income = profile_income or estimated_income
    if monthly_income <= 0:
        missing.append("monthlyIncome")
    monthly_category_spend = {
        category: amount / months for category, amount in category_totals.items()
    }
    monthly_expenses = sum(monthly_category_spend.values())

    fallback_reason = (
        "PROFILE_INCOMPLETE" if missing
        else "MODEL_UNAVAILABLE" if not BUDGET_MODEL_PATH.is_file()
        else None
    )
    if fallback_reason:
        if monthly_income <= 0:
            return {
                "recommendations": [],
                "generatedAt": datetime.utcnow().isoformat(timespec="seconds"),
                "source": "rule_based_50_30_20",
                "reason": "PROFILE_INCOMPLETE",
                "missingFields": missing,
                "monthlyIncome": {"value": None, "source": None},
            }
        essential = {"Housing", "Groceries", "Transportation", "Healthcare", "Utilities", "Education"}
        essential_spend = sum(monthly_category_spend.get(category, 0.0) for category in essential)
        discretionary_spend = sum(value for category, value in monthly_category_spend.items() if category not in essential)
        recommendations = []
        for category in category_names:
            actual = monthly_category_spend.get(category, 0.0)
            pool = monthly_income * (0.5 if category in essential else 0.3)
            group_spend = essential_spend if category in essential else discretionary_spend
            proposed = min(actual, pool * actual / group_spend) if group_spend else 0.0
            recommendations.append({
                "category": category,
                "actual": round(actual, 2),
                "current": stored_budgets.get(category, 0.0),
                "recommended": round(proposed, 2),
                "explanation": (
                    "Rule-based estimate from your own three-month average and a 50/30/20 "
                    "income framework; this is not model output."
                ),
            })
        return {
            "recommendations": recommendations,
            "generatedAt": datetime.utcnow().isoformat(timespec="seconds"),
            "source": "rule_based_50_30_20",
            "reason": fallback_reason,
            "missingFields": missing,
            "monthlyIncome": {"value": monthly_income or None, "source": "profile" if profile_income else "estimated_from_transactions" if estimated_income else None},
        }

    try:
        monthly_savings_goal = float(profile["savingsGoal"])
        if not isinstance(profile["occupation"], str) or not isinstance(profile["financialGoal"], str):
            raise ValueError
        age = int(profile["age"])
        credit_score = int(profile["creditScore"])
        total_debt = float(profile["totalDebt"])
        if not 18 <= age <= 120 or credit_score < 0 or total_debt < 0 or monthly_savings_goal < 0:
            raise ValueError
        model = _load_budget_model(str(BUDGET_MODEL_PATH.resolve()))
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail="Budget recommendation model artifact is unavailable") from None
    except Exception:
        raise HTTPException(status_code=422, detail="Financial profile values are invalid") from None
    import pandas as pd

    recommended = []
    occupation = profile["occupation"].strip()
    for category, model_category in category_names.items():
        actual = monthly_category_spend.get(category, 0.0)
        ratio = actual / monthly_income
        features = pd.DataFrame([{
            "monthly_category_spending": actual,
            "income_for_budget": monthly_income,
            "percentage_of_income": ratio * 100,
            "percentage_of_expenses": actual / monthly_expenses * 100 if monthly_expenses else 0,
            "category_spending_ratio": ratio,
            "age": age,
            "occupation": occupation,
            "savings_goal": monthly_savings_goal,
            "financial_goal": profile["financialGoal"],
            "credit_score": credit_score,
            "total_debt": total_debt,
            "debt_to_income_ratio": total_debt / (monthly_income * 12),
            "expense_to_income_ratio": monthly_expenses / monthly_income,
            "category": model_category,
        }])
        try:
            proposed = max(0.0, float(model.predict(features)[0]))
        except Exception:
            raise HTTPException(status_code=503, detail="Budget model could not process the saved profile and transaction data") from None
        recommended.append({
            "category": category,
            "actual": round(actual, 2),
            "current": stored_budgets.get(category, 0.0),
            "recommended": round(proposed, 2),
            "explanation": f"Model estimate uses your three-month average spending of {actual:.2f}, monthly income, saved profile inputs, and the model's training-time category features.",
        })
    return {
        "recommendations": recommended,
        "generatedAt": datetime.utcnow().isoformat(timespec="seconds"),
        "source": "model",
        "reason": None,
        "missingFields": [],
        "monthlyIncome": {"value": monthly_income, "source": "profile" if profile_income else "estimated_from_transactions"},
    }

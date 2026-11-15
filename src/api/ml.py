import json
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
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


@router.get("/anomalies", response_model=list[AnomalyResult])
def list_anomaly_results(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[AnomalyResult]:
    rows = db.scalars(
        select(FinancialAnomalyReview)
        .join(FinancialTransaction, FinancialTransaction.id == FinancialAnomalyReview.transaction_id)
        .where(FinancialAnomalyReview.user_id == user.id, FinancialTransaction.user_id == user.id)
        .order_by(FinancialAnomalyReview.detected_at.desc().nullslast())
    ).all()
    return [
        AnomalyResult(
            id=str(row.transaction_id), flagged=row.flagged, score=row.score, threshold=row.threshold,
            severity=row.severity or "low", reasons=row.reasons or [], reviewStatus=row.review_status,
            reviewHistory=([{"at": row.updated_at.isoformat(timespec="minutes"), "action": row.review_status, "note": row.note}]
                           if row.review_status != "new" else []),
            detectedAt=(row.detected_at or row.updated_at).isoformat(timespec="minutes"), source="model",
        )
        for row in rows if row.flagged is not None and row.score is not None and row.threshold is not None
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
    history_days = (max(dates) - min(dates)).days + 1 if dates else 0
    common = {
        "source": "calculation",
        "forecastMethod": "weekday_baseline",
        "generatedAt": generated,
        "horizonDays": payload.horizonDays,
        "minHistoryDays": MIN_DAYS_NEEDED,
        "history": {"start": min(dates).isoformat() if dates else None, "end": max(dates).isoformat() if dates else None, "days": history_days},
        "points": [],
        "featuresUsed": ["same-weekday spending average from up to 8 recent weeks", "historical 10th-90th percentile range"],
    }
    if history_days < MIN_DAYS_NEEDED:
        missing_days = MIN_DAYS_NEEDED - history_days
        return {
            **common,
            "status": "insufficient_data",
            "categoryForecasts": [],
            "missingDays": missing_days,
            "explanation": f"Add {missing_days} more calendar day(s) of expense history. Forecasts require at least {MIN_DAYS_NEEDED} days.",
        }

    import pandas as pd

    transaction_frame = pd.DataFrame(
        [
            {"transaction_date": row.transaction_date, "amount": float(row.amount)}
            for row in rows
        ]
    )
    baseline_points = forecast_weekday_baseline(
        transaction_frame,
        max(payload.horizonDays, 30),
    )
    points = baseline_points[:payload.horizonDays]
    last_30_start = max(dates) - timedelta(days=29)
    category_totals: dict[str, float] = {}
    for row in rows:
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
    if not BUDGET_MODEL_PATH.is_file():
        raise HTTPException(status_code=503, detail="Budget recommendation model artifact is unavailable")
    preference = db.get(UserPreferences, user.id)
    profile = preference.profile if preference else {}
    required = ("age", "occupation", "savingsGoal", "financialGoal", "creditScore", "totalDebt")
    missing = [key for key in required if profile.get(key) is None or profile.get(key) == ""]
    if missing:
        raise HTTPException(status_code=422, detail=f"Complete these profile fields before requesting model recommendations: {', '.join(missing)}")
    txs = db.scalars(
        select(FinancialTransaction).where(
            FinancialTransaction.user_id == user.id,
            FinancialTransaction.transaction_date >= datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=92),
        )
    ).all()
    months = 3
    category_totals: dict[str, float] = {}
    for row in txs:
        if row.transaction_type == "expense":
            category_totals[row.category] = category_totals.get(row.category, 0.0) + float(row.amount)
    monthly_category_spend = {category: amount / months for category, amount in category_totals.items()}
    monthly_expenses = sum(monthly_category_spend.values())
    monthly_income = float(profile.get("monthlyIncome") or 0)
    if monthly_income <= 0:
        income_total = sum(float(row.amount) for row in txs if row.transaction_type == "income")
        monthly_income = income_total / months
    if monthly_income <= 0:
        raise HTTPException(status_code=422, detail="Set monthly income or add income transactions before requesting recommendations")
    monthly_savings_goal = float(profile["savingsGoal"])
    if not isinstance(profile["occupation"], str) or not isinstance(profile["financialGoal"], str):
        raise HTTPException(status_code=422, detail="Occupation and financial goal must be text")
    try:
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

    category_names = {
        "Housing": "Rent", "Groceries": "Groceries", "Transportation": "Transport",
        "Dining": "Food", "Shopping": "Shopping", "Healthcare": "Healthcare",
        "Utilities": "Bills", "Entertainment": "Entertainment", "Education": "Other", "Other": "Other",
    }
    stored_budgets = {
        row.category: float(row.monthly_limit)
        for row in db.scalars(select(FinancialBudget).where(FinancialBudget.user_id == user.id)).all()
    }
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
    return {"recommendations": recommended, "generatedAt": datetime.utcnow().isoformat(timespec="seconds"), "source": "model"}

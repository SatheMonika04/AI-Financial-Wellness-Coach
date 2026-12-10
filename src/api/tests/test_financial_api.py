from datetime import date, datetime, timedelta

import pandas as pd
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.middleware.sessions import SessionMiddleware

from src.services.period import resolve_period
from src.api.auth import COOKIE_NAME, get_db, router as auth_router
from src.api.analytics import insights_router, router as analytics_router
from src.api.origin import AuthOriginMiddleware
from src.api.planning import router as planning_router
from src.api import ml as ml_api
from src.api.wellness import router as wellness_router
from src.api.transactions import router as financial_router
from src.database.financial_models import (
    FinancialAnomalyReview,
    FinancialBudget,
    FinancialTransaction,
    SavingsGoal,
    UserPreferences,
)
from src.database.models import Base


def make_financial_client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_db():
        db = sessions()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.add_middleware(
        SessionMiddleware,
        secret_key="test-only-secret-which-is-long-enough",
        session_cookie=COOKIE_NAME,
    )
    app.add_middleware(
        AuthOriginMiddleware,
        allowed_origins={"http://localhost:5173"},
        session_cookie=COOKIE_NAME,
    )
    app.include_router(auth_router)
    app.include_router(financial_router)
    app.include_router(analytics_router)
    app.include_router(insights_router)
    app.include_router(planning_router)
    app.include_router(ml_api.router)
    app.include_router(wellness_router)
    app.dependency_overrides[get_db] = override_db
    return TestClient(app), sessions, engine


def register_and_login(client: TestClient, email: str):
    origin = {"Origin": "http://localhost:5173"}
    payload = {"name": "Test User", "email": email, "password": "password-123"}
    assert client.post("/api/auth/signup", json=payload, headers=origin).status_code == 201
    assert client.post(
        "/api/auth/login",
        json={"email": email, "password": payload["password"]},
        headers=origin,
    ).status_code == 200
    return origin


def test_transaction_import_list_and_dashboard_are_user_scoped():
    client, sessions, engine = make_financial_client()
    origin = register_and_login(client, "first@example.com")
    assert client.get("/api/transactions").status_code == 200

    payload = {
        "rows": [
            {
                "key": "row-1",
                "date": "2026-10-01T12:00:00",
                "merchant": "Market",
                "description": "Grocery purchase",
                "amount": "125.50",
                "type": "expense",
                "category": "Groceries",
            },
            {
                "key": "row-2",
                "date": "2026-10-02T12:00:00",
                "merchant": "Employer",
                "description": "Salary",
                "amount": "1000.00",
                "type": "income",
                "category": "Income",
            },
        ]
    }
    imported = client.post("/api/transactions/import", json=payload, headers=origin)
    assert imported.status_code == 200
    assert imported.json()["importedRows"] == 2
    assert client.post("/api/transactions/import", json=payload, headers=origin).json()[
        "duplicateRowsSkipped"
    ] == 2

    summary = client.get("/api/dashboard/summary").json()
    assert summary["income"] == 1000
    assert summary["expenses"] == 125.5
    assert summary["netCashFlow"] == 874.5
    assert summary["transactionCount"] == 2

    with sessions() as db:
        transaction_id = db.query(FinancialTransaction).first().id

    register_and_login(client, "second@example.com")
    assert client.get("/api/transactions").json()["total"] == 0
    # Foreign transaction IDs are reported as not found, preventing ownership disclosure.
    assert client.get(f"/api/transactions/{transaction_id}").status_code == 404
    engine.dispose()


def test_statement_upload_requires_authentication_and_import_reports_invalid_rows():
    client, _, engine = make_financial_client()
    file = {"file": ("statement.csv", b"Date,Description,Amount\n2026-10-01,Coffee,4.50\n", "text/csv")}
    assert client.post("/api/statements/upload", files=file).status_code == 401

    origin = register_and_login(client, "upload@example.com")
    response = client.post("/api/statements/upload", files=file, headers=origin)
    assert response.status_code == 200
    assert response.json()["rows"] == [["2026-10-01", "Coffee", "4.50"]]

    imported = client.post(
        "/api/transactions/import",
        json={"rows": [{"date": "not-a-date", "amount": -1}]},
        headers=origin,
    )
    assert imported.status_code == 200
    assert imported.json()["invalidRows"] == 1
    assert imported.json()["importedRows"] == 0
    engine.dispose()


def test_budget_goal_and_preferences_are_persistent_and_user_scoped():
    client, sessions, engine = make_financial_client()
    origin = register_and_login(client, "planner@example.com")
    budget = client.put(
        "/api/budgets/Groceries", json={"monthlyLimit": 5000}, headers=origin
    )
    assert budget.status_code == 200
    assert budget.json()["monthlyLimit"] == 5000
    assert client.get("/api/budgets").json()[0]["category"] == "Groceries"

    goal = client.post(
        "/api/goals",
        json={
            "name": "Emergency savings",
            "type": "emergency",
            "targetAmount": 20000,
            "currentAmount": 2000,
            "targetDate": "2030-01-01",
            "completed": False,
        },
        headers=origin,
    )
    assert goal.status_code == 201
    goal_id = goal.json()["id"]
    assert client.get("/api/goals").json()[0]["id"] == goal_id
    assert client.patch(
        f"/api/goals/{goal_id}",
        json={**goal.json(), "currentAmount": 20000, "completed": True},
        headers=origin,
    ).status_code == 200

    prefs = client.put(
        "/api/preferences",
        json={
            "profile": {"name": "Planner", "email": "planner@example.com", "monthlyIncome": 50000, "city": "Pune"},
            "settings": {
                "currency": "INR", "theme": "dark",
                "notifications": {"anomalyAlerts": True, "budgetAlerts": False, "weeklySummary": False, "goalReminders": False},
                "privacy": {"persistLocally": False, "shareAnonymized": False},
                "financial": {"monthStartDay": 1, "lowConfidenceThreshold": 0.7},
            },
        },
        headers=origin,
    )
    assert prefs.status_code == 200
    assert client.get("/api/preferences").json()["profile"]["monthlyIncome"] == 50000

    register_and_login(client, "other-planner@example.com")
    assert client.get("/api/budgets").json() == []
    assert client.get("/api/goals").json() == []
    assert client.get("/api/preferences").json()["profile"]["monthlyIncome"] == 0
    assert client.patch(
        f"/api/goals/{goal_id}",
        json={**goal.json(), "currentAmount": 20000, "completed": True},
        headers={"Origin": "http://localhost:5173"},
    ).status_code == 404
    assert client.delete(
        "/api/budgets/Groceries", headers={"Origin": "http://localhost:5173"}
    ).status_code == 404

    with sessions() as db:
        assert db.query(FinancialBudget).count() == 1
        assert db.query(SavingsGoal).count() == 1
        assert db.query(UserPreferences).count() == 1
    engine.dispose()


def test_categorization_model_inference_and_missing_artifact(monkeypatch, tmp_path):
    client, _, engine = make_financial_client()
    origin = register_and_login(client, "categorize@example.com")
    response = client.post(
        "/api/ml/categorize",
        json={"items": [{"description": "restaurant dinner", "amount": 87.45, "type": "expense"}]},
        headers=origin,
    )
    assert response.status_code == 200
    prediction = response.json()[0]
    assert prediction["predictedCategory"] in {
        "Bills", "Education", "Entertainment", "Food", "Fuel", "Groceries",
        "Healthcare", "Insurance", "Investment", "Miscellaneous", "Other",
        "Personal Transfer", "Rent", "Salary", "Shopping", "Subscription", "Travel",
    }
    assert 0 <= prediction["confidence"] <= 1

    model_categories = [
        "Bills", "Education", "Entertainment", "Food", "Fuel", "Groceries",
        "Healthcare", "Insurance", "Investment", "Miscellaneous", "Other",
        "Personal Transfer", "Rent", "Salary", "Shopping", "Subscription", "Travel",
    ]
    monkeypatch.setattr(
        ml_api,
        "categorize_dataframe",
        lambda data, model_path: pd.DataFrame({
            "predicted_category": model_categories,
            "category_confidence": [0.97] * len(model_categories),
        }),
    )
    all_categories = client.post(
        "/api/ml/categorize",
        json={
            "items": [
                {
                    "description": category,
                    "amount": 35,
                    "type": "income" if category == "Salary" else "expense",
                }
                for category in model_categories
            ]
        },
        headers=origin,
    )
    assert all_categories.status_code == 200
    assert [item["predictedCategory"] for item in all_categories.json()] == model_categories

    monkeypatch.setattr(ml_api, "MODEL_PATH", tmp_path / "missing-model.pkl")
    unavailable = client.post(
        "/api/ml/categorize",
        json={"items": [{"description": "dinner", "amount": 20, "type": "expense"}]},
        headers=origin,
    )
    assert unavailable.status_code == 503
    engine.dispose()


def test_anomaly_model_results_and_reviews_are_user_scoped(monkeypatch, tmp_path):
    client, sessions, engine = make_financial_client()
    origin = register_and_login(client, "anomaly@example.com")
    imported = client.post(
        "/api/transactions/import",
        json={"rows": [{
            "key": "test", "date": "2026-10-01T23:10:00", "merchant": "First Shop",
            "description": "Late purchase", "amount": "2500", "type": "expense",
            "category": "Shopping",
        }]},
        headers=origin,
    )
    transaction_id = imported.json()["transactions"][0]["id"]
    result = client.post(
        "/api/ml/anomalies",
        json={"transaction_ids": [transaction_id]},
        headers=origin,
    )
    assert result.status_code == 200, result.text
    assert result.json()["analyzed"] == 1
    assert result.json()["results"][0]["source"] == "model"
    reviewed = client.patch(
        f"/api/ml/anomalies/{transaction_id}/review",
        json={"status": "reviewed", "note": "Checked against receipt"},
        headers=origin,
    )
    assert reviewed.status_code == 204
    result = client.post(
        "/api/ml/anomalies", json={"transaction_ids": [transaction_id]}, headers=origin
    )
    assert result.json()["results"][0]["reviewStatus"] == "reviewed"
    with sessions() as db:
        saved = db.query(FinancialAnomalyReview).one()
        assert saved.transaction_id == int(transaction_id)
        assert saved.flagged is not None
        assert saved.score is not None
        assert saved.threshold is not None
        assert saved.detected_at is not None
        assert saved.reasons is not None

    second_origin = register_and_login(client, "anomaly-other@example.com")
    assert client.patch(
        f"/api/ml/anomalies/{transaction_id}/review",
        json={"status": "dismissed"},
        headers=second_origin,
    ).status_code == 404
    register_and_login(client, "anomaly@example.com")
    monkeypatch.setattr(ml_api, "ANOMALY_ARTIFACT_DIR", tmp_path / "missing")
    unavailable = client.post(
        "/api/ml/anomalies", json={"transaction_ids": [transaction_id]}, headers=origin
    )
    assert unavailable.status_code == 503
    engine.dispose()


def test_wellness_does_not_score_unknown_spending_as_zero():
    client, _, engine = make_financial_client()
    origin = register_and_login(client, "wellness@example.com")
    result = client.get("/api/wellness/score")
    assert result.status_code == 200
    assert result.json()["overall"] is None
    assert result.json()["level"] == "Insufficient data"

    client.put(
        "/api/preferences",
        json={
            "profile": {"name": "Wellness", "email": "wellness@example.com", "monthlyIncome": 50000},
            "settings": {
                "currency": "INR", "theme": "light",
                "notifications": {}, "privacy": {}, "financial": {},
            },
        },
        headers=origin,
    )
    result = client.get("/api/wellness/score")
    assert result.status_code == 200
    data = result.json()
    assert data["overall"] is None
    assert data["meta"]["reason"] == "NO_DATA_AT_ALL"
    assert "savings" in data["excludedComponents"]
    engine.dispose()


def test_budget_recommendation_requires_real_profile_inputs_and_runs_saved_model():
    client, _, engine = make_financial_client()
    origin = register_and_login(client, "budget-model@example.com")
    incomplete = client.get("/api/ml/budget-recommendations")
    assert incomplete.status_code == 200
    assert incomplete.json()["reason"] == "PROFILE_INCOMPLETE"
    assert "monthlyIncome" in incomplete.json()["missingFields"]
    assert incomplete.json()["recommendations"] == []
    client.put(
        "/api/preferences",
        json={
            "profile": {
                "name": "Budget User", "email": "budget-model@example.com", "monthlyIncome": 65000,
                "age": 35, "occupation": "Teacher", "savingsGoal": 10000,
                "financialGoal": "Emergency savings", "creditScore": 720, "totalDebt": 0,
            },
            "settings": {
                "currency": "INR", "theme": "light",
                "notifications": {}, "privacy": {}, "financial": {},
            },
        },
        headers=origin,
    )
    response = client.get("/api/ml/budget-recommendations")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["source"] == "model"
    assert len(result["recommendations"]) == 10
    assert all(item["recommended"] >= 0 for item in result["recommendations"])
    engine.dispose()


def test_forecast_uses_labeled_weekday_baseline_for_future_dates():
    client, _, engine = make_financial_client()
    origin = register_and_login(client, "forecast@example.com")
    start = date(2026, 9, 1)
    imported = client.post(
        "/api/transactions/import",
        json={"rows": [
            {
                "key": f"day-{offset}",
                "date": f"{start + timedelta(days=offset)}T12:00:00",
                "merchant": "Shop",
                "description": f"Daily spending {offset}",
                "amount": (start + timedelta(days=offset)).weekday() * 100 + 100,
                "type": "expense",
                "category": "Shopping",
            }
            for offset in range(35)
        ]},
        headers=origin,
    )
    assert imported.json()["importedRows"] == 35
    response = client.post("/api/ml/forecast", json={"horizonDays": 30}, headers=origin)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "ready"
    assert result["source"] == "calculation"
    assert result["forecastMethod"] == "weekday_baseline"
    assert len(result["points"]) == 30
    first_forecast_date = start + timedelta(days=35)
    assert result["points"][0]["date"] == first_forecast_date.isoformat()
    assert result["points"][0]["predicted"] == (first_forecast_date.weekday() + 1) * 100
    assert all(point["lower"] <= point["predicted"] <= point["upper"] for point in result["points"])
    assert result["categoryForecasts"][0]["category"] == "Shopping"
    engine.dispose()


def test_forecast_reports_missing_history_days():
    client, _, engine = make_financial_client()
    origin = register_and_login(client, "forecast-short@example.com")
    start = date(2026, 10, 1)
    imported = client.post(
        "/api/transactions/import",
        json={"rows": [
            {
                "key": f"short-{offset}",
                "date": f"{start + timedelta(days=offset)}T12:00:00",
                "merchant": "Shop",
                "description": f"Short history spending {offset}",
                "amount": 100,
                "type": "expense",
                "category": "Shopping",
            }
            for offset in range(10)
        ]},
        headers=origin,
    )
    assert imported.json()["importedRows"] == 10
    response = client.post("/api/ml/forecast", json={"horizonDays": 30}, headers=origin)
    assert response.status_code == 200
    assert response.json()["status"] == "insufficient_data"
    assert response.json()["missingDays"] == 20
    assert response.json()["points"] == []
    engine.dispose()


def test_analytics_reconciles_twelve_month_aggregates_and_keeps_types_separate():
    client, sessions, engine = make_financial_client()
    origin = register_and_login(client, "analytics-reconcile@example.com")
    start = date(2025, 11, 16)
    rows = []
    for index in range(600):
        tx_date = start + timedelta(days=index % 364)
        income = index % 2 == 0
        rows.append({
            "key": f"reconcile-{index}",
            "date": f"{tx_date.isoformat()}T12:00:00",
            "merchant": "Employer" if income else "Market",
            "description": f"Reconciliation row {index}",
            "amount": str((index % 17 + 1) * 100),
            "type": "income" if income else "expense",
            "category": "Income" if income else ("Groceries" if index % 4 else "Dining"),
        })
    imported = client.post("/api/transactions/import", json={"rows": rows}, headers=origin)
    assert imported.status_code == 200, imported.text
    assert imported.json()["importedRows"] == 600

    monthly_response = client.get("/api/analytics/monthly?months=12")
    assert monthly_response.status_code == 200, monthly_response.text
    monthly = monthly_response.json()
    assert len(monthly["items"]) == 12
    assert all(monthly["items"][index]["month"] < monthly["items"][index + 1]["month"] for index in range(11))
    kpis = client.get("/api/analytics/kpis?period=12m").json()
    categories = client.get("/api/analytics/categories?period=12m").json()

    with sessions() as db:
        transactions = db.query(FinancialTransaction).all()
        monthly_start = date.fromisoformat(monthly["items"][0]["month"] + "-01")
        monthly_end = date.fromisoformat(monthly["items"][-1]["month"] + "-01")
        next_month = (monthly_end.replace(day=28) + timedelta(days=4)).replace(day=1)
        expected_income = sum(
            float(row.amount) for row in transactions
            if row.transaction_type == "income" and monthly_start <= row.transaction_date.date() < next_month
        )
        expected_expenses = sum(
            float(row.amount) for row in transactions
            if row.transaction_type == "expense" and monthly_start <= row.transaction_date.date() < next_month
        )
    assert abs(sum(item["income"] for item in monthly["items"]) - expected_income) < 0.01
    assert abs(sum(item["expenses"] for item in monthly["items"]) - expected_expenses) < 0.01
    assert abs(kpis["metrics"]["income"]["value"] - expected_income) < 0.01
    assert abs(kpis["metrics"]["expenses"]["value"] - expected_expenses) < 0.01
    assert abs(sum(item["percent"] for item in categories["items"]) - 100) < 0.01
    assert all(item["category"] != "Income" for item in categories["items"])
    engine.dispose()


def test_period_resolver_anchors_empty_current_month_to_latest_transaction():
    client, sessions, engine = make_financial_client()
    origin = register_and_login(client, "stale-period@example.com")
    response = client.post(
        "/api/transactions/import",
        json={"rows": [{
            "key": "stale-row",
            "date": "2026-08-29T12:00:00",
            "merchant": "Market",
            "description": "Historical purchase",
            "amount": "125.00",
            "type": "expense",
            "category": "Groceries",
        }]},
        headers=origin,
    )
    assert response.status_code == 200
    with sessions() as db:
        from src.database.models import User

        user = db.query(User).filter(User.email == "stale-period@example.com").one()
        resolved = resolve_period(db, user.id, "this_month", today=date(2026, 11, 15))
    assert resolved.start == date(2026, 8, 1)
    assert resolved.end == date(2026, 8, 31)
    assert resolved.is_stale is True
    assert resolved.anchored_to == date(2026, 8, 29)
    assert resolved.metadata()["reason"] is None
    engine.dispose()


def test_analytics_overview_and_budget_details_use_saved_transactions():
    client, _, engine = make_financial_client()
    origin = register_and_login(client, "overview-details@example.com")
    today = date.today()
    imported = client.post(
        "/api/transactions/import",
        json={"rows": [
            {
                "key": "overview-income",
                "date": f"{today.isoformat()}T09:00:00",
                "merchant": "Employer",
                "description": "Salary",
                "amount": "50000",
                "type": "income",
                "category": "Income",
            },
            {
                "key": "overview-expense",
                "date": f"{today.isoformat()}T12:00:00",
                "merchant": "Market",
                "description": "Groceries",
                "amount": "1250",
                "type": "expense",
                "category": "Groceries",
            },
        ]},
        headers=origin,
    )
    assert imported.status_code == 200, imported.text

    overview_response = client.get("/api/analytics/overview?period=this_month")
    assert overview_response.status_code == 200, overview_response.text
    overview = overview_response.json()
    assert overview["kpis"]["metrics"]["expenses"]["value"] == 1250
    assert overview["recentTransactions"][0]["merchant"] == "Market"
    assert overview["meta"]["hasData"] is True
    assert isinstance(overview["insights"], list)

    saved_budget = client.put(
        "/api/budgets/Groceries", json={"monthlyLimit": 2000}, headers=origin
    )
    assert saved_budget.status_code == 200, saved_budget.text
    details_response = client.get("/api/budgets?details=true")
    assert details_response.status_code == 200, details_response.text
    details = details_response.json()
    groceries = next(item for item in details["items"] if item["category"] == "Groceries")
    assert groceries["spent"] == 1250
    assert groceries["monthlyLimit"] == 2000
    assert details["monthlyIncome"]["value"] == 50000
    assert details["monthlyIncome"]["source"] == "estimated_from_transactions"
    three_month_overview = client.get("/api/analytics/overview?period=3m").json()
    groceries = next(
        item for item in three_month_overview["budgetHealth"]["categories"]
        if item["category"] == "Groceries"
    )
    assert groceries["limit"] == 6000
    assert three_month_overview["budgetHealth"]["totalBudget"] == 6000
    engine.dispose()


def test_empty_user_analytics_overview_has_explicit_no_data_state():
    client, _, engine = make_financial_client()
    register_and_login(client, "empty-overview@example.com")

    response = client.get("/api/analytics/overview")
    assert response.status_code == 200, response.text
    overview = response.json()
    assert overview["meta"]["hasData"] is False
    assert overview["recentTransactions"] == []
    assert overview["insights"] == []
    assert overview["forecastPreview"]["status"] == "insufficient_data"
    engine.dispose()

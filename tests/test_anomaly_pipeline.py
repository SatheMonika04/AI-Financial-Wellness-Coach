import pandas as pd

from src.anomaly.pipeline import _high_spend_outliers


def test_anomaly_candidates_are_only_high_spend_expenses():
    features = pd.DataFrame({
        "transaction_type": ["Debit", "Expense", "Credit", "Debit"],
        "amount": [500.0, 2500.0, 50000.0, 600.0],
        "merchant_median_hist": [400.0, 1000.0, 1000.0, 500.0],
        "category_median_hist": [500.0, 1500.0, 1000.0, 500.0],
    })

    assert _high_spend_outliers(features).tolist() == [False, True, False, False]

"""Synthetic smoke test for the bank statement processing pipeline."""

import src.pdf_processing.pipeline as pipeline


def test_synthetic_statement_is_processed(monkeypatch, tmp_path):
    monkeypatch.setattr(
        pipeline,
        "validate_pdf",
        lambda _path: {
            "valid": True,
            "is_encrypted": False,
            "is_readable": True,
            "is_pdf": True,
            "has_text": True,
            "page_count": 1,
            "error": None,
        },
    )
    monkeypatch.setattr(
        pipeline,
        "extract_pdf_content",
        lambda _path: [{
            "page_number": 1,
            "text": "01/08/2026 Synthetic grocery purchase DEBIT 24.50",
            "tables": [],
        }],
    )
    output_path = tmp_path / "synthetic_transactions.csv"
    result = pipeline.process_bank_statement(tmp_path / "synthetic.pdf", output_path)

    assert result["success"], result["errors"]
    assert result["pdf_type"] == "TEXT_BASED"
    assert result["transactions_found"] == 1
    assert result["valid_transactions"] == 1
    assert output_path.exists()

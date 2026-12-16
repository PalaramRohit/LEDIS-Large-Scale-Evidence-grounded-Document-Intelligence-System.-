"""Contract validation, source preservation and lightweight handoff."""

import pytest
from pydantic import ValidationError

from core.models import (
    ChunkRecord,
    DocumentRecord,
    FactRecord,
    PageRecord,
    PipelineResult,
    ProcessingCoverage,
    ProcessingError,
    TableRecord,
)
from core.pipeline import process_documents

SOURCE = dict(collection_id="run", document_id="doc", page_number=1)
FACT = dict(
    fact_id="f1",
    evidence_text="  Amount: 1,200.00 (except renewals)\n",
    raw_value="1,200.00",
    extraction_method="deterministic",
)


@pytest.mark.parametrize(
    "model, fields",
    [
        (PageRecord, dict(status="processed")),
        (TableRecord, dict(table_id="t", rows=[["X", None]], extraction_method="pdfplumber")),
        (FactRecord, FACT),
        (ChunkRecord, dict(chunk_id="c", chunk_index=0, text="Amount")),
    ],
)
def test_source_required_and_one_based(model, fields):
    record = model(**SOURCE, **fields)
    assert model.model_validate_json(record.model_dump_json()) == record
    for key in SOURCE:
        missing = SOURCE.copy()
        del missing[key]
        with pytest.raises(ValidationError):
            model(**missing, **fields)
    for invalid in (0, -1, True, 1.5, "1"):
        with pytest.raises(ValidationError):
            model(**{**SOURCE, "page_number": invalid}, **fields)


def test_evidence_and_optional_context():
    fact = FactRecord(**SOURCE, **FACT)
    assert fact.evidence_text == FACT["evidence_text"]
    assert fact.raw_value == "1,200.00"
    assert fact.verification_status == "unverified"
    assert all(getattr(fact, key) is None for key in (
        "normalized_value", "unit", "metric", "entity", "period", "condition"
    ))
    llm = FactRecord(**SOURCE, **{**FACT, "extraction_method": "llm"},
                     normalized_value="1200.00", condition="except renewals")
    assert llm.normalized_value == "1200.00"
    assert llm.verification_status == "unverified"


@pytest.mark.parametrize("bad", [
    {"raw_value": ""}, {"evidence_text": " \n"}, {"extraction_method": ""},
    {"verification_status": "assumed"}, {"metirc": "typo"},
])
def test_reject_invalid_fact(bad):
    with pytest.raises(ValidationError):
        FactRecord(**SOURCE, **{**FACT, **bad})


def test_document_and_error_scope():
    doc = DocumentRecord(collection_id="run", document_id="doc", source_path="scan.pdf")
    assert doc.page_count is None
    with pytest.raises(ValidationError):
        DocumentRecord(**{**doc.model_dump(), "page_count": -1})
    fields = dict(error_id="e", stage="ocr", message="Timed out")
    assert ProcessingError(**SOURCE, **fields).page_number == 1
    assert ProcessingError(collection_id="run", **fields).document_id is None
    with pytest.raises(ValidationError):
        ProcessingError(collection_id="run", page_number=1, **fields)


def test_coverage_and_result():
    counts = dict(documents_total=2, documents_without_page_count=1,
                  pages_total=1000, pages_processed=998, pages_failed=1)
    coverage = ProcessingCoverage(**counts)
    assert coverage.pages_pending == 1
    result = PipelineResult(collection_id="run", coverage=coverage, error_count=2)
    assert set(result.model_dump()) == {"collection_id", "coverage", "error_count"}
    for bad in ({"pages_failed": 3}, {"pages_total": -1}, {"documents_without_page_count": 2},
                {"documents_without_page_count": 3}):
        with pytest.raises(ValidationError):
            ProcessingCoverage(**{**counts, **bad})


def test_no_fake_processing(tmp_path):
    from core.config import Config
    cfg = Config(database_path=tmp_path / "ledis.sqlite3", upload_dir=tmp_path / "uploads")
    result = process_documents(["scan.pdf"], collection_id="run", config=cfg)
    assert isinstance(result, PipelineResult)
    assert result.collection_id == "run"
    assert result.coverage.documents_total == 0
    assert result.coverage.pages_total == 0
    assert result.error_count == 1

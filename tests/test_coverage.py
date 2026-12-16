"""Targeted tests for processing coverage calculation."""

import pytest

from core.models import DocumentRecord, PageRecord, ProcessingError
from engines.coverage import compute_coverage, summarize_coverage


def _doc(doc_id: str = "d1", page_count: int | None = 3) -> DocumentRecord:
    return DocumentRecord(
        collection_id="c1",
        document_id=doc_id,
        source_path=f"/tmp/{doc_id}.pdf",
        page_count=page_count,
    )


def _page(page_number: int, *, doc_id: str = "d1", status: str = "processed",
          method: str | None = "native") -> PageRecord:
    return PageRecord(
        collection_id="c1",
        document_id=doc_id,
        page_number=page_number,
        status=status,
        text="ok" if status == "processed" else "",
        extraction_method=method,
    )


def _err(error_id: str, *, doc_id: str | None = "d1", page_number: int | None = None,
         stage: str = "ocr") -> ProcessingError:
    return ProcessingError(
        collection_id="c1",
        error_id=error_id,
        document_id=doc_id,
        page_number=page_number,
        stage=stage,
        message="issue",
    )


def test_empty_collection_coverage():
    summary = summarize_coverage([], [], [])
    assert summary.coverage.documents_total == 0
    assert summary.coverage.pages_total == 0
    assert summary.coverage.pages_pending == 0
    assert summary.full_success_rate is None
    assert summary.processed_rate is None
    assert summary.attempted_rate is None


def test_contract_example_full_partial_failed_and_multiple_errors():
    # Contract example: 1 full, 1 partial (2 errors), 1 failed -> 2 processed of 3, 1 full.
    docs = [_doc("d1", 3)]
    pages = [
        _page(1, status="processed", method="native+ocr"),
        _page(2, status="processed", method="native"),
        _page(3, status="failed", method=None),
    ]
    errors = [
        _err("e1", page_number=2, stage="ocr"),
        _err("e2", page_number=2, stage="tables"),
        _err("e3", page_number=3, stage="native"),
        _err("e4", page_number=3, stage="worker"),
        _err("e5", page_number=None, stage="document"),
        _err("e6", page_number=1, stage="fact_preservation"),
    ]
    summary = summarize_coverage(docs, pages, errors)
    assert summary.coverage.pages_total == 3
    assert summary.coverage.pages_processed == 2
    assert summary.coverage.pages_failed == 1
    assert summary.coverage.pages_pending == 0
    assert summary.full_pages == 1
    assert summary.partial_pages == 1
    assert summary.document_errors == 1
    assert summary.full_success_rate == pytest.approx(1 / 3)
    assert summary.processed_rate == pytest.approx(2 / 3)
    assert summary.attempted_rate == pytest.approx(1.0)


def test_partially_processed_documents_and_unknown_page_count():
    docs = [_doc("d1", 4), _doc("d2", None)]
    pages = [_page(1, doc_id="d1"), _page(2, doc_id="d1")]
    cov = compute_coverage(docs, pages)
    assert cov.documents_total == 2
    assert cov.documents_without_page_count == 1
    assert cov.pages_total == 4
    assert cov.pages_processed == 2
    assert cov.pages_pending == 2


def test_duplicate_inputs_do_not_double_count_and_conflicts_raise():
    doc = _doc("d1", 2)
    p1 = _page(1)
    cov = compute_coverage([doc, doc], [p1, p1])
    assert cov.documents_total == 1
    assert cov.pages_total == 2
    assert cov.pages_processed == 1

    with pytest.raises(ValueError, match="Conflicting PageRecord"):
        compute_coverage([doc], [p1, _page(1, status="failed", method=None)])

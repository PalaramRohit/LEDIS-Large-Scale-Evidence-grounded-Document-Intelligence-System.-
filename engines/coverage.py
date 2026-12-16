"""Processing coverage aggregation matching the shared integration contract."""

from __future__ import annotations

from collections.abc import Iterable

from core.models import (
    Contract,
    Count,
    DocumentRecord,
    PageRecord,
    ProcessingCoverage,
    ProcessingError,
)

EXTRACTION_ERROR_STAGES = frozenset({"document", "worker", "native", "tables", "ocr"})


class CoverageSummary(Contract):
    """ProcessingCoverage paired with documented full/partial/rate breakdowns."""

    coverage: ProcessingCoverage
    full_pages: Count
    partial_pages: Count
    document_errors: Count
    full_success_rate: float | None = None
    processed_rate: float | None = None
    attempted_rate: float | None = None


def _dedupe_documents(documents: Iterable[DocumentRecord]) -> dict[tuple[str, str], DocumentRecord]:
    unique: dict[tuple[str, str], DocumentRecord] = {}
    for doc in documents:
        key = (doc.collection_id, doc.document_id)
        prev = unique.get(key)
        if prev is not None:
            if prev != doc:
                raise ValueError(f"Conflicting DocumentRecord for {key}")
            continue
        unique[key] = doc
    return unique


def _dedupe_pages(pages: Iterable[PageRecord]) -> dict[tuple[str, str, int], PageRecord]:
    unique: dict[tuple[str, str, int], PageRecord] = {}
    for page in pages:
        key = (page.collection_id, page.document_id, page.page_number)
        prev = unique.get(key)
        if prev is not None:
            if prev != page:
                raise ValueError(f"Conflicting PageRecord for {key}")
            continue
        unique[key] = page
    return unique


def summarize_coverage(
    documents: Iterable[DocumentRecord],
    pages: Iterable[PageRecord],
    errors: Iterable[ProcessingError] = (),
) -> CoverageSummary:
    """Compute ProcessingCoverage and full/partial/rate metrics without double counting."""
    unique_docs = _dedupe_documents(documents)
    unique_pages = _dedupe_pages(pages)

    documents_total = len(unique_docs)
    documents_without_page_count = sum(1 for d in unique_docs.values() if d.page_count is None)
    pages_total = sum(d.page_count for d in unique_docs.values() if d.page_count is not None)

    error_page_keys: set[tuple[str, str, int]] = set()
    document_error_ids: set[tuple[str, str]] = set()
    for err in errors:
        if err.stage not in EXTRACTION_ERROR_STAGES:
            continue
        if err.page_number is not None and err.document_id is not None:
            error_page_keys.add((err.collection_id, err.document_id, err.page_number))
        elif err.document_id is not None:
            document_error_ids.add((err.collection_id, err.error_id))

    full_pages = 0
    partial_pages = 0
    pages_failed = 0

    for key, page in unique_pages.items():
        if (page.collection_id, page.document_id) not in unique_docs:
            raise ValueError(f"PageRecord references unregistered document {(page.collection_id, page.document_id)}")
        if page.status == "failed":
            pages_failed += 1
        elif key in error_page_keys:
            partial_pages += 1
        else:
            full_pages += 1

    pages_processed = full_pages + partial_pages
    coverage = ProcessingCoverage(
        documents_total=documents_total,
        documents_without_page_count=documents_without_page_count,
        pages_total=pages_total,
        pages_processed=pages_processed,
        pages_failed=pages_failed,
    )

    if pages_total > 0:
        full_success_rate = full_pages / pages_total
        processed_rate = pages_processed / pages_total
        attempted_rate = (pages_processed + pages_failed) / pages_total
    else:
        full_success_rate = None
        processed_rate = None
        attempted_rate = None

    return CoverageSummary(
        coverage=coverage,
        full_pages=full_pages,
        partial_pages=partial_pages,
        document_errors=len(document_error_ids),
        full_success_rate=full_success_rate,
        processed_rate=processed_rate,
        attempted_rate=attempted_rate,
    )


def compute_coverage(
    documents: Iterable[DocumentRecord],
    pages: Iterable[PageRecord],
    errors: Iterable[ProcessingError] = (),
) -> ProcessingCoverage:
    """Compute the shared ProcessingCoverage snapshot for a collection."""
    return summarize_coverage(documents, pages, errors).coverage

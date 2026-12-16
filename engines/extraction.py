"""Ordered, bounded PDF extraction. Only serializable records cross process boundaries."""

import json
import multiprocessing
import sys
from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from time import perf_counter
from uuid import NAMESPACE_URL, uuid5

import pdfplumber
import pymupdf

from core.config import Config
from core.models import Contract, DocumentRecord, PageRecord, ProcessingError, TableRecord
from engines import _PDF_LOCK, ocr


class ExtractionStats(Contract):
    """Disjoint outcomes and overlapping method counts for the returned pages."""

    successful_pages: int
    partial_pages: int
    failed_pages: int
    native_pages: int
    ocr_pages: int
    ocr_failures: int
    blank_pages: int


class ExtractionResult(Contract):
    """A page batch or materialized result with elapsed time in seconds."""

    pages: tuple[PageRecord, ...]
    tables: tuple[TableRecord, ...]
    errors: tuple[ProcessingError, ...]
    duration_seconds: float

    @property
    def partial_pages(self) -> tuple[PageRecord, ...]:
        """Processed pages with at least one stage error, keyed by full citation."""
        affected = {(e.collection_id, e.document_id, e.page_number) for e in self.errors}
        return tuple(
            p for p in self.pages
            if p.status == "processed" and (p.collection_id, p.document_id, p.page_number) in affected
        )

    @property
    def stats(self) -> ExtractionStats:
        """Derive counts from final page outcomes without counting retries twice."""
        failed = sum(p.status == "failed" for p in self.pages)
        partial = len(self.partial_pages)
        return ExtractionStats(
            successful_pages=len(self.pages) - failed - partial,
            partial_pages=partial,
            failed_pages=failed,
            native_pages=sum(p.extraction_method in ("native", "native+ocr") for p in self.pages),
            ocr_pages=sum(p.extraction_method in ("ocr", "native+ocr") for p in self.pages),
            ocr_failures=sum(e.stage == "ocr" for e in self.errors),
            blank_pages=sum(p.extraction_method == "blank" for p in self.pages),
        )


@dataclass(frozen=True)
class _Batch:
    doc: DocumentRecord
    numbers: range  # Original 1-based page numbers.

    def source(self, number: int | None) -> dict:
        return dict(collection_id=self.doc.collection_id, document_id=self.doc.document_id,
                    page_number=number)

    def identifier(self, number: int | None, kind: str) -> str:
        return uuid5(NAMESPACE_URL, json.dumps([self.source(number), kind])).hex

    def error(self, number: int | None, stage: str, exc: Exception) -> ProcessingError:
        return ProcessingError(
            **self.source(number), error_id=self.identifier(number, stage),
            stage=stage, message=f"{type(exc).__name__}: {exc}",
        )

    def failure(self, stage: str, exc: Exception, elapsed: float = 0) -> ExtractionResult:
        return ExtractionResult(
            pages=tuple(PageRecord(**self.source(n), status="failed") for n in self.numbers),
            tables=(), duration_seconds=elapsed,
            errors=tuple(self.error(n, stage, exc) for n in self.numbers or (None,)),
        )


def _read_text(page: pymupdf.Page, batch: _Batch, number: int, config: Config,
               errors: list[ProcessingError]) -> PageRecord:
    native = page.get_text("text")
    method = "native" if native.strip() else "blank"
    text = native
    try:
        if ocr.needs_ocr(page, native, config):
            text = ocr.merge_text(native, ocr.recognize(page, config))
            method = "native+ocr" if native.strip() else "ocr"
    except Exception as exc:
        errors.append(batch.error(number, "ocr", exc))
        if not native.strip():
            method = None
    return PageRecord(**batch.source(number), text=text, extraction_method=method,
                      status="processed" if method else "failed")


def _read_tables(batch: _Batch, errors: list[ProcessingError]) -> list[TableRecord]:
    """Use one pdfminer stream per batch. Release expensive page layouts promptly."""
    tables = []
    remaining = iter(batch.numbers)
    try:
        # Own the stream even when the parser fails during initialization or cleanup.
        with open(batch.doc.source_path, "rb") as stream:
            with pdfplumber.open(stream, pages=list(batch.numbers)) as pdf:
                pages = {page.page_number: page for page in pdf.pages}
                for number in remaining:
                    try:
                        page = pages[number]
                        for index, rows in enumerate(page.extract_tables()):
                            tables.append(TableRecord(
                                **batch.source(number), rows=rows, extraction_method="pdfplumber",
                                table_id=batch.identifier(number, f"table:{index}"),
                            ))
                        page.close()
                    except Exception as exc:
                        errors.append(batch.error(number, "tables", exc))
    except Exception as exc:
        errors.extend(batch.error(n, "tables", exc) for n in remaining)
    return tables


def _run_batch(batch: _Batch, config: Config) -> ExtractionResult:
    """Spawn-safe worker. Open and close both PDF readers locally."""
    start = perf_counter()
    if not batch.numbers:
        return batch.failure("document", ValueError("Missing or zero page count"))
    pages = []
    errors = []
    try:
        with _PDF_LOCK, pymupdf.open(batch.doc.source_path) as pdf:
            if not pdf.is_pdf or pdf.needs_pass or pdf.is_repaired:
                raise ValueError("Invalid, encrypted or damaged stored PDF")
            for number in batch.numbers:
                try:
                    page = pdf.load_page(number - 1)
                    pages.append(_read_text(page, batch, number, config, errors))
                except Exception as exc:
                    pages.append(PageRecord(**batch.source(number), status="failed"))
                    errors.append(batch.error(number, "native", exc))
    except Exception as exc:
        return batch.failure("document", exc, perf_counter() - start)

    tables = _read_tables(batch, errors)
    errors.sort(key=lambda error: error.page_number)
    return ExtractionResult(pages=tuple(pages), tables=tuple(tables), errors=tuple(errors),
                            duration_seconds=perf_counter() - start)


def _batches(documents: Iterable[DocumentRecord], size: int) -> Iterator[_Batch]:
    seen = {}
    for doc in documents:
        key = doc.collection_id, doc.document_id
        if key in seen:
            if seen[key] != doc:
                raise ValueError(f"Conflicting document records for {key}")
            continue
        seen[key] = doc
        if not doc.page_count:
            yield _Batch(doc, range(0))
            continue
        for first in range(1, doc.page_count + 1, size):
            yield _Batch(doc, range(first, min(first + size, doc.page_count + 1)))


def _resolve(batch: _Batch, future: Future) -> ExtractionResult:
    try:
        return future.result()
    except Exception as exc:
        return batch.failure("worker", exc)


def iter_extraction_batches(
    documents: Iterable[DocumentRecord], *, config: Config | None = None,
) -> Iterator[ExtractionResult]:
    """Yield bounded page batches in input order. Close the iterator if stopping early."""
    settings = (config or Config.from_env()).model_copy(update={"openai_api_key": None})
    batches = _batches(documents, settings.extraction_batch_size)
    if not settings.extraction_parallel or settings.max_workers == 1:
        for batch in batches:
            try:
                result = _run_batch(batch, settings)
            except Exception as exc:
                result = batch.failure("worker", exc)
            yield result
        return

    workers = min(settings.max_workers, 61) if sys.platform == "win32" else settings.max_workers
    pending = deque()
    try:
        pool = ProcessPoolExecutor(max_workers=workers,
                                   mp_context=multiprocessing.get_context("spawn"))
    except Exception as exc:
        for batch in batches:
            yield batch.failure("worker", exc)
        return
    try:
        for batch in batches:
            try:
                future = pool.submit(_run_batch, batch, settings)
            except Exception as exc:
                future = Future()
                future.set_exception(exc)
            pending.append((batch, future))
            if len(pending) >= 2 * workers:
                yield _resolve(*pending.popleft())
        while pending:
            yield _resolve(*pending.popleft())
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def extract_documents(
    documents: Iterable[DocumentRecord], *, config: Config | None = None,
) -> ExtractionResult:
    """Materialize all batches for small collections, including wall-clock duration."""
    start = perf_counter()
    pages, tables, errors = [], [], []
    for batch in iter_extraction_batches(documents, config=config):
        pages.extend(batch.pages)
        tables.extend(batch.tables)
        errors.extend(batch.errors)
    return ExtractionResult(pages=tuple(pages), tables=tuple(tables), errors=tuple(errors),
                            duration_seconds=perf_counter() - start)


def extract_page(
    document: DocumentRecord, page_number: int, *, config: Config | None = None,
) -> ExtractionResult:
    """Retry exactly one original page locally without scheduling a pool."""
    if type(page_number) is not int or not 1 <= page_number <= (document.page_count or 0):
        raise ValueError("Expected a 1-based page number within the document")
    return _run_batch(_Batch(document, range(page_number, page_number + 1)),
                      config or Config.from_env())

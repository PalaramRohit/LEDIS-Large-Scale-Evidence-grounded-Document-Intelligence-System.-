"""Synchronous pipeline coordinator connecting ingestion, extraction, facts, chunks and SQLite."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from contextlib import closing
import hashlib
from pathlib import Path

from core.config import Config
from core.models import (
    ChunkRecord,
    FactRecord,
    PipelineResult,
    ProcessingError,
    TableRecord,
)
from engines.chunking import chunk_pages
from engines.coverage import EXTRACTION_ERROR_STAGES
from engines.extraction import ExtractionResult, extract_page, iter_extraction_batches
from engines.fact_preservation import extract_facts
from engines.ingestion import ingest_documents, recover_documents
from repository.database import _connect
from repository.sqlite import PageBundle, SqliteRepository


def _collection_exists(db_path: Path, upload_dir: Path, collection_id: str) -> bool:
    digest = hashlib.sha256(collection_id.encode("utf-8")).hexdigest()
    if (upload_dir / digest).exists():
        return True
    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            "SELECT 1 FROM collections WHERE collection_id = ?",
            (collection_id,),
        ).fetchone()
        return row is not None


def _persist_batch(
    repo: SqliteRepository,
    batch: ExtractionResult,
    cfg: Config,
) -> None:
    fact_result = extract_facts(batch.pages, batch.tables, config=cfg)
    chunk_result = chunk_pages(batch.pages, config=cfg)

    tables_by_page: dict[tuple[str, str, int], list[TableRecord]] = defaultdict(list)
    for table in batch.tables:
        tables_by_page[(table.collection_id, table.document_id, table.page_number)].append(table)

    facts_by_page: dict[tuple[str, str, int], list[FactRecord]] = defaultdict(list)
    for fact in fact_result.facts:
        facts_by_page[(fact.collection_id, fact.document_id, fact.page_number)].append(fact)

    chunks_by_page: dict[tuple[str, str, int], list[ChunkRecord]] = defaultdict(list)
    for chunk in chunk_result.chunks:
        chunks_by_page[(chunk.collection_id, chunk.document_id, chunk.page_number)].append(chunk)

    page_keys = {(p.collection_id, p.document_id, p.page_number) for p in batch.pages}
    errors_by_page: dict[tuple[str, str, int], list[ProcessingError]] = defaultdict(list)
    extra_errors: list[ProcessingError] = []
    for err in (*batch.errors, *fact_result.errors):
        if err.page_number is not None and err.document_id is not None:
            pkey = (err.collection_id, err.document_id, err.page_number)
            if pkey in page_keys:
                errors_by_page[pkey].append(err)
                continue
        extra_errors.append(err)

    bundles = [
        PageBundle(
            page=page,
            tables=tuple(tables_by_page[(page.collection_id, page.document_id, page.page_number)]),
            facts=tuple(facts_by_page[(page.collection_id, page.document_id, page.page_number)]),
            chunks=tuple(chunks_by_page[(page.collection_id, page.document_id, page.page_number)]),
            errors=tuple(errors_by_page[(page.collection_id, page.document_id, page.page_number)]),
        )
        for page in batch.pages
    ]
    repo.replace_page_bundles(bundles, extra_errors=extra_errors)


def process_documents(
    file_paths: Iterable[str | Path],
    *,
    collection_id: str | None = None,
    config: Config | None = None,
) -> PipelineResult:
    """Ingest, extract, preserve facts, chunk, persist and summarize a new collection."""
    cfg = config or Config.from_env()
    repo = SqliteRepository(cfg)

    if collection_id is not None:
        if not collection_id.strip():
            raise ValueError("collection_id must be nonblank")
        if _collection_exists(repo.database_path, cfg.upload_dir, collection_id):
            raise ValueError(f"Collection {collection_id!r} already exists")

    ingested = ingest_documents(file_paths, collection_id=collection_id, config=cfg)
    resolved_id = ingested.collection_id

    repo.register_collection(resolved_id, ingested.documents, ingested.errors)

    if ingested.documents:
        with closing(iter_extraction_batches(ingested.documents, config=cfg)) as batches:
            for batch in batches:
                _persist_batch(repo, batch, cfg)

    reader = repo.reader(resolved_id)
    coverage = reader.get_coverage()
    error_count = sum(1 for _ in reader.iter_errors())
    return PipelineResult(
        collection_id=resolved_id,
        coverage=coverage,
        error_count=error_count,
    )


def resume_collection(
    collection_id: str,
    *,
    retry_failed: bool = True,
    retry_partial: bool = False,
    config: Config | None = None,
) -> PipelineResult:
    """Resume pending pages and optionally retry failed/partial pages for an existing collection."""
    if not collection_id or not collection_id.strip():
        raise ValueError("collection_id must be nonblank")
    cfg = config or Config.from_env()
    repo = SqliteRepository(cfg)
    documents = recover_documents(collection_id, config=cfg)
    repo.register_collection(collection_id, documents)

    reader = repo.reader(collection_id)
    existing_pages = {
        (p.document_id, p.page_number): p.status
        for p in reader.iter_pages()
    }
    partial_keys: set[tuple[str, int]] = set()
    if retry_partial:
        for err in reader.iter_errors():
            if (
                err.document_id is not None
                and err.page_number is not None
                and err.stage in EXTRACTION_ERROR_STAGES
            ):
                partial_keys.add((err.document_id, err.page_number))

    for doc in documents:
        if doc.page_count is None or doc.page_count == 0:
            continue
        for page_number in range(1, doc.page_count + 1):
            key = (doc.document_id, page_number)
            status = existing_pages.get(key)
            should_run = (
                status is None
                or (retry_failed and status == "failed")
                or (retry_partial and status == "processed" and key in partial_keys)
            )
            if not should_run:
                continue
            batch = extract_page(doc, page_number, config=cfg)
            _persist_batch(repo, batch, cfg)

    coverage = reader.get_coverage()
    error_count = sum(1 for _ in reader.iter_errors())
    return PipelineResult(
        collection_id=collection_id,
        coverage=coverage,
        error_count=error_count,
    )

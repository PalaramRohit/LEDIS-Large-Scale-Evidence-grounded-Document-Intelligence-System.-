"""SQLite persistence coordinator and CollectionReader implementation."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from contextlib import closing
from pathlib import Path

from core.config import Config
from core.models import (
    ChunkRecord,
    Contract,
    DocumentRecord,
    FactRecord,
    PageRecord,
    ProcessingCoverage,
    ProcessingError,
    TableRecord,
)
from engines.coverage import compute_coverage
from repository.database import _WRITER_LOCK, _connect, initialize_database


class PageBundle(Contract):
    """Authoritative records for one page replacement transaction."""

    page: PageRecord
    tables: tuple[TableRecord, ...] = ()
    facts: tuple[FactRecord, ...] = ()
    chunks: tuple[ChunkRecord, ...] = ()
    errors: tuple[ProcessingError, ...] = ()


def _validate_bundle(bundle: PageBundle) -> None:
    key = (bundle.page.collection_id, bundle.page.document_id, bundle.page.page_number)
    for table in bundle.tables:
        if (table.collection_id, table.document_id, table.page_number) != key:
            raise ValueError(f"Table {table.table_id} does not match page {key}")
    for fact in bundle.facts:
        if (fact.collection_id, fact.document_id, fact.page_number) != key:
            raise ValueError(f"Fact {fact.fact_id} does not match page {key}")
    for chunk in bundle.chunks:
        if (chunk.collection_id, chunk.document_id, chunk.page_number) != key:
            raise ValueError(f"Chunk {chunk.chunk_id} does not match page {key}")
    for err in bundle.errors:
        if (err.collection_id, err.document_id, err.page_number) != key:
            raise ValueError(f"Error {err.error_id} does not match page {key}")


class SqliteRepository:
    """Single-writer SQLite persistence for LEDIS collections."""

    def __init__(self, config: Config | None = None) -> None:
        self._config = config or Config.from_env()
        self._path: Path = initialize_database(self._config)

    @property
    def database_path(self) -> Path:
        return self._path

    def ensure_collection(self, collection_id: str) -> None:
        with _WRITER_LOCK, closing(_connect(self._path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO collections(collection_id) VALUES (?)",
                    (collection_id,),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def register_collection(
        self,
        collection_id: str,
        documents: Iterable[DocumentRecord] = (),
        errors: Iterable[ProcessingError] = (),
    ) -> None:
        """Atomically register a collection, its documents, and initial ingestion errors."""
        docs = list(documents)
        errs = list(errors)
        with _WRITER_LOCK, closing(_connect(self._path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO collections(collection_id) VALUES (?)",
                    (collection_id,),
                )
                for doc in docs:
                    if doc.collection_id != collection_id:
                        raise ValueError(f"Document {doc.document_id} belongs to {doc.collection_id!r}, expected {collection_id!r}")
                    conn.execute(
                        """
                        INSERT INTO documents(collection_id, document_id, source_path, page_count)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(collection_id, document_id) DO UPDATE SET
                            source_path = excluded.source_path,
                            page_count = excluded.page_count
                        """,
                        (doc.collection_id, doc.document_id, doc.source_path, doc.page_count),
                    )
                for err in errs:
                    if err.collection_id != collection_id:
                        raise ValueError(f"Error {err.error_id} belongs to {err.collection_id!r}, expected {collection_id!r}")
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO processing_errors
                            (collection_id, error_id, document_id, page_number, stage, message)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            err.collection_id,
                            err.error_id,
                            err.document_id,
                            err.page_number,
                            err.stage,
                            err.message,
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def upsert_documents(self, documents: Iterable[DocumentRecord]) -> None:
        docs = list(documents)
        if not docs:
            return
        with _WRITER_LOCK, closing(_connect(self._path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for doc in docs:
                    conn.execute(
                        "INSERT OR IGNORE INTO collections(collection_id) VALUES (?)",
                        (doc.collection_id,),
                    )
                    conn.execute(
                        """
                        INSERT INTO documents(collection_id, document_id, source_path, page_count)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(collection_id, document_id) DO UPDATE SET
                            source_path = excluded.source_path,
                            page_count = excluded.page_count
                        """,
                        (doc.collection_id, doc.document_id, doc.source_path, doc.page_count),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def save_errors(self, errors: Iterable[ProcessingError]) -> None:
        items = list(errors)
        if not items:
            return
        with _WRITER_LOCK, closing(_connect(self._path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for err in items:
                    conn.execute(
                        "INSERT OR IGNORE INTO collections(collection_id) VALUES (?)",
                        (err.collection_id,),
                    )
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO processing_errors
                            (collection_id, error_id, document_id, page_number, stage, message)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            err.collection_id,
                            err.error_id,
                            err.document_id,
                            err.page_number,
                            err.stage,
                            err.message,
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def replace_page_bundles(
        self,
        bundles: Sequence[PageBundle],
        *,
        extra_errors: Iterable[ProcessingError] = (),
    ) -> None:
        """Atomically replace one or more pages and all page-derived child records."""
        extras = list(extra_errors)
        if not bundles and not extras:
            return
        for bundle in bundles:
            _validate_bundle(bundle)

        with _WRITER_LOCK, closing(_connect(self._path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for bundle in bundles:
                    self._write_page_bundle(conn, bundle)
                for err in extras:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO processing_errors
                            (collection_id, error_id, document_id, page_number, stage, message)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            err.collection_id,
                            err.error_id,
                            err.document_id,
                            err.page_number,
                            err.stage,
                            err.message,
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def replace_page_bundle(self, bundle: PageBundle) -> None:
        """Atomically replace a single page and its derived tables, facts, chunks and errors."""
        self.replace_page_bundles((bundle,))

    def _write_page_bundle(self, conn: sqlite3.Connection, bundle: PageBundle) -> None:
        page = bundle.page
        row = conn.execute(
            "SELECT page_count FROM documents WHERE collection_id = ? AND document_id = ?",
            (page.collection_id, page.document_id),
        ).fetchone()
        if row is None:
            raise sqlite3.IntegrityError(
                f"Unknown document {(page.collection_id, page.document_id)}"
            )
        known_count = row[0]
        if known_count is not None and page.page_number > known_count:
            raise ValueError(
                f"Page number {page.page_number} exceeds document page_count {known_count}"
            )

        key = (page.collection_id, page.document_id, page.page_number)
        conn.execute(
            "DELETE FROM extracted_tables WHERE collection_id = ? AND document_id = ? AND page_number = ?",
            key,
        )
        conn.execute(
            "DELETE FROM facts WHERE collection_id = ? AND document_id = ? AND page_number = ?",
            key,
        )
        conn.execute(
            "DELETE FROM chunks WHERE collection_id = ? AND document_id = ? AND page_number = ?",
            key,
        )
        conn.execute(
            "DELETE FROM processing_errors WHERE collection_id = ? AND document_id = ? AND page_number = ?",
            key,
        )

        conn.execute(
            """
            INSERT INTO pages(collection_id, document_id, page_number, status, text, extraction_method)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(collection_id, document_id, page_number) DO UPDATE SET
                status = excluded.status,
                text = excluded.text,
                extraction_method = excluded.extraction_method
            """,
            (
                page.collection_id,
                page.document_id,
                page.page_number,
                page.status,
                page.text,
                page.extraction_method,
            ),
        )

        if bundle.tables:
            conn.executemany(
                """
                INSERT INTO extracted_tables
                    (collection_id, document_id, page_number, table_id, rows_json, extraction_method)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        t.collection_id,
                        t.document_id,
                        t.page_number,
                        t.table_id,
                        json.dumps([list(r) for r in t.rows]),
                        t.extraction_method,
                    )
                    for t in bundle.tables
                ],
            )

        if bundle.facts:
            conn.executemany(
                """
                INSERT INTO facts
                    (collection_id, document_id, page_number, fact_id, evidence_text,
                     raw_value, normalized_value, unit, metric, entity, period, condition,
                     extraction_method, verification_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        f.collection_id,
                        f.document_id,
                        f.page_number,
                        f.fact_id,
                        f.evidence_text,
                        f.raw_value,
                        f.normalized_value,
                        f.unit,
                        f.metric,
                        f.entity,
                        f.period,
                        f.condition,
                        f.extraction_method,
                        f.verification_status,
                    )
                    for f in bundle.facts
                ],
            )

        if bundle.chunks:
            conn.executemany(
                """
                INSERT INTO chunks
                    (collection_id, document_id, page_number, chunk_id, chunk_index, text)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c.collection_id,
                        c.document_id,
                        c.page_number,
                        c.chunk_id,
                        c.chunk_index,
                        c.text,
                    )
                    for c in bundle.chunks
                ],
            )

        if bundle.errors:
            conn.executemany(
                """
                INSERT INTO processing_errors
                    (collection_id, error_id, document_id, page_number, stage, message)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        e.collection_id,
                        e.error_id,
                        e.document_id,
                        e.page_number,
                        e.stage,
                        e.message,
                    )
                    for e in bundle.errors
                ],
            )

    def reader(self, collection_id: str) -> SqliteCollectionReader:
        return SqliteCollectionReader(collection_id, config=self._config)


class SqliteCollectionReader:
    """Read-only CollectionReader bound to one SQLite database and collection."""

    def __init__(self, collection_id: str, *, config: Config | None = None) -> None:
        if not collection_id or not collection_id.strip():
            raise ValueError("collection_id must be nonblank")
        self._collection_id = collection_id
        self._path: Path = (config or Config.from_env()).database_path

    @property
    def collection_id(self) -> str:
        return self._collection_id

    def _stream(self, sql: str, params: tuple[object, ...]) -> Iterator[tuple]:
        with closing(_connect(self._path)) as conn:
            cursor = conn.execute(sql, params)
            while True:
                batch = cursor.fetchmany(256)
                if not batch:
                    break
                yield from batch

    def iter_documents(self) -> Iterator[DocumentRecord]:
        sql = """
            SELECT collection_id, document_id, source_path, page_count
            FROM documents
            WHERE collection_id = ?
            ORDER BY document_id
        """
        for row in self._stream(sql, (self._collection_id,)):
            yield DocumentRecord(
                collection_id=row[0],
                document_id=row[1],
                source_path=row[2],
                page_count=row[3],
            )

    def iter_pages(self, *, document_id: str | None = None) -> Iterator[PageRecord]:
        if document_id is None:
            sql = """
                SELECT collection_id, document_id, page_number, status, text, extraction_method
                FROM pages
                WHERE collection_id = ?
                ORDER BY document_id, page_number
            """
            params: tuple[object, ...] = (self._collection_id,)
        else:
            sql = """
                SELECT collection_id, document_id, page_number, status, text, extraction_method
                FROM pages
                WHERE collection_id = ? AND document_id = ?
                ORDER BY page_number
            """
            params = (self._collection_id, document_id)
        for row in self._stream(sql, params):
            yield PageRecord(
                collection_id=row[0],
                document_id=row[1],
                page_number=row[2],
                status=row[3],
                text=row[4],
                extraction_method=row[5],
            )

    def get_page(self, document_id: str, page_number: int) -> PageRecord:
        with closing(_connect(self._path)) as conn:
            row = conn.execute(
                """
                SELECT collection_id, document_id, page_number, status, text, extraction_method
                FROM pages
                WHERE collection_id = ? AND document_id = ? AND page_number = ?
                """,
                (self._collection_id, document_id, page_number),
            ).fetchone()
        if row is None:
            raise KeyError((self._collection_id, document_id, page_number))
        return PageRecord(
            collection_id=row[0],
            document_id=row[1],
            page_number=row[2],
            status=row[3],
            text=row[4],
            extraction_method=row[5],
        )

    def iter_tables(self, *, document_id: str | None = None) -> Iterator[TableRecord]:
        if document_id is None:
            sql = """
                SELECT collection_id, document_id, page_number, table_id, rows_json, extraction_method
                FROM extracted_tables
                WHERE collection_id = ?
                ORDER BY document_id, page_number, table_id
            """
            params: tuple[object, ...] = (self._collection_id,)
        else:
            sql = """
                SELECT collection_id, document_id, page_number, table_id, rows_json, extraction_method
                FROM extracted_tables
                WHERE collection_id = ? AND document_id = ?
                ORDER BY page_number, table_id
            """
            params = (self._collection_id, document_id)
        for row in self._stream(sql, params):
            parsed_rows = tuple(tuple(cell for cell in r) for r in json.loads(row[4]))
            yield TableRecord(
                collection_id=row[0],
                document_id=row[1],
                page_number=row[2],
                table_id=row[3],
                rows=parsed_rows,
                extraction_method=row[5],
            )

    def iter_facts(self, *, document_id: str | None = None) -> Iterator[FactRecord]:
        if document_id is None:
            sql = """
                SELECT collection_id, document_id, page_number, fact_id, evidence_text,
                       raw_value, normalized_value, unit, metric, entity, period, condition,
                       extraction_method, verification_status
                FROM facts
                WHERE collection_id = ?
                ORDER BY document_id, page_number, fact_id
            """
            params: tuple[object, ...] = (self._collection_id,)
        else:
            sql = """
                SELECT collection_id, document_id, page_number, fact_id, evidence_text,
                       raw_value, normalized_value, unit, metric, entity, period, condition,
                       extraction_method, verification_status
                FROM facts
                WHERE collection_id = ? AND document_id = ?
                ORDER BY page_number, fact_id
            """
            params = (self._collection_id, document_id)
        for row in self._stream(sql, params):
            yield FactRecord(
                collection_id=row[0],
                document_id=row[1],
                page_number=row[2],
                fact_id=row[3],
                evidence_text=row[4],
                raw_value=row[5],
                normalized_value=row[6],
                unit=row[7],
                metric=row[8],
                entity=row[9],
                period=row[10],
                condition=row[11],
                extraction_method=row[12],
                verification_status=row[13],
            )

    def iter_chunks(self, *, document_id: str | None = None) -> Iterator[ChunkRecord]:
        if document_id is None:
            sql = """
                SELECT collection_id, document_id, page_number, chunk_id, chunk_index, text
                FROM chunks
                WHERE collection_id = ?
                ORDER BY document_id, page_number, chunk_index
            """
            params: tuple[object, ...] = (self._collection_id,)
        else:
            sql = """
                SELECT collection_id, document_id, page_number, chunk_id, chunk_index, text
                FROM chunks
                WHERE collection_id = ? AND document_id = ?
                ORDER BY page_number, chunk_index
            """
            params = (self._collection_id, document_id)
        for row in self._stream(sql, params):
            yield ChunkRecord(
                collection_id=row[0],
                document_id=row[1],
                page_number=row[2],
                chunk_id=row[3],
                chunk_index=row[4],
                text=row[5],
            )

    def iter_errors(self) -> Iterator[ProcessingError]:
        sql = """
            SELECT collection_id, error_id, document_id, page_number, stage, message
            FROM processing_errors
            WHERE collection_id = ?
            ORDER BY rowid
        """
        for row in self._stream(sql, (self._collection_id,)):
            yield ProcessingError(
                collection_id=row[0],
                error_id=row[1],
                document_id=row[2],
                page_number=row[3],
                stage=row[4],
                message=row[5],
            )

    def get_coverage(self) -> ProcessingCoverage:
        return compute_coverage(self.iter_documents(), self.iter_pages(), self.iter_errors())

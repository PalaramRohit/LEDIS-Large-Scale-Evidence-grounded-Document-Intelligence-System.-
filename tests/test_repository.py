"""Targeted tests for SQLite persistence, retry replacement and CollectionReader."""

import sqlite3
from contextlib import closing

import pytest

from core.config import Config
from core.models import (
    ChunkRecord,
    DocumentRecord,
    FactRecord,
    PageRecord,
    ProcessingError,
    TableRecord,
)
from repository.database import _connect
from repository.sqlite import PageBundle, SqliteCollectionReader, SqliteRepository


@pytest.fixture
def repo(tmp_path):
    cfg = Config(database_path=tmp_path / "ledis.sqlite3")
    return SqliteRepository(cfg), cfg


def _doc(col: str, doc_id: str, pages: int = 2) -> DocumentRecord:
    return DocumentRecord(
        collection_id=col,
        document_id=doc_id,
        source_path=f"/tmp/{doc_id}.pdf",
        page_count=pages,
    )


def _page(col: str, doc_id: str, num: int, text: str = "Revenue 100",
          status: str = "processed") -> PageRecord:
    return PageRecord(
        collection_id=col,
        document_id=doc_id,
        page_number=num,
        status=status,
        text=text,
        extraction_method="native" if status == "processed" else None,
    )


def _fact(col: str, doc_id: str, num: int, fid: str, *,
          norm: str = "100", unit: str = "USD",
          status: str = "unverified") -> FactRecord:
    return FactRecord(
        collection_id=col,
        document_id=doc_id,
        page_number=num,
        fact_id=fid,
        evidence_text=f"Revenue {norm}",
        raw_value=norm,
        normalized_value=norm,
        unit=unit,
        extraction_method="deterministic",
        verification_status=status,
    )


def test_round_trip_and_collection_isolation(repo):
    store, cfg = repo
    store.upsert_documents([_doc("c1", "d1", 2), _doc("c2", "d1", 1)])
    store.replace_page_bundle(
        PageBundle(
            page=_page("c1", "d1", 1, "Revenue 100"),
            tables=(
                TableRecord(
                    collection_id="c1",
                    document_id="d1",
                    page_number=1,
                    table_id="t1",
                    rows=(("Metric", "Val"), ("Revenue", None)),
                    extraction_method="pdfplumber",
                ),
            ),
            facts=(_fact("c1", "d1", 1, "f1"),),
            chunks=(
                ChunkRecord(
                    collection_id="c1",
                    document_id="d1",
                    page_number=1,
                    chunk_id="ch1",
                    chunk_index=0,
                    text="Revenue 100",
                ),
            ),
            errors=(
                ProcessingError(
                    collection_id="c1",
                    error_id="e1",
                    document_id="d1",
                    page_number=1,
                    stage="ocr",
                    message="fallback",
                ),
            ),
        )
    )
    store.replace_page_bundle(PageBundle(page=_page("c2", "d1", 1, "Other")))

    r1 = store.reader("c1")
    r2 = SqliteCollectionReader("c2", config=cfg)

    assert len(list(r1.iter_documents())) == 1
    assert r1.get_page("d1", 1).text == "Revenue 100"
    assert list(r1.iter_tables(document_id="d1"))[0].rows[1] == ("Revenue", None)
    assert list(r1.iter_facts())[0].fact_id == "f1"
    assert list(r1.iter_chunks())[0].chunk_id == "ch1"
    assert list(r1.iter_errors())[0].error_id == "e1"
    assert r1.get_coverage().pages_processed == 1
    assert r1.get_coverage().pages_pending == 1

    assert r2.get_page("d1", 1).text == "Other"
    assert list(r2.iter_facts()) == []
    with pytest.raises(KeyError):
        r2.get_page("d1", 99)


def test_retry_replaces_facts_invalidates_verification_and_retires_errors(repo):
    store, _ = repo
    store.upsert_documents([_doc("c1", "d1", 1)])

    # Initial run: verified fact f1, obsolete fact f_old, chunk ch1, error e_old.
    store.replace_page_bundle(
        PageBundle(
            page=_page("c1", "d1", 1, "Old text"),
            facts=(
                _fact("c1", "d1", 1, "f1", norm="5", unit="USD", status="verified"),
                _fact("c1", "d1", 1, "f_old", norm="9", unit="USD"),
            ),
            chunks=(
                ChunkRecord(
                    collection_id="c1",
                    document_id="d1",
                    page_number=1,
                    chunk_id="ch_old",
                    chunk_index=0,
                    text="Old text",
                ),
            ),
            errors=(
                ProcessingError(
                    collection_id="c1",
                    error_id="e_old",
                    document_id="d1",
                    page_number=1,
                    stage="ocr",
                    message="timeout",
                ),
            ),
        )
    )

    # Retry: same fact_id f1 with updated unit/interpretation, unverified; f_old & e_old gone.
    store.replace_page_bundle(
        PageBundle(
            page=_page("c1", "d1", 1, "New text"),
            facts=(_fact("c1", "d1", 1, "f1", norm="5000000000", unit="EUR", status="unverified"),),
            chunks=(
                ChunkRecord(
                    collection_id="c1",
                    document_id="d1",
                    page_number=1,
                    chunk_id="ch_new",
                    chunk_index=0,
                    text="New text",
                ),
            ),
            errors=(),
        )
    )

    reader = store.reader("c1")
    facts = list(reader.iter_facts())
    assert len(facts) == 1
    assert facts[0].fact_id == "f1"
    assert facts[0].unit == "EUR"
    assert facts[0].verification_status == "unverified"
    assert [c.chunk_id for c in reader.iter_chunks()] == ["ch_new"]
    assert list(reader.iter_errors()) == []
    assert reader.get_coverage().pages_processed == 1


def test_rollback_on_failure_preserves_prior_state(repo):
    store, cfg = repo
    store.upsert_documents([_doc("c1", "d1", 1)])
    store.replace_page_bundle(
        PageBundle(
            page=_page("c1", "d1", 1, "Stable"),
            facts=(_fact("c1", "d1", 1, "f_keep"),),
        )
    )

    # Force a mid-transaction failure via duplicate fact_id within same page bundle.
    dup = _fact("c1", "d1", 1, "f_dup")
    with pytest.raises(sqlite3.IntegrityError):
        store.replace_page_bundle(
            PageBundle(
                page=_page("c1", "d1", 1, "Corrupted"),
                facts=(dup, dup),
            )
        )

    reader = store.reader("c1")
    assert reader.get_page("d1", 1).text == "Stable"
    assert [f.fact_id for f in reader.iter_facts()] == ["f_keep"]
    with closing(_connect(cfg.database_path)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

"""End-to-end integration tests for core.pipeline.process_documents."""

from decimal import Decimal

import pymupdf
import pytest

from core.config import Config
from core.pipeline import process_documents
from engines.ingestion import ingest_documents, recover_documents
from repository.sqlite import SqliteCollectionReader


def _make_pdf(path, pages_text: list[str]) -> None:
    doc = pymupdf.open()
    try:
        for text in pages_text:
            page = doc.new_page()
            if text:
                page.insert_text((72, 72), text)
        doc.save(path)
    finally:
        doc.close()


def test_end_to_end_pipeline_with_valid_and_rejected_inputs(tmp_path):
    pdf_path = tmp_path / "budget.pdf"
    _make_pdf(
        pdf_path,
        [
            "Healthcare budget: INR 500 crore\nMust not exceed 5%.",
            "Revenue: USD 2.5 million on 31 December 2025.",
        ],
    )
    bad_path = tmp_path / "not_a_pdf.txt"
    bad_path.write_text("plain text", encoding="utf-8")

    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        processed_dir=tmp_path / "processed",
        index_dir=tmp_path / "indexes",
        extraction_parallel=False,
        ocr_enabled=False,
    )

    result = process_documents([pdf_path, bad_path], collection_id="sprint4_demo", config=cfg)

    assert result.collection_id == "sprint4_demo"
    assert result.coverage.documents_total == 1
    assert result.coverage.pages_total == 2
    assert result.coverage.pages_processed == 2
    assert result.coverage.pages_failed == 0
    assert result.coverage.pages_pending == 0
    assert result.error_count == 1  # rejected non-PDF input

    reader = SqliteCollectionReader("sprint4_demo", config=cfg)
    docs = list(reader.iter_documents())
    assert len(docs) == 1
    pages = list(reader.iter_pages())
    assert [p.page_number for p in pages] == [1, 2]
    chunks = list(reader.iter_chunks())
    assert len(chunks) == 2

    facts = list(reader.iter_facts())
    assert len(facts) >= 3
    assert all(f.verification_status == "unverified" for f in facts)
    usd_facts = [f for f in facts if f.unit == "USD"]
    assert len(usd_facts) == 1
    assert Decimal(usd_facts[0].normalized_value) == Decimal("2500000")

    errors = list(reader.iter_errors())
    assert len(errors) == 1
    assert errors[0].stage == "ingestion"


def test_reusing_existing_collection_id_raises(tmp_path):
    pdf_path = tmp_path / "sample.pdf"
    _make_pdf(pdf_path, ["Total: USD 100"])
    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=False,
    )

    first = process_documents([pdf_path], collection_id="unique_run", config=cfg)
    assert first.collection_id == "unique_run"

    with pytest.raises(ValueError, match="already exists"):
        process_documents([pdf_path], collection_id="unique_run", config=cfg)


def test_generated_collection_id_and_all_rejected_inputs(tmp_path):
    bad_path = tmp_path / "empty.pdf"
    bad_path.write_bytes(b"")
    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=False,
    )

    result = process_documents([bad_path], config=cfg)
    assert result.collection_id
    assert result.coverage.documents_total == 0
    assert result.coverage.pages_total == 0
    assert result.error_count == 1


def test_reusing_collection_id_with_existing_upload_snapshots_raises(tmp_path):
    pdf_path = tmp_path / "sample.pdf"
    _make_pdf(pdf_path, ["Total: USD 100"])
    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=False,
    )

    ingested = ingest_documents([pdf_path], collection_id="pre_ingested", config=cfg)
    assert len(ingested.documents) == 1

    with pytest.raises(ValueError, match="already exists"):
        process_documents([pdf_path], collection_id="pre_ingested", config=cfg)

    # Documented ingestion recovery remains intact.
    recovered = recover_documents("pre_ingested", config=cfg)
    assert [d.document_id for d in recovered] == [ingested.documents[0].document_id]

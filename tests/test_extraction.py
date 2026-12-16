"""End-to-end batch, source attribution, table and OCR routing tests."""

import json
import multiprocessing
import shutil
import sqlite3
import weakref
from contextlib import closing
from concurrent.futures import Future
from pathlib import Path

import pdfplumber
import pymupdf
import pytest
import pytesseract

from core.config import Config
from engines import extraction, ocr
from engines.extraction import extract_documents, extract_page, iter_extraction_batches
from engines.ingestion import ingest_documents, recover_documents


@pytest.fixture
def cfg(tmp_path):
    return Config(upload_dir=tmp_path / "uploads", extraction_parallel=False,
                  extraction_batch_size=2, max_workers=2, ocr_dpi=150)


def _scan(page):
    """Insert only pixels, generated from a different PDF."""
    with pymupdf.open() as source:
        raster = source.new_page()
        for y, line in [(180, "ACCOUNT TOTAL 742"), (240, "Amount USD 1234.56"),
                        (300, "Date 2025-12-31")]:
            raster.insert_text((60, y), line, fontsize=32)
        page.insert_image(page.rect, stream=raster.get_pixmap(dpi=150).tobytes("png"))


def _grid(page, y, label):
    for x in (40, 160, 280):
        page.draw_line((x, y), (x, y + 80))
    for top in (y, y + 40, y + 80):
        page.draw_line((40, top), (280, top))
    page.insert_text((50, y + 22), label)
    page.insert_text((170, y + 22), "Value")
    page.insert_text((170, y + 62), "12.50")


def make_doc(cfg, *kinds, name="report"):
    src = cfg.upload_dir.parent / f"{name}.pdf"
    with pymupdf.open() as pdf:
        for n, kind in enumerate(kinds, 1):
            page = pdf.new_page()
            if kind in ("scan", "mixed"):
                _scan(page)
            if kind in ("native", "mixed"):
                page.insert_text((40, 45), f"{name}  Page {n}  EUR 1,200.00")
            if kind == "tables":
                _grid(page, 100, "First")
                _grid(page, 400, "Second")
        pdf.save(src)
    batch = ingest_documents(src, collection_id="test", config=cfg)
    assert not batch.errors
    return batch.documents[0]


def test_native_single_preserves_exact_source(cfg):
    doc = make_doc(cfg, "native")
    result = extract_documents([doc], config=cfg)
    page, = result.pages
    assert page.text == "report  Page 1  EUR 1,200.00\n"
    assert page.extraction_method == "native"
    assert result.stats.native_pages == result.stats.successful_pages == 1
    assert not result.errors and result.duration_seconds > 0


def test_recovery_spawn_order_and_dedup(cfg):
    make_doc(cfg, "native", "tables", "blank", "native", "native")
    make_doc(cfg, "native", "native", name="another")
    docs = recover_documents("test", config=cfg)
    expected = [(d.collection_id, d.document_id, n) for d in docs
                for n in range(1, d.page_count + 1)]
    seq = extract_documents(docs, config=cfg)
    parallel = cfg.model_copy(update={"extraction_parallel": True})
    chunks = list(iter_extraction_batches([*docs, *docs], config=parallel))
    assert len(chunks) == 4 and all(len(c.pages) <= 2 for c in chunks)
    assert not seq.errors and not any(c.errors for c in chunks)
    assert [(p.collection_id, p.document_id, p.page_number) for p in seq.pages] == expected
    assert tuple(p for c in chunks for p in c.pages) == seq.pages
    assert tuple(t for c in chunks for t in c.tables) == seq.tables
    assert seq.stats.blank_pages == 1 and seq.stats.successful_pages == 7


def test_tables_and_retry(cfg):
    doc = make_doc(cfg, "native", "tables")
    result = extract_documents([doc], config=cfg)
    assert not result.errors
    assert len({t.table_id for t in result.tables}) == 2
    for table, label in zip(result.tables, ("First", "Second"), strict=True):
        assert table.rows == ((label, "Value"), ("", "12.50"))
        assert (table.collection_id, table.document_id, table.page_number) == (
            doc.collection_id, doc.document_id, 2)
    assert extract_page(doc, 2, config=cfg).tables == result.tables
    with pytest.raises(ValueError):
        extract_page(doc, 0, config=cfg)


def test_table_failure_preserves_native(cfg, monkeypatch):
    doc = make_doc(cfg, "native", "native")

    def fail(*args, **kwargs):
        raise ValueError("bad grid")

    monkeypatch.setattr(pdfplumber, "open", fail)
    result = extract_documents([doc], config=cfg)
    assert result.stats.partial_pages == result.stats.native_pages == 2
    assert [e.page_number for e in result.errors if e.stage == "tables"] == [1, 2]
    assert all("EUR" in p.text and p.status == "processed" for p in result.pages)


def test_page_failure_is_local(cfg, monkeypatch):
    doc = make_doc(cfg, "native", "native", "native")
    original = pymupdf.Page.get_text

    def fail_middle(page, *args, **kwargs):
        if page.number == 1:
            raise ValueError("bad stream")
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", fail_middle)
    result = extract_documents([doc], config=cfg)
    assert [p.status for p in result.pages] == ["processed", "failed", "processed"]
    error, = result.errors
    assert error.page_number == 2 and error.document_id == doc.document_id


@pytest.mark.parametrize("missing", [True, False])
def test_broken_snapshot(cfg, missing):
    doc = make_doc(cfg, "native", "native", "blank")
    if missing:
        doc = doc.model_copy(update={"source_path": str(cfg.upload_dir / "absent.pdf")})
    else:
        Path(doc.source_path).write_bytes(b"not a PDF")
    result = extract_documents([doc], config=cfg)
    assert result.stats.failed_pages == 3
    assert [p.page_number for p in result.pages] == [1, 2, 3]
    assert [e.page_number for e in result.errors] == [1, 2, 3]


def test_mock_ocr_scan_mixed_and_blank(cfg, monkeypatch):
    doc = make_doc(cfg, "native", "scan", "mixed", "blank")
    calls = []

    def recognize(page, config):
        calls.append(page.number)
        return "report Page 3 EUR 1,200.00\nACCOUNT TOTAL 742\n"

    monkeypatch.setattr(ocr, "recognize", recognize)
    result = extract_documents([doc], config=cfg)
    assert calls == [1, 2]
    assert not result.errors and result.stats.ocr_pages == result.stats.native_pages == 2
    assert [p.extraction_method for p in result.pages] == ["native", "ocr", "native+ocr", "blank"]
    assert result.pages[2].text == "report  Page 3  EUR 1,200.00\nACCOUNT TOTAL 742"
    assert result.pages[3].status == "processed" and not result.pages[3].text


@pytest.mark.parametrize("settings,reason", [
    ({"tesseract_cmd": "ledis-missing-tesseract-executable"}, "unavailable"),
    ({"ocr_enabled": False}, "disabled"),
])
def test_unavailable_ocr(cfg, settings, reason):
    doc = make_doc(cfg, "scan", "mixed", "native")
    result = extract_documents([doc], config=cfg.model_copy(update=settings))
    assert result.stats.failed_pages == result.stats.partial_pages == 1
    assert result.stats.successful_pages == 1 and result.stats.ocr_pages == 0
    assert result.stats.ocr_failures == 2
    assert all(reason in e.message for e in result.errors)
    assert result.partial_pages == (result.pages[1],)
    assert result.pages[1].text.startswith("report") and result.pages[0].status == "failed"


@pytest.mark.parametrize("case", ["timeout", "empty", "pixels"])
def test_mock_tesseract_failures(cfg, monkeypatch, case):
    doc = make_doc(cfg, "scan")
    monkeypatch.setattr(shutil, "which", lambda cmd: "mock-tesseract")
    old = pytesseract.pytesseract.tesseract_cmd
    calls = []

    def recognize(image, **kwargs):
        calls.append(kwargs["timeout"])
        if case == "timeout":
            raise RuntimeError("Tesseract process timeout")
        return ""

    monkeypatch.setattr(pytesseract, "image_to_string", recognize)
    if case == "pixels":
        cfg = cfg.model_copy(update={"ocr_max_pixels": 100})
    result = extract_documents([doc], config=cfg)
    assert calls == ([] if case == "pixels" else [cfg.ocr_timeout_seconds])
    assert pytesseract.pytesseract.tesseract_cmd == old
    assert result.stats.failed_pages == result.stats.ocr_failures == 1
    assert result.errors[0].stage == "ocr"


@pytest.mark.ocr_integration
def test_real_tesseract_scan(cfg):
    settings = Config.from_env()
    if not shutil.which(settings.tesseract_cmd):
        pytest.skip("Tesseract executable unavailable. Set LEDIS_TESSERACT_CMD for real OCR.")
    doc = make_doc(cfg, "scan")
    result = extract_page(doc, 1, config=settings)
    assert not result.errors
    assert result.stats.ocr_pages == 1 and "742" in result.pages[0].text


@pytest.mark.ocr_integration
def test_real_scan_and_mixed_evidence_in_workers(cfg):
    settings = Config.from_env()
    if not shutil.which(settings.tesseract_cmd):
        pytest.skip("Tesseract executable unavailable. Set LEDIS_TESSERACT_CMD for real OCR.")
    doc = make_doc(cfg, "scan", "mixed")
    with pymupdf.open(doc.source_path) as pdf:
        assert not pdf[0].get_text()
        header = pdf[1].get_text()
        assert "EUR 1,200.00" in header and "1234.56" not in header
    settings = settings.model_copy(update={"extraction_parallel": True, "max_workers": 2,
                                           "extraction_batch_size": 1})
    result = extract_documents([doc], config=settings)
    assert not result.errors
    scan, mixed = result.pages
    assert scan.extraction_method == "ocr" and mixed.extraction_method == "native+ocr"
    assert mixed.text.startswith(header) and mixed.text.count("1,200.00") == 1, mixed.text
    for page in result.pages:
        for evidence in ("ACCOUNT TOTAL 742", "1234.56", "2025-12-31"):
            assert page.text.count(evidence) == 1, page.text


def test_bounded_worker_failures_and_cleanup(cfg, monkeypatch):
    doc = make_doc(cfg, "native")
    active = []
    submitted = []

    class Pool:
        def __init__(self, max_workers, mp_context):
            assert max_workers == 2 and mp_context.get_start_method() == "spawn"

        def submit(self, fn, batch, settings):
            assert settings.openai_api_key is None
            submitted.append(batch)
            if len(submitted) == 5:
                raise RuntimeError("pool broken")
            future = Future()
            future.set_exception(RuntimeError("worker failed"))
            active.append(future)
            return future

        def shutdown(self, **kwargs):
            active.clear()

    monkeypatch.setattr(extraction, "ProcessPoolExecutor", Pool)
    cfg = Config(max_workers=2, extraction_batch_size=1, openai_api_key="test-only")
    doc = doc.model_copy(update={"page_count": 6})
    batches = iter_extraction_batches([doc], config=cfg)
    first = next(batches)
    assert len(submitted) == 4
    results = [first, *batches]
    assert not active and [b.pages[0].page_number for b in results] == list(range(1, 7))
    assert all(b.stats.failed_pages == 1 and b.errors[0].stage == "worker" for b in results)


def test_parallel_ocr_failure_matches_local_and_keeps_order(cfg):
    doc = make_doc(cfg, "mixed", "scan", "native")
    cfg = cfg.model_copy(update={"tesseract_cmd": "ledis-unavailable"})
    local = extract_documents([doc], config=cfg)
    parallel = extract_documents([doc], config=cfg.model_copy(update={"extraction_parallel": True}))
    assert local.pages == parallel.pages
    assert local.errors == parallel.errors
    assert [e.page_number for e in parallel.errors] == [1, 2]
    assert parallel.stats == local.stats


def test_document_scope_and_unknown_count(cfg):
    doc = make_doc(cfg, "native")
    other = doc.model_copy(update={"collection_id": "other"})
    unknown = doc.model_copy(update={"document_id": "unknown", "page_count": None})
    result = extract_documents([doc, doc, other, unknown], config=cfg)
    assert [page.collection_id for page in result.pages] == ["test", "other"]
    error, = result.errors
    assert error.document_id == "unknown" and error.page_number is None
    with pytest.raises(ValueError, match="Conflicting"):
        extract_documents([doc, doc.model_copy(update={"page_count": 3})], config=cfg)


def test_ocr_merge_preserves_repeated_values():
    assert ocr.merge_text("7\n", "7\n7\n8") == "7\n7\n8"


def test_page_local_table_failure(cfg, monkeypatch):
    doc = make_doc(cfg, "tables", "tables")
    original = pdfplumber.page.Page.extract_tables

    def fail_one(page):
        if page.page_number == 1:
            raise ValueError("damaged table")
        return original(page)

    monkeypatch.setattr(pdfplumber.page.Page, "extract_tables", fail_one)
    result = extract_documents([doc], config=cfg)
    assert result.stats.partial_pages == result.stats.successful_pages == 1
    assert [t.page_number for t in result.tables] == [2, 2]
    assert "First" in result.partial_pages[0].text


def test_slow_first_batch_bounds_completed_results(cfg, monkeypatch):
    """Hold the first future until all later slots have completed."""
    doc = make_doc(cfg, "native").model_copy(update={"page_count": 20})
    submitted = []
    retained = weakref.WeakValueDictionary()
    completed = []

    def finish(future, batch):
        n = batch.numbers.start
        result = batch.failure("worker", RuntimeError("fixture"))
        retained[n] = result
        completed.append(n)
        future.set_result(result)

    class DelayedFirst(Future):
        def result(self):
            assert submitted == [1, 2, 3, 4]
            assert completed == [2, 3, 4]
            finish(self, self.batch)
            return super().result()

    class Pool:
        def __init__(self, **kwargs):
            pass

        def submit(self, fn, batch, settings):
            submitted.append(batch.numbers.start)
            if len(submitted) == 1:
                first = DelayedFirst()
                first.batch = batch
                return first
            future = Future()
            finish(future, batch)
            return future

        def shutdown(self, **kwargs):
            pass

    monkeypatch.setattr(extraction, "ProcessPoolExecutor", Pool)
    batches = iter_extraction_batches([doc], config=Config(max_workers=2, extraction_batch_size=1))
    for expected in range(1, 21):
        result = next(batches)
        assert result.pages[0].page_number == expected
        assert len(retained) <= 4
        del result
    assert next(batches, None) is None
    assert not retained


def _fail_second_batch(batch, config):
    """This function runs in a real spawned process with fresh module imports."""
    if batch.numbers.start == 2:
        raise RuntimeError("controlled worker exception")
    return extraction._run_batch(batch, config)


def test_spawn_failure_retry_and_early_close(cfg, monkeypatch):
    doc = make_doc(cfg, "native", "native", "native", "native", "native")
    settings = cfg.model_copy(update={"extraction_parallel": True, "extraction_batch_size": 1})
    previous = {child.pid for child in multiprocessing.active_children()}
    with monkeypatch.context() as patch:
        patch.setattr(extraction, "_run_batch", _fail_second_batch)
        result = extract_documents([doc], config=settings)
    assert [p.page_number for p in result.pages] == [1, 2, 3, 4, 5]
    error, = result.errors
    assert error.stage == "worker" and "controlled worker exception" in error.message
    assert error.page_number == 2 and result.stats.failed_pages == 1
    assert {child.pid for child in multiprocessing.active_children()} <= previous
    retry = extract_page(doc, error.page_number, config=settings)
    page, = retry.pages
    assert not retry.errors and retry.stats.successful_pages == 1
    assert (page.document_id, page.page_number) == (doc.document_id, 2)
    assert "Page 2" in page.text
    with closing(iter_extraction_batches([doc], config=settings)) as batches:
        assert next(batches).pages[0].page_number == 1
    assert {child.pid for child in multiprocessing.active_children()} <= previous


def test_partial_page_multiple_errors_and_sqlite_contract(cfg, monkeypatch):
    doc = make_doc(cfg, "mixed", "tables", "scan")
    original = pdfplumber.page.Page.extract_tables

    def fail_first(page):
        if page.page_number == 1:
            raise ValueError("bad grid")
        return original(page)

    monkeypatch.setattr(pdfplumber.page.Page, "extract_tables", fail_first)
    result = extract_documents([doc], config=cfg.model_copy(update={"ocr_enabled": False}))
    assert len(result.errors) == 3
    assert result.stats.partial_pages == result.stats.successful_pages == result.stats.failed_pages == 1
    assert result.partial_pages == (result.pages[0],)
    assert result.pages[0].status == "processed" and "EUR" in result.pages[0].text
    assert result.tables[0].rows[1][1] == "12.50" and "12.50" in result.pages[1].text
    schema = Path(__file__).resolve().parents[1] / "repository" / "schema.sql"
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(schema.read_text(encoding="utf-8"))
        db.execute("INSERT INTO collections(collection_id) VALUES (?)", (doc.collection_id,))
        for table, rows in (("documents", [doc]), ("pages", result.pages),
                            ("processing_errors", result.errors), ("extracted_tables", result.tables)):
            for row in rows:
                fields = row.model_dump()
                if table == "extracted_tables":
                    fields["rows_json"] = json.dumps(fields.pop("rows"))
                db.execute(f"INSERT INTO {table} ({','.join(fields)}) "
                           f"VALUES ({','.join('?' for _ in fields)})", tuple(fields.values()))
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("""
            SELECT count(*) FROM pages p WHERE status='processed' AND EXISTS (
                SELECT 1 FROM processing_errors e WHERE e.collection_id=p.collection_id
                AND e.document_id=p.document_id AND e.page_number=p.page_number
                AND e.stage IN ('worker','document','native','ocr','tables'))
        """).fetchone() == (1,)

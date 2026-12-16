"""Sprint 7 integration smoke test simulating Developer B consumption via CollectionReader."""

from decimal import Decimal
import io

from PIL import Image, ImageDraw
import pymupdf

from core.config import Config
from core.models import ChunkRecord, FactRecord, PageRecord, TableRecord
from core.pipeline import process_documents, resume_collection
from engines import ocr as ocr_mod
from engines.coverage import summarize_coverage
from repository.contracts import CollectionReader
from repository.sqlite import SqliteCollectionReader


def _png_bytes(lines: list[str]) -> bytes:
    img = Image.new("L", (900, 220), color=255)
    draw = ImageDraw.Draw(img)
    for idx, line in enumerate(lines):
        draw.text((40, 40 + idx * 50), line, fill=0)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _simulate_developer_b_consumer(reader: CollectionReader) -> dict[str, object]:
    """Consume persisted evidence strictly through the CollectionReader protocol."""
    docs = list(reader.iter_documents())
    assert len(docs) == 1
    doc_id = docs[0].document_id

    pages = list(reader.iter_pages(document_id=doc_id))
    tables = list(reader.iter_tables(document_id=doc_id))
    facts = list(reader.iter_facts(document_id=doc_id))
    chunks = list(reader.iter_chunks(document_id=doc_id))
    errors = list(reader.iter_errors())
    coverage = reader.get_coverage()
    summary = summarize_coverage(docs, pages, errors)

    # Verify every chunk and fact resolves to an existing source PageRecord via get_page().
    for chunk in chunks:
        assert isinstance(chunk, ChunkRecord)
        src_page = reader.get_page(chunk.document_id, chunk.page_number)
        assert isinstance(src_page, PageRecord)
        assert chunk.text in src_page.text

    for fact in facts:
        assert isinstance(fact, FactRecord)
        assert fact.verification_status == "unverified"
        src_page = reader.get_page(fact.document_id, fact.page_number)
        assert src_page.collection_id == reader.collection_id

    for table in tables:
        assert isinstance(table, TableRecord)
        reader.get_page(table.document_id, table.page_number)

    return {
        "collection_id": reader.collection_id,
        "doc_id": doc_id,
        "pages": len(pages),
        "tables": len(tables),
        "facts": facts,
        "chunks": len(chunks),
        "errors": len(errors),
        "coverage": coverage,
        "summary": summary,
    }


def test_developer_b_handover_end_to_end_and_isolation(tmp_path, monkeypatch):
    pdf_a = tmp_path / "alpha.pdf"
    doc = pymupdf.open()
    try:
        p1 = doc.new_page()
        p1.insert_text((72, 72), "FY2024-25 Revenue: INR 1,250 crore\nMargin: 18.5%")
        p2 = doc.new_page()
        x0, x1, x2 = 72, 240, 460
        ys = [90, 120, 150]
        for y in ys:
            p2.draw_line((x0, y), (x2, y))
        for x in (x0, x1, x2):
            p2.draw_line((x, ys[0]), (x, ys[-1]))
        p2.insert_text((x0 + 8, 110), "Metric")
        p2.insert_text((x1 + 8, 110), "FY2024 (USD million)")
        p2.insert_text((x0 + 8, 140), "Capex")
        p2.insert_text((x1 + 8, 140), "42.5")
        p3 = doc.new_page()
        p3.insert_image(pymupdf.Rect(50, 50, 540, 220), stream=_png_bytes(["GRANT USD 500"]))
        doc.save(pdf_a)
    finally:
        doc.close()

    pdf_b = tmp_path / "beta.pdf"
    doc_b = pymupdf.open()
    try:
        doc_b.new_page().insert_text((72, 72), "Isolated Budget: EUR 99 million")
        doc_b.save(pdf_b)
    finally:
        doc_b.close()

    # Initial run with OCR disabled -> page 3 fails, then recover via resume_collection.
    cfg_no_ocr = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=False,
    )
    res_init = process_documents([pdf_a], collection_id="col_alpha", config=cfg_no_ocr)
    assert res_init.coverage.pages_failed == 1
    assert res_init.coverage.pages_processed == 2

    monkeypatch.setattr(ocr_mod, "recognize", lambda page, cfg: "GRANT USD 500")
    cfg_ocr = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=True,
    )
    res_resumed = resume_collection("col_alpha", retry_failed=True, config=cfg_ocr)
    assert res_resumed.coverage.pages_processed == 3
    assert res_resumed.coverage.pages_failed == 0
    assert res_resumed.error_count == 0

    # Process second collection in the same SQLite database to verify isolation.
    res_b = process_documents([pdf_b], collection_id="col_beta", config=cfg_ocr)
    assert res_b.coverage.pages_processed == 1

    reader_a = SqliteCollectionReader("col_alpha", config=cfg_ocr)
    out_a = _simulate_developer_b_consumer(reader_a)
    assert out_a["pages"] == 3
    assert out_a["tables"] == 1
    assert out_a["chunks"] == 3
    assert out_a["summary"].full_pages == 3
    assert any(
        f.unit == "USD" and f.metric == "Capex" and Decimal(f.normalized_value) == Decimal("42500000")
        for f in out_a["facts"]
    )
    assert all(f.collection_id == "col_alpha" for f in out_a["facts"])

    reader_b = SqliteCollectionReader("col_beta", config=cfg_ocr)
    facts_b = list(reader_b.iter_facts())
    assert len(facts_b) == 1
    assert facts_b[0].unit == "EUR"

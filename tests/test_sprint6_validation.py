"""Sprint 6 validation: controlled ground-truth accuracy and complex PDF layouts."""

from collections import Counter
from decimal import Decimal
import io

from PIL import Image, ImageDraw
import pymupdf

from core.config import Config
from core.pipeline import process_documents
from engines import ocr as ocr_mod
from repository.sqlite import SqliteCollectionReader


def _png_bytes(lines: list[str], *, width: int = 900, height: int = 240) -> bytes:
    img = Image.new("L", (width, height), color=255)
    draw = ImageDraw.Draw(img)
    y = 40
    for line in lines:
        draw.text((40, y), line, fill=0)
        y += 50
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _draw_table(page: pymupdf.Page, rows: list[tuple[str, str]], *, top: int = 90) -> None:
    x0, x1, x2 = 72, 250, 460
    row_h = 28
    ys = [top + i * row_h for i in range(len(rows) + 1)]
    for y in ys:
        page.draw_line((x0, y), (x2, y))
    for x in (x0, x1, x2):
        page.draw_line((x, ys[0]), (x, ys[-1]))
    for idx, (c0, c1) in enumerate(rows):
        y_text = ys[idx] + 18
        page.insert_text((x0 + 8, y_text), c0)
        page.insert_text((x1 + 8, y_text), c1)


def test_controlled_ground_truth_accuracy_and_numerical_integrity(tmp_path):
    pdf_path = tmp_path / "ground_truth_financial.pdf"
    doc = pymupdf.open()
    try:
        p1 = doc.new_page()
        p1.insert_text(
            (72, 72),
            "Annual Report FY2024-25   Page 1 of 3\n"
            "Revenue: INR 1,250 crore\n"
            "Operating Margin: 18.5%\n"
            "Rate Change: 250 basis points\n"
            "Leverage Limit: must not exceed 5%\n"
            "Grant Range: USD 500,000 to USD 1 million\n"
            "As of 31 December 2025",
        )
        p2 = doc.new_page()
        p2.insert_text((72, 40), "Annual Report FY2024-25   Page 2 of 3")
        _draw_table(
            p2,
            [
                ("Metric", "FY2024 (USD million)"),
                ("Cash Flow", "120.75"),
                ("Net Loss", "(15.25)"),
            ],
        )
        p3 = doc.new_page()
        p3.insert_text(
            (72, 72),
            "Annual Report FY2024-25   Page 3 of 3\n"
            "Approved budget (USD 500) was fully spent.\n"
            "Capacity: at least 25 MW\n"
            "Pipeline: 5-10 km",
        )
        doc.save(pdf_path)
    finally:
        doc.close()

    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=False,
    )
    res = process_documents([pdf_path], collection_id="gt_acc", config=cfg)
    assert res.coverage.pages_processed == 3
    assert res.error_count == 0

    reader = SqliteCollectionReader("gt_acc", config=cfg)
    facts = list(reader.iter_facts())
    actual = Counter((f.page_number, f.raw_value, f.normalized_value, f.unit) for f in facts)

    expected_facts = [
        (1, "FY2024-25", "FY2024-25", "period"),
        (1, "INR 1,250 crore", "12500000000", "INR"),
        (1, "18.5%", "18.5", "%"),
        (1, "250 basis points", "250", "bps"),
        (1, "must not exceed 5%", "5", "%"),
        (1, "USD 500,000 to USD 1 million", "500000..1000000", "USD"),
        (1, "31 December 2025", "2025-12-31", "date"),
        (2, "FY2024-25", "FY2024-25", "period"),
        (2, "120.75", "120750000", "USD"),
        (2, "(15.25)", "-15250000", "USD"),
        (3, "FY2024-25", "FY2024-25", "period"),
        (3, "(USD 500)", None, "USD"),
        (3, "at least 25 MW", "25", "MW"),
        (3, "5-10 km", "5..10", "km"),
    ]
    for item in expected_facts:
        assert actual[item] >= 1, f"Missing expected fact: {item}"

    # Verify condition preservation on threshold and conservative null on prose aside.
    p1_limit = [f for f in facts if f.page_number == 1 and f.raw_value == "must not exceed 5%"][0]
    assert p1_limit.condition == "must not exceed"
    p3_aside = [f for f in facts if f.page_number == 3 and f.raw_value == "(USD 500)"][0]
    assert p3_aside.normalized_value is None
    assert p3_aside.unit == "USD"


def test_complex_layouts_multicolumn_rotated_multipage_table_and_diagram(tmp_path, monkeypatch):
    pdf_path = tmp_path / "complex_layouts.pdf"
    doc = pymupdf.open()
    try:
        # Page 1: Multi-column layout
        p1 = doc.new_page()
        p1.insert_text((50, 72), "Revenue USD 120 million\nMargin 14.5%")
        p1.insert_text((320, 72), "Expenses USD 85 million\nCapex INR 40 crore")

        # Page 2: 90-degree rotated page
        p2 = doc.new_page()
        p2.set_rotation(90)
        p2.insert_text((72, 72), "Rotated Output: 300 MWh")

        # Page 3: Multi-page table continuation
        p3 = doc.new_page()
        _draw_table(p3, [("Region", "Sales (USD million)"), ("North", "45.5"), ("South", "54.5")])

        # Page 4: Vector-only diagram (no text, no raster image) -> blank, no fabricated claims
        p4 = doc.new_page()
        p4.draw_rect(pymupdf.Rect(100, 100, 150, 220), color=(0, 0, 0), fill=(0.4, 0.4, 0.4))
        p4.draw_rect(pymupdf.Rect(180, 70, 230, 220), color=(0, 0, 0), fill=(0.4, 0.4, 0.4))

        # Page 5: Mixed native + scanned image
        p5 = doc.new_page()
        p5.insert_text((72, 60), "Schedule B")
        p5.insert_image(pymupdf.Rect(50, 110, 540, 260), stream=_png_bytes(["Liability USD 900"]))

        doc.save(pdf_path)
    finally:
        doc.close()

    def fake_recognize(page, config):
        if page.number == 4:  # 0-based page 5
            return "Schedule B\nLiability USD 900"
        raise RuntimeError("Empty OCR output")

    monkeypatch.setattr(ocr_mod, "recognize", fake_recognize)

    cfg = Config(
        database_path=tmp_path / "db" / "ledis.sqlite3",
        upload_dir=tmp_path / "uploads",
        extraction_parallel=False,
        ocr_enabled=True,
    )
    res = process_documents([pdf_path], collection_id="complex_col", config=cfg)
    assert res.coverage.pages_total == 5
    # Vector-only diagram page (page 4) triggers OCR and produces explicit failed status when OCR finds no text.
    assert res.coverage.pages_processed == 4
    assert res.coverage.pages_failed == 1

    reader = SqliteCollectionReader("complex_col", config=cfg)
    pages = {p.page_number: p for p in reader.iter_pages()}
    assert pages[1].extraction_method == "native"
    assert pages[2].extraction_method == "native"
    assert pages[4].status == "failed"
    assert pages[5].extraction_method == "native+ocr"

    facts = list(reader.iter_facts())
    assert any(f.page_number == 1 and f.unit == "USD" and Decimal(f.normalized_value) == Decimal("120000000") for f in facts)
    assert any(f.page_number == 2 and f.unit == "MWh" and Decimal(f.normalized_value) == Decimal("300") for f in facts)
    assert any(
        f.page_number == 3
        and f.metric == "Sales"
        and f.raw_value == "45.5"
        and f.unit == "USD"
        and Decimal(f.normalized_value) == Decimal("45500000")
        for f in facts
    )
    assert [f for f in facts if f.page_number == 4] == []  # No fabricated diagram facts
    assert any(f.page_number == 5 and f.unit == "USD" and Decimal(f.normalized_value) == Decimal("900") for f in facts)

# LEDIS Sprint 6 Validation Report

## 1. Datasets and Fixtures

No external real-world PDFs are stored in this repository. All accuracy, layout, and scale measurements below use controlled, deterministic synthetic fixtures generated with PyMuPDF (`pymupdf`) and Pillow (`PIL`), plus the existing controlled ground-truth fixture in [tests/fact_truth.json](file:///c:/Users/palar/OneDrive/Documents/LEDIS/tests/fact_truth.json):

- **Controlled lexical & context fixture** (`tests/fact_truth.json`): 13 prose expressions and 13 table/context cases.
- **Controlled 3-page financial PDF** (`tests/test_sprint6_validation.py`): Indian & international currency scaling (`INR crore`, `USD million`), percentages, basis points, threshold conditions (`must not exceed`), ranges (`USD 500,000 to USD 1 million`, `5-10 km`), table negatives (`(15.25)`), parenthetical prose asides (`(USD 500)`), ISO dates, and repeated `Page X of Y` headers.
- **Complex layout 5-page PDF** (`tests/test_sprint6_validation.py`): 2-column prose, 90° rotated page, bordered table, vector-only diagram page (rectangles, no text/raster), and mixed native+scanned page.
- **Multi-modal 4-page PDF with real Tesseract OCR** (`tests/test_sprint5_validation.py`): native prose, bordered `pdfplumber` table, scan-only image, and mixed `native+ocr` page.
- **Scalability workloads** (`benchmarks/scalability.py`): 200, 1,000, and 5,000 synthetic native-text pages (split across 2 PDFs per run), 200 bordered-table pages, and 20 scan-only pages using real Tesseract OCR.

## 2. Accuracy Methodology and Measured Results

- **Controlled lexical & context ground truth** (`python -m benchmarks.fact_preservation`):
  - Prose fixture: `matched=13`, `emitted=13`, `expected=13` (**100.00% precision**, **100.00% recall**).
  - Context fixture: `matched=13`, `emitted=13`, `expected=13`, `errors=0`.
- **End-to-end 3-page financial PDF** (`tests/test_sprint6_validation.py`):
  - All **14/14** expected facts (values, normalized `Decimal`/date/period/range strings, units, conditions, and 1-based page citations) were recovered and persisted via `SqliteCollectionReader` with `verification_status="unverified"` and `error_count=0`.
- **Complex layout & OCR validation**:
  - Multi-column prose, 90° rotated text, bordered tables, and repeated `Page X of Y` headers/footers were extracted with accurate 1-based page citations.
  - Vector-only diagram pages without readable text triggered OCR and produced explicit `status="failed"` with zero fabricated claims.

## 3. Scalability & Performance Measurements

Measured on Windows (Python 3.12, `extraction_parallel=True`, SQLite WAL mode). `coordinator_peak_kib` uses `tracemalloc` in the coordinator process only; it **excludes** spawned worker-process OS memory.

| Workload | Pages | Failed | Wall Time (s) | Throughput (pages/s) | Tables | Facts | Chunks | Coordinator Peak (KiB) | SQLite + WAL (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `native_200` | 200 | 0 | 3.414 | 58.58 | 0 | 1,000 | 200 | 1,095.4 | 0.62 |
| `native_1000` | 1,000 | 0 | 10.053 | 99.47 | 0 | 5,000 | 1,000 | 1,614.7 | 2.72 |
| `native_5000` | 5,000 | 0 | 78.104 | 64.02 | 0 | 25,000 | 5,000 | 7,684.8 | 13.37 |
| `table_heavy_200` | 200 | 0 | 4.337 | 46.11 | 200 | 1,400 | 200 | 1,481.9 | 0.82 |
| `ocr_20` (Tesseract) | 20 | 0 | 15.345 | 1.30 | 0 | 40 | 20 | 1,248.4 | 0.10 |

## 4. Confirmed Defects and Fixes

- **Sprint 6**: No new functional or integration defects surfaced in `engines/`, `repository/`, or `core/pipeline.py`.
- **Prior Sprint 4/5 remediations verified**: `P2-01` (rejecting reused `collection_id` with existing `upload_dir` snapshots) and `P3-01` (atomic `register_collection` transaction) remain verified.

## 5. Remaining Limitations

- **External real-world PDFs**: Accuracy on uncurated third-party PDFs (complex merged headers, borderless tables, multi-line split numbers, noisy scans) is not yet measured against an external corpus.
- **Diagram-only pages**: Vector-only diagrams without text or raster images trigger OCR and fail explicitly (`status="failed"`); diagram semantics are not interpreted.
- **`P2-02` (`FactLocation`)**: Character offsets and table cell coordinates remain stage-level outputs in `FactExtractionResult.locations` and are not persisted in SQLite (`schema.sql` unchanged).
- **Developer B scope**: `intelligence/` (hybrid retrieval, summarization, verification) and `app.py` remain unimplemented.

## 6. Reproduction Commands

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m benchmarks.fact_preservation
.venv\Scripts\python.exe -m benchmarks.scalability
```

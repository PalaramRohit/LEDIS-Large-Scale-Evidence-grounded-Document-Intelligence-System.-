# LEDIS Developer A Handover Guide

## 1. Backend Architecture and Completed Capabilities

Developer A's deterministic document-processing backend is complete and verified across Sprints 0–7:

- **Configuration & Contracts** ([core/config.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/core/config.py), [core/models.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/core/models.py)): Environment-backed `Config.from_env()` and frozen Pydantic v2 records (`DocumentRecord`, `PageRecord`, `TableRecord`, `FactRecord`, `ChunkRecord`, `ProcessingError`, `ProcessingCoverage`, `PipelineResult`).
- **Ingestion & Recovery** ([engines/ingestion.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/engines/ingestion.py)): SHA-256 document IDs, immutable PDF snapshots (`source.pdf` + `metadata.json`), duplicate detection, and `recover_documents`.
- **Parallel Extraction & OCR** ([engines/extraction.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/engines/extraction.py), [engines/ocr.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/engines/ocr.py)): Spawned `ProcessPoolExecutor` batch extraction with PyMuPDF native text, `pdfplumber` tables, and Tesseract OCR fallback.
- **Deterministic Fact Preservation** ([engines/fact_preservation.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/engines/fact_preservation.py), [engines/fact_rules.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/engines/fact_rules.py)): Offline `Decimal`-normalized numerical, currency, percentage, basis-point, date, period, threshold, and range extraction with table/native overlap suppression (`verification_status="unverified"`).
- **Page-Local Chunking** ([engines/chunking.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/engines/chunking.py)): Character-window chunking (`chunk_size=1200`, `chunk_overlap=150`) with deterministic UUID5 `chunk_id`s and `ChunkSpan` offsets, never crossing page or document boundaries.
- **Coverage Aggregation** ([engines/coverage.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/engines/coverage.py)): `compute_coverage` and `summarize_coverage` distinguishing full, partial (extraction-stage errors only), and failed pages without double counting.
- **SQLite Persistence & Reader** ([repository/database.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/repository/database.py), [repository/sqlite.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/repository/sqlite.py)): Single-writer `SqliteRepository` (WAL, `STRICT` tables, foreign keys, atomic `register_collection` and `replace_page_bundles`) and streaming `SqliteCollectionReader`.
- **Pipeline Coordinator** ([core/pipeline.py](file:///c:/Users/palar/OneDrive/Documents/LEDIS/core/pipeline.py)): `process_documents` for new collections and `resume_collection` for interrupted/failed/partial page recovery.

## 2. Installation and Execution Commands

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:LEDIS_DATABASE_PATH = Join-Path $env:LOCALAPPDATA 'LEDIS/ledis.sqlite3'
python -m repository.database
python -m pytest -q
```

- On Windows, set `LEDIS_TESSERACT_CMD` if Tesseract 5 is outside `.venv\Tesseract-OCR\tesseract.exe` or `PATH`.
- Keep `LEDIS_DATABASE_PATH`, uploads, processed outputs, and indexes outside OneDrive or cloud-synced directories.

## 3. Public API Signatures and Usage Examples

```python
from core.config import Config
from core.pipeline import process_documents, resume_collection
from repository.sqlite import SqliteCollectionReader

cfg = Config.from_env()
result = process_documents(["report.pdf", "annex.pdf"], collection_id="review_01", config=cfg)

# Optional recovery for failed or interrupted pages:
if result.coverage.pages_failed > 0 or result.coverage.pages_pending > 0:
    result = resume_collection("review_01", retry_failed=True, retry_partial=False, config=cfg)
```

## 4. Developer B Integration Instructions

1. Import `CollectionReader` from `repository.contracts` and `SqliteCollectionReader` from `repository.sqlite`.
2. Type `intelligence/` consumers against `CollectionReader` rather than raw SQLite connections:

```python
from engines.coverage import summarize_coverage
from repository.contracts import CollectionReader
from repository.sqlite import SqliteCollectionReader

def load_collection_context(collection_id: str, config=None) -> None:
    reader: CollectionReader = SqliteCollectionReader(collection_id, config=config)
    coverage = reader.get_coverage()
    summary = summarize_coverage(reader.iter_documents(), reader.iter_pages(), reader.iter_errors())
    for chunk in reader.iter_chunks():
        source_page = reader.get_page(chunk.document_id, chunk.page_number)
        # Index chunk.text with (chunk.collection_id, chunk.document_id, chunk.page_number, chunk.chunk_id)
    for fact in reader.iter_facts():
        # All deterministic facts start with verification_status == "unverified"
        ...
```

3. Keep `ProcessPoolExecutor` calls inside `if __name__ == "__main__":` when launching from Streamlit scripts.
4. Add `streamlit`, `openai`, `faiss-cpu`, `rank-bm25`, `pandas`, and `plotly` to `requirements.txt` only when implementing `intelligence/` and `app.py`.

## 5. Database and Evidence Access Patterns

- **Streaming reads**: `SqliteCollectionReader` (`iter_documents`, `iter_pages`, `iter_tables`, `iter_facts`, `iter_chunks`, `iter_errors`) streams rows in 256-row cursor batches without loading entire collections into memory.
- **Targeted citation lookup**: Use `reader.get_page(document_id, page_number)` (raises `KeyError` if absent) and `document_id=` filters on `iter_pages`, `iter_tables`, `iter_facts`, and `iter_chunks`.
- **Single-writer rule**: Only the coordinator writes SQLite via `SqliteRepository` (`_WRITER_LOCK` + `BEGIN IMMEDIATE`). Developer B's readers operate concurrently under WAL mode.

## 6. Accuracy and Performance Summary

From [docs/VALIDATION_REPORT.md](file:///c:/Users/palar/OneDrive/Documents/LEDIS/docs/VALIDATION_REPORT.md) (controlled synthetic fixtures, Windows Python 3.12):

- **Controlled ground-truth accuracy**: `13/13` prose + `13/13` context (`100.00%` precision & recall on `tests/fact_truth.json`); `14/14` expected facts on the 3-page financial PDF (`tests/test_sprint6_validation.py`).
- **Throughput (`extraction_parallel=True`)**:
  - `native_200`: `3.414s` (`58.58 pages/s`), DB `0.62 MiB`.
  - `native_1000`: `10.053s` (`99.47 pages/s`), DB `2.72 MiB`.
  - `native_5000`: `78.104s` (`64.02 pages/s`), coordinator `tracemalloc` peak `7,684.8 KiB`, DB `13.37 MiB`.
  - `table_heavy_200`: `4.337s` (`46.11 pages/s`), `200` tables, `1,400` facts, DB `0.82 MiB`.
  - `ocr_20` (Tesseract): `15.345s` (`1.30 pages/s`), `40` facts, DB `0.10 MiB`.

## 7. Known Limitations and Ownership Boundaries

- **Ownership**: Developer A owns `core/`, `engines/`, and `repository/`. Developer B owns `intelligence/` and `app.py`. Shared `core/models.py` and `repository/schema.sql` require coordination before modification.
- **External real-world PDFs**: Accuracy on uncurated third-party PDFs remains unmeasured.
- **Diagram-only pages**: Vector-only diagrams without readable text or raster images fail OCR explicitly (`status="failed"`); diagram semantics are not interpreted.
- **`P2-02` (`FactLocation`)**: Character offsets and table cell coordinates remain stage-level outputs in `FactExtractionResult.locations` and are not persisted in SQLite.

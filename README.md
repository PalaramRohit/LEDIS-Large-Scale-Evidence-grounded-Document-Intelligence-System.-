# LEDIS

Large-Scale, Evidence-Grounded Document Intelligence System

Sprint 0–7 complete Developer A's deterministic document-processing backend:
[PDF ingestion](docs/INTEGRATION_CONTRACT.md#pdf-ingestion),
[parallel extraction](docs/INTEGRATION_CONTRACT.md#parallel-extraction),
[deterministic fact preservation](docs/INTEGRATION_CONTRACT.md#deterministic-fact-preservation),
page-local chunking, coverage aggregation, SQLite persistence (`SqliteCollectionReader`),
and the synchronous pipeline (`process_documents` / `resume_collection`).
Developer B's `intelligence/` modules and Streamlit dashboard (`app.py`) remain pending.

## Quick start

Use Python 3.11+ with SQLite 3.38+ and JSON functions. From the project root,
create a virtual environment with `python -m venv .venv`. Activate it with
`.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on Linux.
Use `python3` for environment creation if required on Linux.

```sh
python -m pip install -r requirements.txt
python -m pytest -q
python -m repository.database
```

The last command prints the initialized database path. It is safe to repeat.
Tests use temporary databases and generate PDF fixtures with PyMuPDF.
No API key, external PDF, OCR engine or network service is needed to run them.

## Configuration

[.env.example](.env.example) lists all variables. Export them in the shell or
configure the IDE environment. Files named `.env` are not loaded automatically.
`Config.from_env()` applies nonempty settings over defaults. `Config()` uses
defaults and explicit arguments only. Relative paths resolve from the project
root. Initialization creates the database parent directory on demand.

Use a local, unsynced database path, especially if the checkout is in OneDrive.
Set it before initialization, for example in PowerShell

```powershell
$env:LEDIS_DATABASE_PATH = Join-Path $env:LOCALAPPDATA 'LEDIS/ledis.sqlite3'
```

or on Linux

```sh
export LEDIS_DATABASE_PATH="$HOME/.local/share/ledis/ledis.sqlite3"
```

Keep uploads, processed output and indexes private as well. Never share a live
SQLite database or its WAL files through a sync service.

## OCR setup

Install the Python requirements inside the project virtual environment.
The pytesseract wrapper needs a separate Tesseract executable and language
data. Native text and pdfplumber tables work without that executable.
See the [Tesseract installation guide](https://tesseract-ocr.github.io/tessdoc/Installation.html).

On Windows, install Tesseract 5 with the English language data using the
UB Mannheim installer linked in the guide. If the installation directory is
outside PATH, point PowerShell at the installed executable.

```powershell
$env:LEDIS_TESSERACT_CMD = Join-Path $env:ProgramFiles 'Tesseract-OCR/tesseract.exe'
& $env:LEDIS_TESSERACT_CMD --list-langs
```

An explicit command takes precedence. With the variable unset, LEDIS first
checks for `Tesseract-OCR/tesseract.exe` in the active Windows virtual
environment, then uses PATH. The review environment used a local copy of
the [UB Mannheim 5.4.0.20240606 release](https://github.com/UB-Mannheim/tesseract/releases/tag/v5.4.0.20240606)
verified against the [WinGet SHA-256 manifest](https://github.com/microsoft/winget-pkgs/blob/master/manifests/u/UB-Mannheim/TesseractOCR/5.4.0.20240606/UB-Mannheim.TesseractOCR.installer.yaml).
This native executable and its language data are outside version control.
Recreating a virtual environment requires making Tesseract available again.

On Debian or Ubuntu, install the engine and English data.

```sh
sudo apt install tesseract-ocr tesseract-ocr-eng
tesseract --list-langs
```

Set `LEDIS_OCR_LANGUAGE` to an installed language code or combination such as
`eng+hin`. Run `python -m pytest -m ocr_integration -rs` to check real OCR.
These tests skip when the executable is unavailable. The remaining OCR tests
use generated images and simulated responses or explicit failure conditions.

## Extraction benchmark

Run `python -m benchmarks.extraction` from the project root. The script
generates two 500-page native-text PDFs in temporary storage, checks source
order, then reports elapsed time and throughput for sequential and four-worker
extraction. The timed runs include table detection and pool startup/shutdown.
Generation and ingestion are excluded. This workload has no scans or tables.

### Sprint 2 validation

Two Windows runs with Python 3.12.10 and 32-page batches processed all 1,000
pages with zero partial or failed outcomes.

| Run | Sequential time | Sequential pages/s | Four-worker time | Parallel pages/s | Speedup |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 37.695 s | 26.53 | 15.453 s | 64.71 | 2.439x |
| 2 | 27.174 s | 36.80 | 15.762 s | 63.44 | 1.724x |

These timings measure only synthetic native-text extraction. They exclude
OCR and end-to-end AI processing. A separate Windows validation used real
Tesseract with English data on generated scan-only and mixed pages. It
recovered `ACCOUNT TOTAL 742`, `1234.56` and `2025-12-31` and preserved the
mixed page's native header once. This checks controlled examples only.
Real-world OCR accuracy and throughput remain unmeasured.

A Streamlit 1.68.0 AppTest smoke test ran a temporary guarded script twice
with two spawned workers and four one-page batches. Both runs returned pages
in order with no remaining child processes. Keep pool invocation inside the
main guard when integrating extraction. This check covers the script runner
and rerun behavior only. Streamlit is optional for the extraction library.

## Fact preservation benchmark

Run `python -m benchmarks.fact_preservation` to score the small labeled
fixture and separately time 1,000 synthetic pages with overlapping table
rows in 25-page batches. The timer excludes input generation, PDF extraction
and storage. The fixture compares exact raw expressions, normalized values,
units and conditions with multiplicity. A separate context score also checks
metrics, periods, verbatim evidence, cell coordinates and native text spans.
These small fixtures measure only the labeled examples. Repeat the benchmark
on the same machine to assess run-to-run variation.

## Later dependencies

The frozen stack adds Streamlit, OpenAI,
faiss-cpu, rank-bm25, pandas and Plotly as their modules are implemented.
Keep `OPENAI_API_KEY` in the environment and select an
`LEDIS_OPENAI_MODEL` before implementing API calls.

## Developer handoff

- [Developer A handover](docs/HANDOVER.md) summarizes backend APIs, SQLite access, and Developer B integration.
- [Validation report](docs/VALIDATION_REPORT.md) records controlled accuracy and scalability benchmarks.
- [Integration contract](docs/INTEGRATION_CONTRACT.md) describes record fields,
  citation keys, example usage and callable APIs.
- [Architecture](docs/ARCHITECTURE.md) describes ownership and persistence.
- [Engineering instructions](AGENTS.md) apply across sprints.

# LEDIS

Large-Scale, Evidence-Grounded Document Intelligence System

Sprint 0 provides shared Python contracts, configuration and SQLite initialization
for processing large document collections. The dashboard, pipeline execution,
repository reads and writes for corpus records, and processing engines are pending.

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
Tests use temporary databases. Only Pydantic v2 and pytest are needed for this
sprint. No API key, PDF, OCR engine or network service is needed to run the tests.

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

## Later dependencies

The frozen stack adds Streamlit, PyMuPDF, pdfplumber, pytesseract, OpenAI,
faiss-cpu, rank-bm25, pandas and Plotly as their modules are implemented.
Tesseract OCR is a separate system executable. Install it and the required
language data before enabling OCR processing. Set `LEDIS_TESSERACT_CMD` to its
executable path if it is outside PATH, and set `LEDIS_OCR_LANGUAGE` to installed
language codes. Keep `OPENAI_API_KEY` in the environment and select an
`LEDIS_OPENAI_MODEL` before implementing API calls.

## Developer handoff

- [Integration contract](docs/INTEGRATION_CONTRACT.md) describes record fields,
  citation keys, example usage and which APIs are callable today.
- [Architecture](docs/ARCHITECTURE.md) describes ownership and persistence.
- [Engineering instructions](AGENTS.md) apply across sprints.

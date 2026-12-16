"""SQLite connection policy and atomic schema initialization."""

import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock

from core.config import Config
from core.exceptions import DatabaseInitializationError

_SCHEMA = Path(__file__).with_name("schema.sql")
_WRITER_LOCK = Lock()


def _connect(path: Path) -> sqlite3.Connection:
    """Enable connection-local integrity checks for every repository connection."""
    connection = sqlite3.connect(path, timeout=10)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_keys").fetchone() != (1,):
            raise sqlite3.DatabaseError("SQLite foreign keys unavailable")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def initialize_database(config: Config | None = None) -> Path:
    """Create or reopen a local file database without clearing existing records."""
    path = (config or Config.from_env()).database_path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        schema = _SCHEMA.read_text(encoding="utf-8")
        with _WRITER_LOCK, closing(_connect(path)) as connection:
            if connection.execute("PRAGMA journal_mode = WAL").fetchone() != ("wal",):
                raise sqlite3.DatabaseError("WAL unavailable for this database")
            # executescript commits any pending transaction before running the script.
            # Begin inside it so SQLite reserves the writer until commit or rollback.
            with connection:
                connection.executescript("BEGIN IMMEDIATE;\n" + schema)
    except (OSError, sqlite3.Error) as exc:
        raise DatabaseInitializationError(f"Cannot initialize {path}: {exc}") from exc
    return path


if __name__ == "__main__":
    print(initialize_database())

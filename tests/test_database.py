"""Exercise real file databases with the repository's connection policy."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from core.config import Config
from core.exceptions import DatabaseInitializationError
from repository import database


@pytest.fixture
def config(tmp_path):
    return Config(database_path=tmp_path / "db" / "test.sqlite3")


@pytest.fixture
def db(config):
    with closing(database._connect(database.initialize_database(config))) as connection:
        connection.execute("INSERT INTO collections(collection_id) VALUES ('a'), ('b')")
        connection.execute("INSERT INTO documents VALUES ('a','doc','a.pdf',2), ('b','doc','b.pdf',1)")
        connection.execute("INSERT INTO pages VALUES ('a','doc',1,'processed','abc','native')")
        connection.commit()
        yield connection


def test_repeat_initialization_preserves_data(db, config):
    assert database.initialize_database(config) == config.database_path
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"collections", "documents", "pages", "extracted_tables",
                      "facts", "chunks", "processing_errors"}
    assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert db.execute("SELECT text FROM pages").fetchone() == ("abc",)
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_page_linked_rows(db):
    db.execute("INSERT INTO pages VALUES ('a','doc',2,'failed','','ocr')")
    db.execute("INSERT INTO processing_errors VALUES ('a','e','doc',2,'ocr','timeout')")
    db.execute("INSERT INTO processing_errors VALUES ('a','f',NULL,NULL,'run','interrupted')")
    db.execute("""INSERT INTO facts
        (collection_id, document_id, page_number, fact_id, evidence_text, raw_value,
         normalized_value, extraction_method)
        VALUES ('a','doc',1,'f','EUR 20.00','20.00','20.00','deterministic')""")
    db.execute("INSERT INTO chunks VALUES ('a','doc',1,'c',0,'abc')")
    db.execute("""INSERT INTO extracted_tables VALUES ('a','doc',1,'t','[["abc",null]]','native')""")
    assert db.execute("SELECT normalized_value, verification_status FROM facts").fetchone() == (
        "20.00", "unverified"
    )
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("sql", [
    "INSERT INTO pages VALUES ('a','doc',0,'processed','','native')",
    "INSERT INTO pages VALUES ('a','doc',1,'failed','','ocr')",
    "INSERT INTO pages VALUES ('a','other',1,'processed','','native')",
    "INSERT INTO chunks VALUES ('b','doc',1,'c',0,'abc')",
    "INSERT INTO extracted_tables VALUES ('a','doc',2,'t','[[1]]','native')",
    "INSERT INTO extracted_tables VALUES ('a','doc',1,'t','{}','native')",
    """INSERT INTO facts (collection_id,document_id,page_number,fact_id,evidence_text,
       raw_value,extraction_method) VALUES ('a','other',1,'f','abc','abc','native')""",
    "INSERT INTO processing_errors VALUES ('a','e',NULL,1,'ocr','timeout')",
    "INSERT INTO processing_errors VALUES ('a','e','other',NULL,'ocr','timeout')",
    "INSERT INTO processing_errors VALUES ('a','e','doc',2,'ocr','timeout')",
])
def test_invalid_rows_are_rejected(db, sql):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(sql)


def test_concurrent_initialization(config):
    with ThreadPoolExecutor(max_workers=3) as pool:
        paths = list(pool.map(database.initialize_database, [config] * 3))
    assert paths == [config.database_path] * 3


def test_failed_schema_rolls_back(config, monkeypatch, tmp_path):
    broken = tmp_path / "broken.sql"
    broken.write_text("CREATE TABLE partial(id INTEGER); INVALID SQL;", encoding="utf-8")
    monkeypatch.setattr(database, "_SCHEMA", broken)
    with pytest.raises(DatabaseInitializationError):
        database.initialize_database(config)
    with closing(database._connect(config.database_path)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []

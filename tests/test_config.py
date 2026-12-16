"""Configuration tests with no reliance on local credentials."""

import pytest
from pydantic import ValidationError

from core.config import ROOT, Config


def test_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    cfg = Config.from_env({
        "LEDIS_DATABASE_PATH": "work/test.db",
        "LEDIS_INDEX_DIR": str(tmp_path),
        "LEDIS_MAX_WORKERS": "2",
        "LEDIS_OCR_ENABLED": "false",
        "OPENAI_API_KEY": "test-only",
    })
    assert cfg.database_path == ROOT / "work" / "test.db"
    assert cfg.index_dir == tmp_path.resolve()
    assert cfg.max_workers == 2
    assert cfg.ocr_enabled is False
    assert cfg.openai_api_key.get_secret_value() == "test-only"
    assert "test-only" not in repr(cfg) + cfg.model_dump_json()
    assert Config.from_env({}).openai_api_key is None


@pytest.mark.parametrize("settings", [
    {"max_workers": 0}, {"chunk_size": 10, "chunk_overlap": 10},
    {"chunk_overlap": -1}, {"openai_max_concurrency": 0}, {"ocr_dpi": 0},
    {"extraction_batch_size": 0}, {"ocr_image_fraction": 1.2}, {"ocr_min_chars": -1},
    {"ocr_timeout_seconds": 0}, {"ocr_max_pixels": 0},
])
def test_invalid_settings(settings):
    with pytest.raises(ValidationError):
        Config(**settings)

"""Central settings. Loading configuration has no filesystem side effects."""

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[1]


def _tesseract_command() -> str:
    """Prefer a local Windows virtual environment install when present."""
    local = Path(sys.prefix) / "Tesseract-OCR" / "tesseract.exe"
    if os.name == "nt" and sys.prefix != sys.base_prefix and local.is_file():
        return str(local)
    return "tesseract"


class Config(BaseModel):
    """Explicit overrides or environment-backed settings for one processing run."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)

    database_path: Path = Path("data/ledis.sqlite3")
    upload_dir: Path = Path("data/uploads")
    processed_dir: Path = Path("data/processed")
    index_dir: Path = Path("data/indexes")
    max_workers: int = Field(default=min(os.cpu_count() or 1, 4), ge=1)
    extraction_batch_size: int = Field(default=32, ge=1)
    extraction_parallel: bool = True
    ocr_enabled: bool = True
    tesseract_cmd: str = Field(default_factory=_tesseract_command, pattern=r"\S")
    ocr_language: str = Field(default="eng", pattern=r"\S")
    ocr_dpi: int = Field(default=300, ge=1)
    ocr_min_chars: int = Field(default=20, ge=1)
    ocr_image_fraction: float = Field(default=0.35, gt=0, le=1)
    ocr_timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)
    ocr_max_pixels: int = Field(default=16_000_000, ge=1)
    chunk_size: int = Field(default=1200, ge=1)
    chunk_overlap: int = Field(default=150, ge=0)
    openai_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    openai_model: str | None = Field(default=None, pattern=r"\S")
    openai_timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)
    openai_max_concurrency: int = Field(default=4, ge=1)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    @field_validator("database_path", "upload_dir", "processed_dir", "index_dir")
    @classmethod
    def project_path(cls, value: Path) -> Path:
        """Resolve relative paths consistently even when launched elsewhere."""
        return (ROOT / value.expanduser()).resolve()

    @model_validator(mode="after")
    def validate_overlap(self) -> Self:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return self

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        """Read LEDIS_* settings and the standard OPENAI_API_KEY variable."""
        source = os.environ if env is None else env
        values = {}
        for field in cls.model_fields:
            name = "OPENAI_API_KEY" if field == "openai_api_key" else f"LEDIS_{field.upper()}"
            if value := source.get(name):
                values[field] = value
        return cls.model_validate(values)

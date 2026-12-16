"""Public orchestration boundary reserved for subsequent sprints."""

from collections.abc import Iterable
from pathlib import Path

from core.config import Config
from core.models import PipelineResult


def process_documents(
    file_paths: Iterable[str | Path],
    *,
    collection_id: str | None = None,
    config: Config | None = None,
) -> PipelineResult:
    """Plan one new collection and return its persisted processing summary.

    Sprint 0 defines the signature only. See docs/INTEGRATION_CONTRACT.md.
    """
    raise NotImplementedError("Document processing is outside Sprint 0")

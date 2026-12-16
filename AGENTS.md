# Working on LEDIS

- Implement and test one sprint at a time. Run `python -m pytest` before handoff.
- Follow SOLID principles. Separate orchestration, extraction, persistence,
  intelligence and UI. Keep dependencies minimal and avoid circular imports.
- Use type hints and meaningful docstrings for public interfaces.
- Keep shared contracts stable. Coordinate changes to models, schema and API
  with both developers and update tests and docs together.
- Coordinate before modifying another developer's modules. Developer A owns
  the foundation, engines and repository. Developer B owns intelligence and
  final dashboard integration.
- Preserve exact source evidence, document IDs and original 1-based page
  references. Leave unknown context unset. Never silently discard failed pages.
- Measure processing coverage separately from fact recall. Never claim fact
  completeness without measurement.
- Only the coordinator writes SQLite. Workers return data and errors.
- Never commit secrets, uploads, processed documents, generated indexes or
  runtime databases, including SQLite sidecar files.

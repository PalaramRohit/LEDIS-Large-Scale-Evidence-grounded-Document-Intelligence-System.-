"""Shared exceptions for foundation operations."""


class DatabaseInitializationError(RuntimeError):
    """The database directory, SQLite connection or schema setup failed."""

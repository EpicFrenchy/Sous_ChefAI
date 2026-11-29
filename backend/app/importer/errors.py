"""Import failures with a stable code and a message fit for the user."""

from __future__ import annotations


class ImportRejected(Exception):
    """The import cannot proceed. ``code`` is stable (API clients switch on it)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

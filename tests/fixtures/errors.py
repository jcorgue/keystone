"""
Helpers to read validation errors and warnings, so tests assert on their data instead of their wording.
"""

from typing import Any

import pytest
from pydantic import ValidationError


def validation_errors(error: ValidationError) -> list[tuple[tuple[int | str, ...], str, dict[str, Any] | None]]:
    """
    Return the location, type and context of every error in a ValidationError, e.g.
    `[(("storage",), "disk_not_found", {"disk": "/dev/sda"})]`. The context is None for errors without data.
    """
    return [(e["loc"], e["type"], e.get("ctx")) for e in error.errors()]


def warnings_of[W: Warning](record: pytest.WarningsRecorder, category: type[W]) -> list[W]:
    """
    Return the warnings of `category` in a `pytest.warns` record, typed, so tests read their data.
    """
    return [w.message for w in record if isinstance(w.message, category)]

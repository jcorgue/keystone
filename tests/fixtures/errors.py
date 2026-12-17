"""
Helpers to read validation errors, so tests assert on their data instead of their wording.
"""

from typing import Any

from pydantic import ValidationError


def validation_errors(error: ValidationError) -> list[tuple[tuple[int | str, ...], str, dict[str, Any] | None]]:
    """
    Return the location, type and context of every error in a ValidationError, e.g.
    `[(("disks",), "disk_not_found", {"disk": "/dev/sda"})]`. The context is None for errors without data.
    """
    return [(e["loc"], e["type"], e.get("ctx")) for e in error.errors()]

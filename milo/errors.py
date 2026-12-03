"""The shared error body for Milo."""

from __future__ import annotations

from typing import Any


def failure(status: int, code: str, message: str) -> tuple[int, dict[str, Any]]:
    """The shared error body. ``issues`` is empty until a call reports several."""
    return status, {"error": {"code": code, "message": message, "issues": []}}

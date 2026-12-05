"""Shared strict, whitespace-trimming text type for API payloads."""

from typing import Annotated

from pydantic import StringConstraints


CleanStr = Annotated[str, StringConstraints(strict=True, strip_whitespace=True)]


def normalize_project_lifecycle(value: object) -> object:
    if not isinstance(value, str):
        return value
    return value.strip().lower().replace(" ", "_").replace("-", "_")

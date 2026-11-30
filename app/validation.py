"""Shared strict, whitespace-trimming text type for API payloads."""

from typing import Annotated

from pydantic import StringConstraints


CleanStr = Annotated[str, StringConstraints(strict=True, strip_whitespace=True)]

"""Dynamic option sources for `options_from` fields (`GET /api/options/<source>`)."""

from __future__ import annotations

from typing import Any

from .stages import StageSource
from .util import ApiError


async def get_options(source: str, stages: StageSource) -> dict[str, Any]:
    if source == "stages":
        return await stages.options()
    raise ApiError(404, f"unknown option source {source!r}")

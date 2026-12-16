"""Dynamic option sources for `options_from` fields (`GET /api/options/<source>`)."""

from __future__ import annotations

from typing import Any

from .resource import ResourceIndex
from .stages import StageSource
from .util import ApiError


async def get_options(source: str, stages: StageSource, resource: ResourceIndex) -> dict[str, Any]:
    if source == "stages":
        return await stages.options()
    if source == "operators":
        return await resource.operators()
    raise ApiError(404, f"unknown option source {source!r}")

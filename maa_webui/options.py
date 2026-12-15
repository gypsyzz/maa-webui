"""Dynamic option sources for `options_from` fields (`GET /api/options/<source>`)."""

from __future__ import annotations

from typing import Any

from .resource import ResourceIndex
from .util import ApiError


async def get_options(source: str, resource: ResourceIndex) -> dict[str, Any]:
    if source == "stages":
        # Stage codes: event stages from resource/tasks/Stages first, then resource/stages.json.
        codes = await resource.stages()
        return {"options": [{"value": code, "label": code} for code in codes]}
    raise ApiError(404, f"unknown option source {source!r}")

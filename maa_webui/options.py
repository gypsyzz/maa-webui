"""Dynamic option sources for `options_from` fields (`GET /api/options/<source>`)."""

from __future__ import annotations

import asyncio
from typing import Any

from .resource import ResourceIndex, is_item_number
from .stages import StageSource
from .util import ApiError

# Items no stage drops, left out of 指定材料 as by the GUI (FightTaskUserControlModel._excludedValues, v6.23.4): dual
# chips, permits, certificates, building materials, the exercise voucher, originium, the chip catalyst and the six
# gold materials of the workshop.
NOT_DROPPED: frozenset[str] = frozenset(
    {
        "3213", "3223", "3233", "3243", "3253", "3263", "3273", "3283",
        "7001", "7002", "7003", "7004",
        "4004", "4005",
        "3105", "3131", "3132", "3133",
        "6001",
        "3141", "4002",
        "32001",
        "30115", "30125", "30135", "30145", "30155", "30165",
    }
)  # fmt: skip


def item_options(resource: ResourceIndex) -> dict[str, Any]:
    """`items` (DESIGN 6.7): what 指定材料 offers, as the GUI's list: every numeric item id of the resource's item_index.json
    but those no stage drops, in the order of their ids as text, named in both languages of the page (Chinese from the
    base resource, English from YoStarEN's, as the stage source names its drops). `available` is false without items."""
    zh, _ = resource.item_index_sync("Official")
    en, _ = resource.item_index_sync("YoStarEN")
    options = []
    for item in sorted(zh.keys() | en.keys()):
        if not is_item_number(item) or item in NOT_DROPPED:
            continue
        name_zh = zh.get(item) or en.get(item) or item
        options.append({"value": item, "label": {"zh": name_zh, "en": en.get(item) or name_zh}})
    return {"options": options, "available": bool(options)}


async def get_options(source: str, stages: StageSource, resource: ResourceIndex) -> dict[str, Any]:
    if source == "stages":
        return await stages.options()
    if source == "operators":
        return await resource.operators()
    if source == "items":
        return await asyncio.to_thread(item_options, resource)
    raise ApiError(404, f"unknown option source {source!r}")

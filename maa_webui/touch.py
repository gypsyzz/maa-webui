"""Taps, swipes and the back key on the device from the screenshot panel (DESIGN 9.3). Off unless MAA_WEBUI_TOUCH=1.

`adb shell` joins its arguments into one command line that the device's shell parses, so the command is built only
from fixed words and integers that have been checked here."""

from __future__ import annotations

from typing import Any

from .util import ApiError, ValidationError, is_int

KEYCODES = {"back": 4}  # KEYCODE_BACK; no other key, no text input
DURATION_MS = (50, 3000)
FIELDS: dict[str, tuple[str, ...]] = {"tap": ("x", "y"), "swipe": ("x1", "y1", "x2", "y2", "duration_ms"), "key": ("key",)}
NO_PICTURE = "no screenshot has been taken yet; take one first (positions are checked against its size)"


def input_words(body: dict[str, Any], size: tuple[int, int] | None) -> list[str]:
    """The words after `adb shell` for a POST /api/touch body: `input tap X Y`, `input swipe X1 Y1 X2 Y2 MS` or
    `input keyevent 4`. Positions must lie inside `size`, the (width, height) of the last captured picture."""
    action = body.get("action")
    if not isinstance(action, str) or action not in FIELDS:
        raise ValidationError("action must be tap, swipe or key", "action")
    names = FIELDS[action]
    for name in body:
        if name != "action" and name not in names:
            raise ValidationError(f"unknown field {name} for {action}", name)
    for name in names:
        if name not in body:
            raise ValidationError(f"{name} is required for {action}", name)
    if action == "key":
        key = body["key"]
        if not isinstance(key, str) or key not in KEYCODES:
            raise ValidationError("key must be back", "key")
        return ["input", "keyevent", str(KEYCODES[key])]
    for name in names:
        if not is_int(body[name]):
            raise ValidationError(f"{name} must be an integer", name)
    if action == "swipe":
        low, high = DURATION_MS
        if not low <= body["duration_ms"] <= high:
            raise ValidationError(f"duration_ms must be from {low} to {high}", "duration_ms")
    if size is None:
        raise ApiError(409, NO_PICTURE)
    width, height = size
    for name in names:
        if name == "duration_ms":
            continue
        limit = width if name.startswith("x") else height
        if not 0 <= body[name] < limit:
            raise ValidationError(f"{name} must be from 0 to {limit - 1} (the screenshot is {width}x{height})", name)
    if action == "tap":
        return ["input", "tap", str(body["x"]), str(body["y"])]
    return ["input", "swipe", *(str(body[name]) for name in names)]

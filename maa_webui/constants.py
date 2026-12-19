"""Enumerations shared by the store, the catalog and the renderer."""

from __future__ import annotations

# maa-cli task types, in maa-cli's order (crates/maa-types/src/task_type.rs).
TASK_TYPES: tuple[str, ...] = (
    "StartUp",
    "CloseDown",
    "Fight",
    "Recruit",
    "Infrast",
    "Mall",
    "Award",
    "Roguelike",
    "Copilot",
    "SSSCopilot",
    "ParadoxCopilot",
    "Depot",
    "OperBox",
    "Reclamation",
    "Custom",
    "SingleStep",
    "VideoRecognition",
    "SwitchTheme",
    "OperProgress",
    "StrongholdProtocol",
)

# Task types of the web UI itself (DESIGN 7.2), rendered into maa-cli tasks; each with the maa-cli types it needs.
WEBUI_TASK_TYPES: dict[str, tuple[str, ...]] = {"StockCraft": ("Depot", "Custom")}
# What a queue may hold: maa-cli's types and the web UI's own.
QUEUE_TASK_TYPES: tuple[str, ...] = (*TASK_TYPES, *WEBUI_TASK_TYPES)

CONNECTION_PRESETS: tuple[str, ...] = ("ADB", "Waydroid")
TOUCH_MODES: tuple[str, ...] = ("ADB", "MiniTouch", "MaaTouch", "MaaFwAdb")
CLIENT_TYPES: tuple[str, ...] = ("Official", "Bilibili", "txwy", "YoStarEN", "YoStarJP", "YoStarKR")
# 任务完成后 (DESIGN 3, 5): nothing, close the game, or stop the device (a container or Waydroid) when the list has ended.
POST_ACTIONS: tuple[str, ...] = ("none", "exit_game", "exit_container")
UI_LANGS: tuple[str, ...] = ("zh", "en")
UI_THEMES: tuple[str, ...] = ("system", "light", "dark")
TIMER_COUNT = 8

# A task's `weekdays` (DESIGN section 4): ISO weekday numbers, 1 = Monday … 7 = Sunday. New tasks get all seven.
WEEKDAYS: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)

# First-start queue (DESIGN section 4): type and enabled flag.
DEFAULT_QUEUE: tuple[tuple[str, bool], ...] = (
    ("StartUp", True),
    ("Fight", True),
    ("Recruit", True),
    ("Infrast", True),
    ("Mall", True),
    ("Award", True),
    ("Roguelike", False),
    ("Reclamation", False),
)

# No kind shows raw JSON (DESIGN 6.1): a value the form cannot express is shown as plain text and kept as it is.
FIELD_KINDS: tuple[str, ...] = ("bool", "int", "float", "duration", "string", "text", "enum", "multi", "ordered_multi", "list", "int_list", "oper_plans", "oper_skills", "oper_support", "drops", "readonly")
OPTION_KINDS: tuple[str, ...] = ("enum", "multi", "ordered_multi")
# Kinds of a list of operators, each with the operator source (DESIGN 6.5, 6.6).
OPERATOR_KINDS: tuple[str, ...] = ("oper_plans", "oper_skills", "oper_support")
OPTION_SOURCES: tuple[str, ...] = ("stages", "operators", "items")
# Pieces of information a task's form may show (a schema's `info`, DESIGN 6.1; `GET /api/info/<name>`).
INFO_SOURCES: tuple[str, ...] = ("permits",)
# The pages that list 牛杂 entries (DESIGN 6.2, 11): a category names its page; 牛杂 when it names none. Each page keeps
# its selected entry under its own key of `config.niuza`.
NIUZA_PAGES: tuple[str, ...] = ("niuza", "battle")
SELECTED_KEYS: dict[str, str] = {"niuza": "selected", "battle": "selected_battle"}
MINIGAME_BUILDS: tuple[str, ...] = ("plain", "event_shop", "auto_raise_potential", "secret_front", "material_synthesis", "task", "copilot")
# The maa-cli task types of 抄作业 Copilot (DESIGN 7.3), each a 牛杂 entry of `build: copilot`.
COPILOT_TYPES: tuple[str, ...] = ("Copilot", "SSSCopilot", "ParadoxCopilot")
# Update targets: the maa-cli commands of each, run in order in one run (a failed command does not stop the next).
# `all` is what the automatic update runs: maa-cli itself, then MaaCore and the resource (`maa update` does both).
UPDATE_TARGETS: dict[str, tuple[tuple[str, ...], ...]] = {
    "hot-update": (("hot-update",),),
    "core": (("update",),),
    "cli": (("self", "update"),),
    "all": (("self", "update"), ("update",)),
}
UPDATE_INTERVAL_HOURS = (1, 168)
CONTAINER_STOP_DELAY_MINUTES = (1, 120)
# Runs that use the device: the container or Waydroid is started before them, the container stopped after them (DESIGN 9.2, 9.5).
DEVICE_RUN_KINDS: tuple[str, ...] = ("queue", "task", "niuza")

# maa-webui design contract

A web UI laid out like the MAA (MaaAssistantArknights) desktop GUI, driving `maa-cli`. One instance manages one device. This file is the contract between the backend, the catalog and the front end: change it first, then the code.

## 1. Runtime layout

```text
data/                         MAA_WEBUI_DATA, git-ignored
  config.json                 settings (section 3)
  queue.json                  main task list (section 4)
  state.json                  scheduler bookkeeping: fired timer slots, automatic update anchor, planned container stop, timer switch, first-visit hint (11)
  depot.json                  depot stock (9.4): the last completed Depot scan plus the drops of later battles
  maa/                        MAA_CONFIG_DIR of the child process
    profiles/default.json     rendered from config.json before every run
    tasks/run.json            rendered per run
    resource/tasks/maa_webui_synthesis.json   the hook's tasks: 合成数量 page readings (7.1), 库存合成 navigation (7.2), only during such a run
    stock-plans/<K>.plan      库存合成 plans the backend writes when the hook asks (7.2), cleared before every run
  state/                      MAA_STATE_DIR of the child process (MaaCore debug logs)
  cache/activity.json         cached StageActivityV2.json (牛杂 list and Fight stage suggestions)
  logs/YYYY-MM-DD.log         run output
  bin/maa                     maa-cli, only when the install script downloaded it
  lib/synthesis_count.so      the material synthesis hook (7.1, 7.2), built from native/synthesis_count.c and native/stock_craft.c
```

```text
~/.cache/maa-webui/           MAA_WEBUI_SHARED_CACHE, shared by every instance of the user
  stage_drops.json            the stage table's normal drops (6.4)
  stage_drops_attempt.json    the last attempt to fetch the stage table: when, and whether it found the stages it was fetched for
  stage_drops.lock            flock, so that one instance fetches at a time
```

The installed MaaCore and resources (maa-cli's data directory, normally `~/.local/share/maa`) are used as they are.

## 2. Environment

Read by the app; `scripts/run.sh` loads them from `local.env`. The gateway's own settings are in 12.5.

| Variable | Default | Meaning |
|---|---|---|
| `MAA_WEBUI_HOST` | `127.0.0.1` | bind address |
| `MAA_WEBUI_PORT` | `3001` | bind port |
| `MAA_WEBUI_DATA` | `<repo>/data` | data directory |
| `MAA_WEBUI_MAA_BIN` | `<data>/bin/maa` if present, else `maa` on `PATH` | maa-cli binary |
| `MAA_WEBUI_ADB_BIN` | `adb` | adb used for screenshots and the connection test |
| `MAA_WEBUI_ALLOWED_HOSTS` | empty | extra `host[:port]` values accepted in the `Host` header, comma-separated |
| `MAA_WEBUI_RESOURCE_DIR` | maa-cli data dir + `/resource` | installed MAA resource, read-only |
| `MAA_WEBUI_NAME` | empty (an extra instance: its NAME, 12.1) | shown in the tab title and the top bar (escaped like every page value), to tell instances apart (12.1); empty: not shown, except as 主实例 / Main where the badge links to the instance selector, behind the gateway (12.3) |
| `MAA_WEBUI_SLUG` | `main` | not read by the app: the gateway takes it from the project's `local.env` as the main instance's path, `/<slug>` (12.5). An extra instance's slug is its NAME in lower case; never taken from the project's file for an extra instance |
| `MAA_WEBUI_CONTAINER` | empty | the device's Docker container (9.2), a name matching Docker's `[a-zA-Z0-9][a-zA-Z0-9_.-]+` (the service refuses to start otherwise); empty: no container handling. Never sent to the page |
| `MAA_WEBUI_DOCKER_BIN` | `docker` | docker command for 9.2 |
| `MAA_WEBUI_TOUCH` | empty | `1`: the screenshot panel may tap the device (9.3); anything else: `POST /api/touch` answers 403. Never taken from the project's file for an extra instance |
| `MAA_WEBUI_ACTIVITY_URL` | `https://api.maa.plus/MaaAssistantArknights/api/gui/StageActivityV2.json` | current-event list |
| `MAA_WEBUI_STAGE_TABLE_URLS` | `https://raw.githubusercontent.com/yuanyan3060/ArknightsGameResource/main/gamedata/excel/stage_table.json,https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/stage_table.json` | the game's stage table (6.4), comma-separated `http(s)` URLs tried in this order (the service refuses to start with another scheme); set and empty: not used |
| `MAA_WEBUI_SHARED_CACHE` | `$XDG_CACHE_HOME/maa-webui` (an absolute `XDG_CACHE_HOME`), else `~/.cache/maa-webui` | folder shared by every instance of the user (section 1); give all instances the same one |
| `CC` | `cc` | C compiler for the 合成数量 hook (7.1); may carry words of its own (`ccache gcc`) |

`MAA_WEBUI_SYNTHESIS_COUNT` and `MAA_WEBUI_SYNTHESIS_READINGS` are not read by the app: they are set, with `LD_PRELOAD`, for the child of one 合成数量 run only (7.1), and dropped from the environment every child inherits. The same holds for `MAA_WEBUI_STOCK_PLANS` and `MAA_WEBUI_STOCK_RUNS` (a run with 库存合成 tasks, 7.2); `MAA_WEBUI_STOCK_DRY` and `MAA_WEBUI_STOCK_WAITS` are never set by the app (a dry run on a device and the tests, 7.2) and are dropped too.

## 3. `config.json`

```json
{
  "version": 1,
  "connection": {"preset": "ADB", "adb_path": "adb", "address": "127.0.0.1:5555", "config": ""},
  "instance_options": {"touch_mode": "MaaTouch", "deployment_with_pause": false, "adb_lite_enabled": false, "kill_adb_on_exit": false},
  "static_options": {"gpu_ocr": null},
  "client_type": "Official",
  "post_action": "none",
  "timers": {"force": false, "items": [{"enabled": false, "time": "07:00"}]},
  "niuza": {"selected": "SS@Store@Begin", "options": {}},
  "updates": {"auto": false, "interval_hours": 4},
  "container": {"start": false, "stop": false, "stop_delay_minutes": 6},
  "ui": {"lang": "zh", "hide_closed_stages": true}
}
```

- `connection.preset`: `ADB`, `PlayCover`, `MuMuPro`, `Waydroid`. `connection.config` empty means "let maa-cli pick".
- `instance_options.touch_mode`: `ADB`, `MiniTouch`, `MaaTouch`, `MacPlayTools`, `MaaFwAdb`.
- `static_options.gpu_ocr`: `null` (OCR on the CPU) or a GPU index (integer >= 0, OCR on that GPU). There is no separate CPU switch: maa-cli treats `cpu_ocr` and `gpu_ocr` as alternatives. A stored config from an older version that still has `static_options.cpu_ocr` loses that key on load and is written back; the API rejects it like any unknown key.
- `client_type`: `Official`, `Bilibili`, `txwy`, `YoStarEN`, `YoStarJP`, `YoStarKR`.
- `post_action`: `none` or `exit_game`.
- `timers.items`: always exactly 8 entries; `time` is `HH:MM`, host local time.
- `niuza.options`: last-used options per entry, keyed by entry `value`.
- `updates.auto`: automatic updates (section 10), off by default. `updates.interval_hours`: whole hours from 1 to 168, default 4.
- `container`: the device's container (9.2), only in effect with `MAA_WEBUI_CONTAINER`. `start` and `stop` off by default; `stop_delay_minutes`: whole minutes from 1 to 120, default 6. The container name is not part of the config and cannot be set through the API.
- `ui.hide_closed_stages`: the GUI's 下拉框中隐藏当日不开放关卡, shown under the Fight stage field (6.4). A UI setting, never a task param.
- A stored config that lacks a key of this version gets the default (and is written back).
- Validation is strict: unknown top-level keys are rejected, wrong types are rejected with the field path in the error.

## 4. `queue.json`

```json
{"version": 1, "tasks": [{"id": "k3f9a1", "type": "Fight", "name": "", "enabled": true, "weekdays": [1, 2, 3, 4, 5, 6, 7], "params": {"stage": "1-7"}}]}
```

- `id`: short random string, unique in the list, stable across edits.
- `type`: one of the maa-cli task types (section 6), or a task type of the web UI itself: `StockCraft` (库存合成, 7.2), which the renderer turns into maa-cli tasks.
- `name`: empty means "show the localized type label".
- `weekdays`: the game days on which queue runs include the task, for task types with `weekly_schedule` (6.1: Fight, Infrast, Depot, OperBox, the GUI's 周计划 on 理智作战, 基建换班 and 更新数据). Every task stores it, whatever its type; for other types it is kept but never looked at. ISO weekday numbers, 1 (Monday) to 7 (Sunday), stored sorted and without duplicates. Default all seven, which is the "no schedule" state. An empty list is valid: queue runs never include the task. The game day is the client type's server time with the day changing at 04:00 (6.4), as in the GUI. A task without the key gets all seven: a `queue.json` from an older version loads that way (and is written back; it is not set aside), as do new, seeded and imported tasks and tasks sent to `PUT /api/queue` without it. Any other value is rejected with the field path (`tasks.<i>.weekdays` or `tasks.<i>.weekdays.<j>`). It is never sent to MaaCore.
- `params`: stored as given; keys the catalog does not know are kept. Section 5 lists the two cases in which a stored param is not sent to MaaCore.
- First start seeds the GUI's default list, in this order: StartUp, Fight, Recruit, Infrast, Mall, Award, Roguelike, Reclamation; the last two disabled. Params come from each type's catalog `defaults`.

## 5. Rendering (config + queue → maa-cli files)

`profiles/default.json`: `connection` and `instance_options` copied over; empty strings and `null` values are left out. `static_options` is derived from `gpu_ocr`: `null` gives `{"cpu_ocr": true}`, an index gives `{"gpu_ocr": <index>}` without `cpu_ocr`, so maa-cli never sees both. `resource` is `{"user_resource": true}` for a 合成数量 run with page readings (7.1) and absent otherwise; every other run also removes `maa/resource/tasks/maa_webui_synthesis.json`.

`tasks/run.json`:

```json
{"client_type": "<config.client_type>", "tasks": [{"type": "Fight", "name": "…", "params": {…}}]}
```

- Only enabled tasks, in order, minus those of a type with `weekly_schedule` whose `weekdays` do not contain the game day (section 4). A task of another type runs whatever its stored `weekdays` say, and when the catalog cannot be loaded no task is left out. The day is taken once, when the run starts: a run that goes on past 04:00 keeps its tasks. `name` is left out when empty; `weekdays` is never written. No `startup` / `closedown` top-level keys.
- Enabled tasks left out for the day get one runner line before `run (queue): …`, naming the day and the tasks: `not scheduled for Wednesday (game day 2026-12-16), skipped: Fight, Hire` (task name, else type). The run label lists only the tasks that run. When tasks are enabled but none is scheduled for the day, nothing is rendered or started, not even the `post_action` CloseDown: `POST /api/run` answers with an error (section 8), a timer logs a warning (section 10).
- A param whose catalog field has a `show_if` that is currently false is left out of the rendered task; it stays in `queue.json`. So a value set for one mode is never sent in another mode. Params without a catalog field are always sent. The same applies to `build: task` 牛杂 entries.
- A param whose value its catalog field's `omit` rule drops (6.1) is left out too, so the renderer drops the same keys the form drops on save, also for params that came in through a task-file import or the API. Example: Fight `times: 0` is not sent, because to MaaCore an absent `times` means no limit and `0` means zero battles. `show_if` conditions and `omit` values are read from the stored params before anything is left out; a parent object that a removal leaves empty is removed with it, as in the form.
- maa-cli itself copies `client_type` into StartUp, Fight and CloseDown params; the renderer does not.
- `post_action: exit_game` appends `{"type": "CloseDown", "params": {}}` unless the last task already is a CloseDown. Applies to queue runs only.
- A queue run started by a timer with `timers.force` (section 10) closes the game first: `{"type": "CloseDown", "params": {}}` in front, as the GUI's forced start does. The run label, the `post_action` CloseDown and the queue's own tasks are unchanged. Link Start!, one-off runs, 牛杂 runs and timers without the option never get it.
- The app never starts the game by itself: no run gets a StartUp that is not in the task list. A StartUp task (开始唤醒) in the list, or run on its own, is the only way.
- One-off run of a single task: that task alone, whatever its `enabled` and `weekdays`. 牛杂 runs do not look at `weekdays` either.
- A `StockCraft` task (7.2) becomes two maa-cli tasks in its place: `{"type": "Depot", "name": "<name> (仓库识别)", "params": {}}` and `{"type": "Custom", "name": "<name>", "params": {"task_names": ["MiniGame@MaterialSynthesis@Begin"]}}`, name = the task's name or 库存合成. One without a usable box is left out of a queue run with a warning line (a single run of it is a 400 with the field); when the hook cannot be used, a queue run leaves every `StockCraft` task out with one warning line naming the reason and runs the rest (400 only when nothing else is left), a single run is refused with the reason (400, `"field": "type"`). The run label lists the user's tasks that run, not the rendered ones.
- Child command: `<maa> run run -p default --batch`, with `MAA_CONFIG_DIR=<data>/maa` and `MAA_STATE_DIR=<data>/state` added to the environment. A 合成数量 above 0 adds `LD_PRELOAD`, `MAA_WEBUI_SYNTHESIS_COUNT` and, with page readings, `MAA_WEBUI_SYNTHESIS_READINGS=1` to that run's environment (7.1); its task file is the same as with 0. A run with `StockCraft` tasks adds `LD_PRELOAD`, `MAA_WEBUI_SYNTHESIS_READINGS=1`, `MAA_WEBUI_STOCK_PLANS=<data>/maa/stock-plans` and `MAA_WEBUI_STOCK_RUNS` (7.2), and renders the hook's task file with the per-item tasks.

## 6. Catalog

### 6.1 Task schemas: `maa_webui/catalog/tasks/<Type>.json`

One file per maa-cli task type: StartUp, CloseDown, Fight, Recruit, Infrast, Mall, Award, Roguelike, Copilot, SSSCopilot, ParadoxCopilot, Depot, OperBox, Reclamation, Custom, SingleStep, VideoRecognition, SwitchTheme, OperProgress, StrongholdProtocol; and one per task type of the web UI: StockCraft (7.2). `maa_webui/constants.py` keeps maa-cli's list (`TASK_TYPES`, which the binary scan of 10 looks for) apart from the web UI's (`WEBUI_TASK_TYPES`, each with the maa-cli types it is rendered into).

```json
{
  "type": "Fight",
  "label": {"zh": "理智作战", "en": "Combat"},
  "addable": true,
  "defaults": {"stage": "", "medicine": 0},
  "fields": [
    {
      "key": "stage",
      "kind": "string",
      "label": {"zh": "关卡选择", "en": "Stage"},
      "help": {"zh": "留空为当前/上次关卡", "en": "Empty means current/last stage"},
      "tab": "general",
      "default": "",
      "omit": "never",
      "options_from": "stages"
    }
  ]
}
```

Top level:
- `type`: must equal the file name.
- `label`: the GUI's name for the task in both languages.
- `help`: optional, `{"zh": …, "en": …}`: a text about the whole task, above the first field of the 常规设置 tab.
- `addable`: shown in the add-task picker. Diagnostic types (SingleStep, VideoRecognition) are `false`.
- `weekly_schedule`: optional, `true` or `false` (absent means `false`; any other value is reported and counts as `false`). `true` gives the task the 周计划 tab and makes queue runs follow its `weekdays` (sections 4 and 5). Set on Fight, Infrast, Depot and OperBox: the GUI has it on 理智作战, 基建换班 and 更新数据, whose 仓库识别 and 干员识别 are maa-cli's Depot and OperBox. `/api/catalog` always carries it as a boolean.
- `defaults`: full params object for a newly added task. It must be valid for MaaCore as it stands.
- `fields`: ordered; the form shows them in this order inside their tab. Deprecated or inert MaaCore params get no field. Params without a field can only arrive through a task-file import or the API (`PUT /api/queue`); the form keeps them and the renderer sends them (section 5).
- `catalog/tasks/_order.json`: JSON array of type names, the order of the add-task picker.

Field:

| Key | Required | Meaning |
|---|---|---|
| `key` | yes | dot path into `params`, e.g. `recruitment_time.3` |
| `kind` | yes | see below |
| `label` | yes | `{"zh": …, "en": …}` |
| `help` | no | `{"zh": …, "en": …}`, shown under the control |
| `tab` | no | `general` (default) or `advanced` |
| `default` | yes | value shown when the key is absent from `params` |
| `omit` | no | when to drop the key on save: `never` (default), `empty` (empty string, empty list, `null`), `default` (equal to `default`). The renderer drops the same keys from stored params (section 5) |
| `options` | for `enum`, `multi`, `ordered_multi` | `[{"value": …, "label": {"zh": …, "en": …}}]`; on `string` / `list` kinds they are suggestions |
| `options_from` | no | name of a dynamic option source (`GET /api/options/<name>`), suggestions for `string` / `list` kinds. Defined sources: `stages` (6.4), which also adds a checkbox and a note under a `string` field; `operators` (6.5), which goes with the `oper_plans` kind and no other |
| `min`, `max`, `step` | no | for `int` / `float` |
| `placeholder` | no | `{"zh": …, "en": …}` |
| `show_if` | no | condition on other fields of the same task |
| `beside` | no | for `int` / `float`: the key of a `bool` field before it in the same tab. The number stands in that tick box's row, its help and error under the row (库存合成's targets) |

Kinds:

| Kind | Control | Stored value |
|---|---|---|
| `bool` | checkbox | `true` / `false` |
| `int` | number input | integer |
| `float` | number input | number |
| `string` | one-line input, datalist when it has options (the stage field: a list of its own, 6.4) | string |
| `text` | multi-line input | string |
| `enum` | select | the chosen option `value` (string, number or boolean) |
| `multi` | checkbox group | list of chosen `value`s, in option order |
| `ordered_multi` | checklist that can be reordered | list of chosen `value`s, in the user's order |
| `list` | one item per line | list of strings |
| `int_list` | one item per line | list of integers |
| `json` | raw JSON box | any JSON value |
| `oper_plans` | the 干员培养 plan list (6.5); needs `options_from: operators`, a list as `default` and no `options` | MaaCore's `plans`: a list of plan objects |

`show_if`: `{"key": "mode", "eq": 1}`, `{"key": "mode", "in": [0, 1]}`, `{"key": "x", "ne": ""}`, or `{"all": [cond, …]}` / `{"any": [cond, …]}`. The compared value is the field's current value (its `default` when absent). A hidden field keeps its stored value, but is not sent to MaaCore (section 5). Every segment of a dot path is an object key, also when it is a number (`recruitment_time.3` is `params["recruitment_time"]["3"]`).

### 6.2 牛杂: `maa_webui/catalog/minigames.json`

```json
{
  "categories": [
    {"key": "current_event", "label": {"zh": "…", "en": "…"}},
    {"key": "permanent_feature", "label": {"zh": "…", "en": "…"}},
    {"key": "permanent", "label": {"zh": "…", "en": "…"}}
  ],
  "event_shop_presets": [
    {"key": "data_supplement_instrument", "label": {"zh": "…", "en": "…"}, "keyword": {"Official": "数据增补仪", "Bilibili": "数据增补仪", "txwy": "…", "YoStarEN": "…", "YoStarJP": "…", "YoStarKR": "…"}}
  ],
  "entries": [
    {
      "value": "SS@Store@Begin",
      "label": {"zh": "…", "en": "…"},
      "tip": {"zh": "…", "en": "…"},
      "category": "permanent_feature",
      "build": "event_shop",
      "check_task": "SS@Store@Begin",
      "spends_currency": true,
      "fields": []
    }
  ]
}
```

- `build` selects how the one-off task is built (section 7). `fields` use the field format of 6.1; their `key`s are paths into the entry's options object (`config.niuza.options[value]`).
- `check_task`: task name that must exist in the installed resource for the entry to be usable. Omitted for `build: task`.
- `task_type`: only for `build: task`; the form is the task schema of that type and the options object is its `params`.
- Entries fetched from the activity file get `category: current_event`, `build: plain`, plus `start` / `expire` (ISO UTC).

### 6.3 UI strings: `maa_webui/catalog/i18n/zh.json`, `en.json`

Flat `{"key": "text"}` objects with identical key sets, for everything that is not a schema label (page names, buttons, messages).

### 6.4 Stages: `maa_webui/catalog/stages.json` and `options_from: stages`

```json
{"permanent": [{"value": "CE-6", "label": {"zh": "龙门币-6/5", "en": "CE-6"}, "tip": {"zh": "CE-6: 龙门币", "en": "CE-6: LMD"}, "days": [2, 4, 6, 7]}]}
```

- `permanent`: the GUI's permanent stages (StageManager), in its order, with its labels. `days`: open weekdays, 1 (Monday) to 7 (Sunday); empty means every day. `hidden: true` entries are never suggested but count as known stages for the note (the GUI's OF-1, OF-F3). `drops`: the GUI's DropGroups, groups of item ids: CA-5 its three skill summaries, PR-X-1 and PR-X-2 the chips, chip packs and dualchips of their two classes. The Annihilation entries stay the stage field's static `options`.
- The stage source lists, in order: the stages of the activity file's `sideStoryStage` groups for the client type (Bilibili reads the Official block), then the permanent stages. Nothing else from the resource is listed; other stages are typed by hand.
- Game day: the client type's server time (Official, Bilibili, txwy UTC+8; YoStarJP, YoStarKR UTC+9; YoStarEN UTC-7), with the day changing at 04:00.
- A permanent stage is open when `days` is empty, when `resourceCollection` is running, or on its weekdays. An event stage is open between its activity's start and expiry; events that ended are left out, events that have not started are listed as not open.
- As in the GUI, an event stage without a parsable `MinimumRequired` (its own or its group's) is left out. An event stage is not usable when `MinimumRequired` is above the installed MaaCore (`maa version`; not checked when the version is unknown), or when the resource has no navigation task for it (`<code>` under `resource/tasks/`, `XX-OpenOpt` for `SSReopen-XX`). Without any activity data the list is the permanent stages only.
- Front end: the stage field's suggestions are the entries that are open and usable while `ui.hide_closed_stages` is on, all entries (not open ones marked with their weekdays or start time, unusable ones with the reason) while it is off. Its checkbox sits under the field. A note under the field warns, without blocking anything, when the value is a permanent stage closed today (codes like `CE-5` follow their series), an event stage that has not started or is not usable, or another code matching `^[A-Za-z]{2}-\d{1,2}$` that is not a stage of the open event (only when activity data is available).
- The front end fetches the source again when a form needs it more than five minutes after the last fetch, after `client_type` is saved, when the log stream announces a changed depot stock (`depot`, 9.4) or new stage table drops (`stages`, below) and after the stream has reconnected. Opening a Fight task can therefore trigger the activity download (the same cached file and TTL as 牛杂) and, in the background, the stage table's (below).
- **Drops and stock**, as the GUI's stage tips (StageManager): every entry has `drops`, groups of item ids. An event stage: its activity's `Drop` when the resource names that item; a `Drop` that is a text (`代理1~9关`, `每理智0.7玉`) comes as `drop_text` instead, and the line under the field shows it without a number, as it shows the tip of a permanent stage without a drop item (`CE-6: 龙门币`). A permanent stage: the catalog's `drops`, else the resource's main drop, the one `NORMAL_DROP` of its code in the resource's `stages.json` (`12-17-HARD` as `12-17`; a code listed twice, normal and tough, only when both agree; two main drops or none: no drop). `main_drops` gives the same for every other code of the resource, so a stage typed by hand gets its main drop too. `items` names every id used (zh from the base `item_index.json`, en from YoStarEN's, the hot-update copy first) with its count in the depot (9.4), `null` when the depot does not list it or nothing has been scanned.
- **Stage table**, for client types Official and Bilibili only (it is the Chinese server's): MAA's data always wins, the game's stage table only fills gaps. An event stage without drop groups (its `Drop` a text or an id the resource does not name; not `SSReopen-XX`) gets `table_drops`, its normal drops from the table, each an item of its own (`["30012", "30022"]`: UR-5 drops 固源岩 and 糖), unlike the groups of `drops`; the top-level `table_drops` gives the same for codes typed by hand that are not listed and have no `main_drops` entry. Ids without a name in `items` are left out, and so is a stage left with none; listed permanent stages never get any. Other client types get neither (`table_drops` is `{}`) and never fetch the table.
- **The extract.** `stage_table.json` (about 20 MB, 0.8 MB compressed) is never read by the web server: a child process, `python -m maa_webui.stagedrops <url>` (argument list, no shell), downloads it with httpx (its default compression and User-Agent, redirects followed, 10 s to connect, 30 s a read, at most 64 MiB decompressed, an address space of 1 GiB) and prints the extract as JSON; the server kills it after 120 s and when it shuts down. Peak memory of the child: about 130 MB. Rules: stage ids with `#f#` (tough variants) are skipped; of the `stageDropInfo.displayDetailRewards` only `type` MATERIAL with `dropType` NORMAL (event tokens are ACTIVITY_ITEM, first-clear rewards COMPLETE; the first source writes the enum as a number, 2) and ids `^[A-Za-z0-9_]{1,64}$`, in the table's order, at most 16; codes `^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$`, at most 20000. A code of several stage ids: listings without such a drop are left aside (the story-mode `easy_` copies of main stages, a zero-sanity mini event reusing two event codes), the rest must name the same items, else the code gets none; in the table of 2026-12 that is 265 of 2119 codes: 125 without any drop, 39 that agree, 94 with one drop list beside listings without (91 story-mode copies), and 7 that disagree (SV-1 to SV-7, two events with the same code), which get none, since nothing says which event is meant. A code the table lists without a drop is kept with `[]`: known, so never fetched for. A table without any drop is not an extract. `<shared>/stage_drops.json`: `{"version": 1, "checked_at": iso, "url": "<source>", "drops": {"UR-5": ["30012", "30022"], "UR-ST-1": []}}`, written atomically, read again by every instance when its mtime or size changes, checked like the child's output; invalid: as missing.
- **When.** Answering the stage source, an instance looks for usable event stages (not `SSReopen-XX`) without drop groups that the extract does not list. Only then, and never delaying or failing the answer, it fetches in the background: it takes `flock` on `<shared>/stage_drops.lock` (polled, so the event loop never blocks; an instance that waited reads the other's result and fetches only if its stages are still missing), skips when the last attempt (`stage_drops_attempt.json`) did not find its stages and is less than 6 hours old, else records the attempt (as failed until it ends), and runs the child for the first source, then for the second when the first fails or lacks some of the stages. The better result (more of the wanted stages, then more stages with a drop) replaces the extract only when it is at least as good as the stored one, so a failed or poorer download never destroys a good extract. The attempt counts as successful when every wanted stage is listed. Without a gap in the open or upcoming event nothing is ever fetched.
- **Telling the pages.** One INFO line in the server's log for a successful attempt, one WARNING otherwise (the sources' errors, the stages not found, the time of the next attempt); nothing in the page's log. When this instance gets a new extract, `event: stages` (`{}`) on the log stream makes its open pages fetch the stage source again; other instances show it at their next fetch.
- Under the field, one line in the page's language: `DS-8: 类凝结核 (库存 37)` / `DS-8: Coagulative Nodule (Inv: 37)` for one item (code, then its name), the catalog's `tip` for the others, `PR-D-1/2: 近&特芯片 (库存 12&8 / 5&-- / 0&2)`; `--` for a count not known, no bracket when none is known. The stage table's items each with their own bracket, then the event's text after ` · ` when it has one: `UR-3: 糖 (库存 2885) / 酮凝集 (库存 --)`, `UR-3: 糖 / 酮凝集` when no count is known, `XX-5: 糖 (库存 2885) / 固源岩 (库存 540) · 代理1~9关`. A text about 玉 goes with what 玉 is made from (合成玉 from 源石碎片, which a factory makes from 固源岩 30012 or 装置 30062 only; `JADE_SOURCES` in `stages.js`): when one of the two is among the items, they come first (in the table's order), then the others, also for the row's numbers, and the text goes into the first one's bracket after its count: `UR-5: 固源岩 (库存 540，每理智0.7玉) / 糖 (库存 2885)`, `UR-5: Orirock Cube (Inv: 540, 每理智0.7玉) / Sugar (Inv: 2885)`, `UR-5: 固源岩 (每理智0.7玉) / 糖` without any count; where the line wraps, each item with its separator and the text stay whole (`dropParts`), so a phone breaks it between them. Without a known drop item, the text or the tip without a number (`UR-5: 每理智0.7玉`, `CE-6: 龙门币`). No line for an empty value (当前/上次) or a stage without anything known (LS-6, Annihilation, a code nothing names). Numbers are plain digits. Nothing shows when the stock was scanned.
- The suggestions are a list of the field's own (an ARIA combobox), not a datalist, so a row can end with a number: the code, the text as before, and at its end, muted, the numbers of the line's bracket (`540 / 2885` for the stage table's items, in the line's order). Typing filters by code and text, never by the numbers; picking inserts the code only. A click on the field or its arrow, or ArrowDown, shows every row; Enter picks, Escape closes. The list opens above the field when there is more room there, and never reaches past the scrolling panel it sits in.

### 6.5 干员培养: `oper_plans` and `options_from: operators`

The OperProgress task's `plans` field, the GUI's 干员培养 settings (OperProgressTaskUserControl, OperProgressPlanItemViewModel, MaaWpfGui v6.23.4) without avatars, the clipboard import, the online editor link and the GUI's changes to the plans after a run. The catalog drops a field whose kind and source do not go together, whose `default` is not a list, or that has `options`; nothing else checks the stored value, which goes to MaaCore as stored (section 5). The form code knows the kind, never the task type.

- **Operators.** `GET /api/options/operators` reads the resource's `battle_data.json`, the hot-update copy first (as for `item_index.json`, 6.4), and is cached until that file changes: `{"options": [{"name": "能天使", "name_en": "Exusiai", "role": "Sniper", "rarity": 6, "shared"?: true}], "available": bool}`. As in the GUI's list: every entry whose `profession` is one of the eight classes (no TOKEN, no TRAP), minus the GUI's reserve and event-only entries (`DataHelper._virtualOperators`) and the three 阿米娅 forms. `role` is the GUI's spelling of the class (`Warrior`, `Pioneer`, `Medic`, `Tank`, `Sniper`, `Caster`, `Support`, `Special`); `name_en` falls back to `name`; `shared` marks a name that more than one listed operator has. Order: rarity from high to low, then `name`. A missing or unreadable file, or one without operators: `{"options": [], "available": false}`. The page fetches it once and again after an update run and after the event stream has reconnected.
- **Search.** An ARIA combobox like the stage field's (6.4) above the list, with 添加 beside it. Rows in the GUI's order: rarity from high to low, then the name in the page's language by that language's collation (pinyin for Chinese, as the GUI's CurrentCultureIgnoreCase); the class muted at the end of the row; a shared name carries the class (`双子-近卫`). Typing matches the Chinese and the English name (other languages of `battle_data.json` are left out of the response to keep it small). Only an operator of the list is added: a picked row, or a text that is one row's name or one operator's Chinese or English name; anything else says to pick one. Enter adds when it does not pick a row.
- **New entry**, the GUI's defaults (Elite 2, skill level 7, mastery 3 on every skill) within the operator's limits: `{"role", "name", "elite"?, "skill_level"?, "skill_mastery"?}`.
- **Limits by rarity.** Skills: the GUI's SkillCount (6★ three, 5★ and 4★ two, 3★ one, 1★ and 2★ none). Elite: up to 2 for 4★ to 6★, 1 for 3★, none for 1★ and 2★ (the game's promotion caps). Skill level 2 to 7 for an operator with a skill. Mastery 1 to 3 per skill, only for 4★ to 6★: MaaCore's mastery needs Elite 2 (`execute_mastery`). The GUI offers Elite 1 to 2 and skill level 2 to 7 to everyone and mastery of skill 1 to a 3★; those goals cannot be reached, so they are not offered.
- **Entry**: number, name (`(近卫)` after a shared name, and after the stored name of an entry that is not from the list when MaaCore reads its class), remove, and five selects, 精英化, 技能基础等级 and 技能 1 to 3 (专精 1 to 3), each with `---` for not set; a select with nothing to offer is disabled. A stored goal that MaaCore takes but the operator cannot reach is shown as the current value until changed. The GUI's rules between goals: a skill level from 2 to 6 clears the mastery goals, a mastery goal raises a skill level goal that is set to 7. Reorder by dragging the grip, or with ↑ / ↓ on it. 清空 empties the list after the GUI's confirmation. The entries fit the middle column and a phone (two lines of selects when narrow).
- **Stored value**, in the shape the GUI sends: `role` and `name`, then `elite`, `skill_level` and `skill_mastery` only when set (`skill_mastery` when a level in it is above 0). Nothing is written until something is changed. An edited entry keeps its stored `role` spelling (MaaCore reads it by name in any case, so `SNIPER` stays `SNIPER`) or the lack of one; moving or removing entries keeps the others as stored.
- **Kept entries.** A stored plan the form cannot show is kept as it is, shown with a short note and its JSON, and can only be moved or removed: not an object, a key other than the five, no name, a `role` MaaCore refuses or `Drone` (it takes its class names in any ASCII case, and `Unknown` or no `role`, which looks the name up), a goal outside MaaCore's ranges (`elite` 1-2, `skill_level` 2-7, `skill_mastery` three integers 0-3), an operator not in the list, or a name of several classes without a class. A stored value that is not a list is kept and named; adding is possible after 清空.
- **No operator data**: existing entries are shown with their stored names and MaaCore's ranges as limits, and can be edited, moved and removed; the search is disabled and a note says why nothing can be added.

## 7. 牛杂 one-off tasks

`value` is the entry value, `opts` its options. All shapes match what the desktop GUI sends to MaaCore.

| `build` | Task |
|---|---|
| `plain` | `{"type": "Custom", "params": {"task_names": [value]}}` |
| `event_shop` | as `plain`; when the blacklist is not empty, `params.params = {"event_shop": {"blacklist": [...]}}`. Blacklist = `opts.custom` split on `;`, trimmed, empties dropped, then the keyword (for `config.client_type`) of every preset key in `opts.presets`; duplicates removed, order kept |
| `auto_raise_potential` | as `plain`; when `opts.use_normal_token` is true, `params.params = {"auto_raise_potential": {"use_normal_token": true}}` |
| `material_synthesis` | as `plain`, whatever `opts.count` is; `opts.count` (合成数量, an integer from 0 to 999, absent is 0, anything else is a 400 with `"field": "options.count"`) above 0 runs it with the hook of 7.1 |
| `secret_front` | `task_names = ["<value>@Begin@Ending<opts.ending>" + ("@" + opts.event if opts.event else "")]` |
| `task` | `{"type": entry.task_type, "params": opts}` |

An entry is usable when `check_task` exists in the resource (exact key in any file under `resource/tasks/`, or, for a name `A@B@C` with no exact key, the base name `B@C`), and, for `build: task`, when the installed maa-cli knows the task type.

### 7.1 合成数量 (number to craft) of 缺口材料合成

The entry `MiniGame@MaterialSynthesis@Begin` (`build: material_synthesis`) has one field, `count`: 合成数量 / "Number to craft", `int`, `min` 0, `max` 999, `default` 0. 0 is MaaCore's own behaviour (craft what the game says is missing) and loads nothing. MaaCore has no such option, so a count N above 0 is done by a small C library preloaded into that one maa-cli process, `native/synthesis_count.c`, which takes the place of four member functions of MaaCore's material synthesis plugin. It depends on MaaCore internals (v6.23.4: clang, libc++, the plugin's members exported and called through the PLT).

What the run does with N:
- It crafts N units of the opened material (depth 0), whatever the game's 需加工 number or 已满足 badge say. MaaCore's plugin is told 1 for the number, so its own steps (operator choice, overload check) always deal with one unit; the hook makes the batch itself in the last step before 加工 (below), from what it reads back on the page. Without page readings it crafts one unit per press of 加工.
- The game's number and badge are ignored at every depth: entering an ingredient's recipe crafts one batch of it and returns to the parent recipe. Before each batch, the hook gets the ingredients ready: it looks at the three ingredient labels, ends the run when one is grey (去查看, the game does not offer to craft it), else enters the first yellow one (可加工) and crafts one batch of it one level down, and again until none is yellow. An ingredient still short after 9 batches of it ends the run, as does a recipe without the arrow back to its parent.
- Batches: k = the smaller of the units still wanted (N minus the units crafted, at every depth) and the units the operator's morale covers (morale left divided by the morale cost of one unit). The hook presses + up to k - 1 times, reads the number on the page back and accepts it only when it is from 1 to k and the morale cost read at it is the cost of one unit times it (or the 龙门币 cost is, when that is not 0); a missing or misfitting reading is read once more. + beyond what the ingredients cover does nothing but show a 材料不足 toast, so fewer than k is normal. 超负荷加工 is checked again and the batch lowered with - until it is gone. 加工 then counts the number read, never the number asked for. When the number cannot be confirmed, 最少 brings it back to one unit, which must be read and confirmed, or the run ends without crafting; after two failed readings the rest of the run crafts one unit per press.
- Why the units still wanted are never too many below depth 0: a recipe below depth 0 makes one batch and returns, so its parent still wants what the opened material wants; and an ingredient is entered only while it is short for one unit of its parent (stock s below the need q a unit), so s plus the W units crafted never exceed the q times W that W parent units need. This holds when a craft yields one unit, which MaaCore's plugin assumes as well.
- Never a unit, at any depth, with the workshop operator slot empty or with 超负荷加工 (overload) showing; there is no option to relax this. The plugin's last step before 加工 is always its overload check for one unit, taken after any change of operator, and a raised batch is checked again; the hook adds one look at the operator slot right before 加工, because the plugin's own look happens once per unit before the operator step and, when it misses, the plugin keeps "the current operator", which is none.
- Overload looks: the plugin's look before it chooses an operator takes 2 looks instead of 6 (a miss there is caught by the last look, which then ends the run instead of changing the operator); the last look before 加工, and the one after raising a batch, take 2 only when the page read morale left >= the cost of the selection, else 6.
- It stops when no workshop operator with full morale is left, and on Stop at once (after Stop, MaaCore's page checks all answer true without acting; the hook neither loops on that nor prints a stop reason).
- The operation budget (64 steps in MaaCore) is refilled by every batch of the opened material, so a long run is not cut off while a loop without progress still ends.
- The run ends with its true reason (completed, an ingredient the game does not offer to craft, an ingredient that stayed short, no workshop operator with full morale, no way back to the parent recipe, a number that could not be read back, page not recognised, unsupported, cancelled). Lines in maa-cli's log format, so the log panel takes their level: `synthesis count: crafting 7 of the opened material, in batches read back from the page`, `crafted 3 [30165] (6/7)`, `crafted 2 [31094] of the top ingredient (depth 1)` (the item id as MaaCore's recognize_material gives it, `?` when not known; top, lower left, lower right are the label positions), then one line on why it ended, with the depth and position for an ingredient. The crafted lines change the depot stock (9.4).

Page readings: `native/synthesis_tasks.json`, copied to `<data>/maa/resource/tasks/maa_webui_synthesis.json` with `resource.user_resource: true` in the profile, for that run only (maa-cli then loads `$MAA_CONFIG_DIR/resource` after the installed resource). It holds `NumberOcrReplace` regions at 1280x720 for the selected number, its morale cost, its 龙门币 cost and the operator's morale (`16/24` reads 16), a JustReturn marker, and a click on 最少. The task names have no `@`, so nothing inherits from MaaCore's own tasks. MaaCore's `read_number` with a task it does not know dereferences a null task and crashes, so the hook asks the marker first (an unknown task makes `run_task` answer false, also after Stop); without it, it crafts one unit per press. The backend renders all this only when the installed maa-cli knows the profile key (the name `user_resource` occurs in its binary; a maa-cli without it ignores the key, and a script wrapper around maa-cli reads as one without it).

Environment of that run: `LD_PRELOAD` (an existing value plus `:` and the hook), `MAA_WEBUI_SYNTHESIS_COUNT=N` and, with page readings, `MAA_WEBUI_SYNTHESIS_READINGS=1`. The hook is active only when that variable is an integer from 1 to 999 (digits only); any other value leaves every function as MaaCore's, with one warning line when it is set but not such a number. When it cannot find MaaCore's own functions, it prints one error line and makes the plugin stop without crafting.

Build: `<CC or cc> -shared -fPIC -O2 -Wall -Wextra -o <data>/lib/synthesis_count.so native/synthesis_count.c native/stock_craft.c -ldl` (one shared object; `native/synthesis_hook.h` is shared by both), by the install script (12) and by the backend before a run when the file is missing or older than one of the three files (into a temporary name, then renamed). No compiler is not an install error.

Before every run with N above 0 the backend checks, and refuses the run with a 400 and `"field": "options.count"` (never runs it as 0 instead) when one fails: the host is Linux; maa-cli is not a statically linked ELF (one without an interpreter ignores `LD_PRELOAD`; a script wrapper passes); the hook builds; `<maa> dir library` names a folder with `libMaaCore.so`, and that file contains the four mangled names the hook replaces (`synthesize_material`, `read_number`, `run_task`, `report_result` of `asst::MaterialSynthesisTaskPlugin`; a byte scan of the file, which is not loaded; 库存合成 also needs `verify` and `recognize_material`, 7.2, whose absence does not refuse 合成数量); the hook's path has no space or colon. The library folder is cached per maa-cli binary and the scan per library path, mtime and size, so an updated MaaCore is checked again. A changed signature under the same name is not detected.

The 牛杂 confirmation for this entry names N when it is above 0.

Seen on a device with one unit per press (MaaCore v6.23.4, Official client, N = 7 with 需加工2 and 5 of the top ingredient in stock; 7 crafted in 5 min 15 s, about 24 s a press plus about 110 s of operator changes):
- An ingredient's recipe entered from its 可加工 label shows 已满足 at once when the opened material is already satisfied, and has the return arrow. MaaCore alone would leave it without crafting.
- 超负荷加工 shows as soon as one unit costs more morale than the operator has left, also after returning from an ingredient's recipe; the operator was changed each time before 加工.
- Short ingredients in chip recipes carry no label at all. Chips are not supported by MaaCore's plugin (it does not recognise them), with or without N.
- Batches: 20 units of a 2-morale recipe opened without a shortage took 1 min 48 s (6 + 8 + 6, three operators); 3 units whose top ingredient was at 0 took 1 min 11 s (3 of the ingredient, then 3 units, one operator). Choosing operators is the larger part of what is left.
- The four readings were right for counts 1 to 12 and 99, also with the morale cost on red.
- The morale cost of one unit depends on the stationed operator's skills (2, 3 or 4 for the same recipe), so it is read for every batch.
- 最多 goes to what the stock covers, at most 99, and ignores morale, so it is not used. 最少 and - stop at 1.
- Not seen: a 去查看 label. Whether the game shows it only when nothing further down can be crafted, or already when the ingredient's own ingredients are short, is not known; the run ends either way.

### 7.2 库存合成 (stock crafting)

A task type of the web UI, `StockCraft`, label 库存合成 / "Stock Crafting", added from the task menu like the others: it runs in the queue, from timers and with 单次运行; no weekly schedule. It scans the depot, then crafts in the workshop every item of the ticked groups up to its target and skips an item at or above it, and makes dual chips in a factory when 双芯片 is ticked. The page treats it as supported when maa-cli has Depot and Custom (8, `cli_types`).

**Params and form** (existing field kinds only: a `bool` per group and an `int` target shown while it is ticked): `gold`, `gold_target` (全部金色), `purple`, `purple_target` (全部紫色), `skill3`, `skill3_target` (技巧概要·卷3), `skill2`, `skill2_target` (技巧概要·卷2), `dual_chip`, `dual_chip_target` (双芯片, default target 4). Boxes default to false, so a new task spends nothing until one is ticked; targets are whole numbers from 1 to 9999, default 10 (4 for 双芯片). A target means: every item of the group is crafted until that many are owned. The store checks the params as it checks every task's (an object); the renderer is strict: a box counts only when it is `true`, a ticked box needs a target in range, and anything else is left out with a warning line, never guessed; a target that is not stored at all (a task saved before its box existed) is the form's default, which the form shows.

**Groups and order.** Gold: the client type's `item_index.json` entries with a `formula`, rarity 4 and an id `^3[01]\d{3}$`; purple: the same with rarity 3; 技巧概要·卷3 is 3303 and ·卷2 is 3302. Chips are not offered (MaaCore's plugin does not recognise them). 双芯片 are the eight dual chips 3213, 3223, …, 3283 (先锋 to 特种, the factory's order) that have a `formula`: two of the class's 芯片组 and one 芯片助剂 (32001). The crafting order is fixed: gold, purple, 卷3, 卷2, each group in the order of the game's list (descending ids: gold 30165 … 30115, purple 31114 … 31014, 30104 … 30014; the list reopens where it was left, so the search only goes down), then the dual chips; that puts every product before what it consumes (gold uses purple, 卷3 uses 卷2), which a test checks against the recipes. Missing ingredients are crafted on the way.

**Rendering and which run is ours** (section 5): a `Depot` task, then a `Custom` task with `MiniGame@MaterialSynthesis@Begin`. MaaCore's plugin `verify` answers true exactly once for each Custom run of that entry (OperProgress runs the plugin without it), so the hook counts those answers; the backend passes which counts are its own in `MAA_WEBUI_STOCK_RUNS` (`1,3`), counting every rendered Custom task with that entry, a user's own included. Every other plugin run in the process (干员培养, a user's Custom synthesis) stays MaaCore's own. The environment: `LD_PRELOAD`, `MAA_WEBUI_SYNTHESIS_READINGS=1` (the hook's task file is required, so maa-cli must know `resource.user_resource`), `MAA_WEBUI_STOCK_PLANS=<data>/maa/stock-plans`, `MAA_WEBUI_STOCK_RUNS`.

**Plan handshake.** In one of our plugin runs the plugin's first workshop check answers true without looking and `synthesize_material` at depth 0 runs the plan. The hook waits about 1 s (MaaCore prints callbacks from another thread), prints `stock crafting: asking for plan K` and waits up to 15 s for `<plans>/K.plan` (asking for Stop once a second). The backend sees the line in the output and answers: the stock must come from a Depot scan completed in this run after the previous request (it waits up to 5 s for one, since output may lag), else it logs a warning and answers `none`, and nothing is crafted; an older stock is never used. Before the plan it logs one line: `stock crafting (<name>): 2 of 29 items below their target: 聚合剂 16/30, …`. The plan folder is cleared before every run; files are written atomically. Format, parsed strictly by the hook (a file without its last line `end` is refused; any other problem too, with the line number):

```text
maa-webui stock plan 1
item <id> <stock> <kind> <name>         every item the wants reach through recipes; kind gold, purple, skill, dualchip or other
recipe <id> <ingredient>:<n> ...        1 to 4 ingredients; a dualchip's: its 芯片组 and 32001
want <id> <target>                      in the order to craft
end
```

or `none` as the only line between the first and the last.

**The hook's plan loop** (`native/stock_craft.c`): nothing to craft at all: it says so and does not navigate. Otherwise, for each want: need = target − stock at its turn (skipped when ≤ 0, at most 999); the item's recipe is opened (below) and must be recognised by MaaCore's `recognize_material` as the item, else nothing is crafted; then `need` units are crafted with exactly the count logic of 7.1 (a fresh run state, its own target, the full operation budget), while the plugin's operator cache and its `operator_selection_initialized` flag stay from item to item, so a rested operator already stationed goes on. The hook keeps the stock itself: `recognize_material` gives the item of every frame, and each craft of n units seen through at any depth adds n to it and takes n times its amount from each ingredient (not below 0). An item that completes or whose ingredients run short (a warning) is followed by the next; no workshop operator with full morale (empty slot and overload included) ends the plan as an expected end; a page not recognised, an item not found or not recognised is a warning and the next item starts from the base view, and the second such item in a row ends the plan as failed; Stop ends it. Planned ends return Completed to MaaCore, so the queue's summary shows no error; only the failed end returns NavigationFailed. Lines: `stock crafting: 聚合剂 [30115]: 16 of 30, crafting 14`, the crafted lines of 7.1, why an item ended, and a last line with how many items reached their target and why it stopped. MaaCore's `report_result` gets no count-mode lines then. After Stop every original `run_task` answers true without acting; every loop of the hook also asks `MaaWebuiStockNever`, a task that can never match, and ends when it answers true.

**Navigation** (tasks in `native/synthesis_tasks.json`, 1280x720, plus one generated task per item): the recipe page is told by the + button template (`ProcessingIncrease.png`), never by text. To reach it: the page shown when it is one (unless the last item failed); else the base view, made sure of by its 进驻总览 button (the back arrow leaves a facility one level at a time, since the navigation bar's 基建 stops at the facility's own view; from anywhere else MaaCore's `InfrastBegin` chain under the prefix `MaaWebuiStock@`, whose `InfrastNotification` and `InfrastEnteredFlag` are overridden to end there without collecting anything), the workshop's tile looked for first and the view swiped to the right (MaaCore's swipe) only when it is not there, up to twice (the base view keeps its scroll: at its far right end the tile is at about x 326, so the tile's region is the whole width), the tile found by MaaCore's `InfrastProcessing` templates (never a fixed position), its facility view by the title flag (`ProcessingFlag.png` at 0.72: about 0.95 on recipe pages, 0.79 on the facility view, 0.62 on a factory) without the + button, then its bottom left button; another facility that opened is left at once with the back arrow. Then the centre hexagon opens the list (always on 基建材料), the category tab (精英材料 for gold and purple, 技巧概要 for the summaries), and `MaaWebuiStockFind<id>`: OcrDetect of the item's name as the client type's `item_index.json` writes it, full match, in the two name columns where a row's icon is wholly on screen, its tap moved to the icon; with OCR replacements for a middle dot read otherwise and for O or a long dash in an ASCII name. Not on screen: the list is swiped up 350 px in 200 ms with MaaCore's extra swipe to the left, which stops the fling (290 to 330 px a swipe on the device; 11 to 12 go from the top of 精英材料 to its end), at most 16 times, then once more from the top (another category tab and back). The end of the list is not detected: the hook cannot compare screens. Nothing depends on Chinese UI text except the item names.

**双芯片** (`native/dual_chip.c`, its own functions, run by the plan loop after the workshop's items, also after the planned end for lack of workshop operators, never after a failed end or Stop; the workshop's part does not depend on it; modelled on MaaCore's `OperProgressProcessTask::manufacture_dual_chip`, `record_factory_state` and `restore_factory_state`). For each class in order: n = the smallest of target − stock, 芯片组 / 2, 芯片助剂 left and 10 (each takes 5 of a factory's 54 places); 芯片助剂 is shared, so one class is filled before the next gets any. Nothing is bought or converted; a class that cannot be made, or makes fewer, says why in a normal line (`先锋双芯片 [3213]: 0 of 4, making 2 (4 先锋芯片组 [3212] are enough for 2)`). Nothing to make at all: `dual chips: nothing to make`, no navigation. Otherwise:

- a factory: the base view (as for the workshop), a 制造站 tile looked for first and the view swiped to the left only when none is there (up to 3 times), the tile found by its colour stripe (MaaCore's `InfrastMfg`, else `InfrastMfgMini`; the tap goes right of the stripe, onto the tile). A tile with finished goods only collects them at the first tap, so while the base view still shows the tile is tapped again, at most 3 times. Then the bottom left button, and the production page must show (its facility list tab, `FacilityListTabMfg.png`, as MaaCore's `OperProgress@MfgPage`); another facility is left with the back arrow; 3 attempts;
- the line's product, by one match task per flag of MaaCore's record_factory_state (赤金, 作战记录, 源石碎片, 芯片). Not recognised: a warning, nothing is changed;
- per class: MaaCore's `ChooseProductList`, `ChooseChipTab`, `ChooseDualchip-<role>`; the page must show its 执行更改? dialog (a short ingredient keeps the list open: a warning, skipped); `ClickProductIncrease` n − 1 times; the number read back (two digits, about [860, 305, 80, 50]); anything but n: the cross, skipped. Then MaaCore's `ConfirmProductChange` chain (with its final confirmation), the page must show a chip product, a wait of 1 s a unit and 3 s, 收取. The stock follows (+ n, − 2n 芯片组, − n 芯片助剂) and a crafted line carries the ids: `stock crafting: crafted 2 [3213] in the factory, from 4 [3212] and 2 [32001]` (the depot applies it as any crafted line, 9.4);
- afterwards the line is set back, always: up to 3 tries, each with MaaCore's chain for the product (`ChoosePureGoldTab`, `ChooseBattleRecord`, `ChooseOriginiumShardTab`, which select it, set the number to the most and confirm) and checked by `VerifyProductChangedTo<product>`; a line that showed the product already needs nothing. A line that made chips is left as it is, as MaaCore does. Not set back: `ERROR the factory line could not be set back to 赤金, which it made before; it has to be set back by hand`, and the task fails (NavigationFailed). Stop while the line is changed: a WARN saying the same. A factory not reached, or its pages lost on the way, fails too;
- the last line: `dual chips: 2 made in 1 of 3 classes; the line makes its product again`.

**Dry mode**, for checks on a device only, by environment (`MAA_WEBUI_STOCK_DRY=1`, never set or passed on by the app): every workshop want is opened and recognised, whatever the stock, nothing is crafted, and each result is printed; for dual chips a factory is entered, its product named, its chip list opened, each wanted class looked for without a tap, and the list left with the back arrow. `MAA_WEBUI_STOCK_WAITS=<settle ms>,<plan ms>[,<factory ms a unit>,<factory margin ms>]` shortens the waits for the tests.

**Seen on a device** (MaaCore v6.23.4, Official client): from the main menu through the base to the workshop, all 6 gold, 21 purple and both 技巧概要 items were found, opened and recognised (about 8 s an item in the order above), and all eight dual chips in a factory's chip list. Real runs: one D32钢 and one 卷3 (1 min 35 s, most of it for the first choice of an operator) and one 特种双芯片 (49 s; the line back on 赤金 with the number at the most). The stock kept while crafting matched the next scan except for a by-product of the workshop, which is not counted. A scan takes 10 to 25 s, and a run with nothing below its target ends right after it. Changing a line and setting it back drops the progress of the piece it was working on. In a first long run the 5th craft's 获得物资 screen came later than MaaCore looks for it (4 looks, about 6 s after the tap; 2 of 56 crafts needed the last look) and nothing closed it, so the plan ended: hence the longer wait in `native/synthesis_tasks.json` (`MiniGame@MaterialSynthesis@Start` with `MaaWebuiSynthesisObtainWait`, about 30 s, for every run that loads the file) and `MaaWebuiStockReward` on the way to the base view. A run of 28 min then crafted 8 items to their targets and ended as planned for lack of rested operators. After 收取 the game's 完成制造 banner covers the 产品 label, which opens the product list, for about 5 s, so the list is looked for about 7 s (`PRODUCT_LIST_RETRIES`); with that three classes in a row were made (1, 1 and 3, the number read as 03). MaaCore remembers the operators of its last full look at the list, so one who recovers during a run counts from the next run on. Not seen on a device: numbers from 04 to 10 in the factory, a line that made 作战记录 or 源石碎片, other clients.

**Seen on the real MaaCore (v6.23.4) with a device simulator** (an adb stand-in showing real screens; recipe pages other than 卷3's are composed from the empty recipe page and MaaCore's item icon; for the factory the 贵金属 list, the dialog after choosing 赤金 and the page after a change are composed from real screens): all five groups from a base view at its far right end (29 items, then 8 of 8 dual chips in the chip list, in dry mode), and a real 双芯片 run: a factory tile tapped twice (finished goods), 赤金 recorded, 2 先锋双芯片 made with the number read back, a short class skipped, a wrong number (03 asked, 02 read) cancelled with the cross, the line set back to 赤金 and checked.

## 8. HTTP API

JSON in, JSON out. Errors: `{"error": "message", "field": "optional.path"}` with a 4xx/5xx status.

| Method and path | Body | Result |
|---|---|---|
| `POST /api/enabled` | `{"enabled": bool}` | this instance's timer switch (12.4); answers like `GET /api/state` |
| `GET /api/state` | | `{"run": {"state": "idle|starting|running|stopping", "kind": "queue|task|niuza|update|null", "label": "", "started_at": iso, "ended_at": iso, "exit_code": int}, "next_timer": iso or null, "next_update": iso or null, "container": {"configured": bool, "stop_at": iso or null}, "touch": bool, "enabled": bool, "setup_hint": bool}`; `enabled` is the timer switch (12.4); `setup_hint` whether 一键长草 shows the first-visit hint (11); `touch` is `MAA_WEBUI_TOUCH` (9.3); `next_update` is `null` while automatic updates are off; `container` says whether `MAA_WEBUI_CONTAINER` is set (never its name) and when a stop is planned (9.2) |
| `POST /api/setup-hint` | `{"show": false}` | ends the first-visit hint for good (11), exactly that body (400 otherwise); answers like `GET /api/state` |
| `GET /api/log?after=<seq>` | | `{"boot": "", "lines": [{"seq": 1, "ts": iso, "level": "info|warn|error|debug", "text": ""}], "last_seq": 1}` |
| `GET /api/log/stream` | | server-sent events: first `hello` (`{"boot": "", "last_seq": 0}`), then `line` (one log line object, `id` = `seq`) and `state` (the `run` object), and `enabled` (12.4), `depot` (`{}`, the stock has changed, 9.4), `stages` (`{}`, new stage table drops, 6.4) and `setup_hint` (`{"show": false}`, the first-visit hint has ended, 11) |
| `GET /api/catalog` | | `{"tasks": {"<Type>": schema}, "order": [...], "minigames": {...}, "i18n": {"zh": {...}, "en": {...}}, "cli_types": ["StartUp", …]}`; `cli_types` are the types the installed maa-cli knows plus the web UI's own types whose maa-cli types it knows (`StockCraft`: Depot and Custom), so the page offers them as supported |
| `GET /api/options/<source>` | | `{"options": [...]}`, 404 for an unknown source. `stages` (6.4): `{"options": [event or permanent entry], "game_day": "YYYY-MM-DD", "weekday": 1-7, "resource_collection": bool, "activity": bool, "fetched_at": iso or null, "source": "remote|cache|none"}`; event entry `{"value", "label": {zh, en}, "kind": "event", "open": bool, "usable": bool, "reason": "|core_too_old|no_resource|not_in_resource", "event": "", "start": iso or null, "expire": iso, "minimum_required": "", "drops", "drop_text", "table_drops"?: ["<item id>", …]}`, permanent entry `{"value", "label", "tip"?, "kind": "permanent", "open": bool, "days": [...], "hidden"?: true, "drops"}`; `drops` is `[["<item id>", …], …]`; plus `"main_drops": {"<stage code>": "<item id>"}`, `"table_drops": {"<stage code>": ["<item id>", …]}` and `"items": {"<item id>": {"name": {"zh"?, "en"?}, "count": int or null}}` (6.4). About 15 KB without the stage table, 30 KB with it (about 480 codes in `table_drops`, 2026-12). `operators` (6.5): `{"options": [{"name", "name_en", "role", "rarity", "shared"?: true}], "available": bool}` |
| `GET /api/queue` | | `{"tasks": [...], "rev": "hash"}` |
| `PUT /api/queue` | `{"tasks": [...], "rev": "hash"}` | new `{"tasks", "rev"}`; 409 when `rev` is stale |
| `POST /api/queue/import` | `{"text": "<maa-cli task JSON>", "mode": "append|replace"}` | new `{"tasks", "rev"}` |
| `POST /api/run` | `{"kind": "queue"}`, `{"kind": "task", "id": ""}`, `{"kind": "niuza", "value": "", "options": {}}` | the `run` object; 409 when a run is active. `task` of a `StockCraft`: 400 with `"field": "params.<key>"` when no box can be used, `"field": "type"` when the hook cannot be used (7.2). `queue`: 400 when no task is enabled, or when nothing is left once `StockCraft` tasks are left out (5); 400 with `"field": "weekdays"` plus `"weekday"` (1-7) and `"game_day"` (`YYYY-MM-DD`) when tasks are enabled but none is scheduled for the game day (section 5). `niuza`: 400 with `"field": "options.count"` when the 合成数量 is not an integer from 0 to 999 or cannot be used (7.1) |
| `POST /api/stop` | | the `run` object |
| `GET /api/niuza` | | `{"entries": [entry + {"usable": bool, "reason": ""}], "fetched_at": iso or null, "source": "remote|cache|none"}` |
| `POST /api/niuza/refresh` | | same as `GET /api/niuza`, after fetching |
| `GET /api/config` | | `{"config": {...}, "rev": "hash"}` |
| `PUT /api/config` | `{"config": {...partial sections...}, "rev": "hash"}` | new `{"config", "rev"}`; 409 when stale |
| `POST /api/connection/test` | | `{"ok": bool, "steps": [{"name": "", "ok": bool, "detail": ""}]}`; when it fails and the configured container is not running, a last step `container` says so; when it succeeds, the first-visit hint ends (11) |
| `GET /api/screenshot.png` | | PNG, or 503 with an error body; with `"code": "container_off"` when the container is not running, which the panel shows as a black screen of the picture's size with a short text |
| `POST /api/touch` | `{"action": "tap", "x", "y"}`, `{"action": "swipe", "x1", "y1", "x2", "y2", "duration_ms"}` or `{"action": "key", "key": "back"}` | `{"ok": true}`; 403 unless `MAA_WEBUI_TOUCH=1`, 409 during a run or a container start or stop, or before any screenshot; 400 for anything else than these exact fields (9.3) |
| `GET /api/versions` | | `{"webui": "", "maa_cli": "", "maa_core": "", "resource": {"last_updated": "", "activity": ""}}` |
| `POST /api/update` | `{"target": "hot-update|core|cli|all"}` | starts a run of kind `update` (label: the target); 409 when a run is active. `all` is what the automatic update runs |

Pages: `GET /`, `GET /farm` (一键长草), `GET /niuza` and `GET /settings` all return the same single-page shell (`templates/index.html`), with the tab to show first passed to the template; `/` shows 一键长草. An instance has no instance selector and no `/api/instances`: those are the gateway's (12.3, 12.5). Static files under `/static/`.

Behind the gateway (12.5) the browser sees an instance under `/<slug>`, and the gateway names that prefix in `X-Forwarded-Prefix`. The instance takes it only when it is exactly `/` plus a slug (`^/[a-z0-9][a-z0-9_-]{0,31}$`), else it counts as none. With a prefix the shell carries it (`data-prefix` on `<body>` and every `href` and `src` of the template) and the name badge links to `/`; without one the page is as on the instance's own port. So one instance serves both at the same time. Nothing else on the instance depends on the header.

`boot` is a random id chosen when the server process starts; `seq` restarts at 1 with every process. A client that sees a new `boot` drops its remembered `seq` and takes the log from the beginning. `/api/state` carries `boot` too. `GET /api/log` and `GET /api/log/stream` accept an optional `boot=<id>` query parameter: when it names another process, the log is sent from the beginning regardless of `after` / `Last-Event-ID`.

Request guards, applied to every request (the gateway applies the same ones with its own hosts before it passes anything on, 12.5):
- `Host` must be `<host>:<port>` as configured, a loopback name with the configured port, or listed in `MAA_WEBUI_ALLOWED_HOSTS`; otherwise 421.
- A present `Origin` must be `http://` or `https://` plus an accepted host; otherwise 403.
- Methods other than GET/HEAD need `X-MAA-WebUI: 1`, and `Content-Type: application/json` when they carry a body; otherwise 403 / 415.
- A request with `Sec-Fetch-Site: cross-site` is refused with 403, except a top-level navigation (`Sec-Fetch-Mode: navigate`) to one of the page URLs (`/`, `/farm`, `/niuza`, `/settings`).

Response headers on everything: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`. The page shell also gets `Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`, so the front end has no inline scripts, no inline `<style>` and no `style=""` attributes in markup (setting styles from JavaScript is fine).

## 9. Runner

- One run at a time. States: `idle` → `starting` → `running` → `stopping` → `idle`.
- Each run gets its environment from the caller: the child environment of section 5, plus the 合成数量 variables for that run only (7.1).
- The child runs in its own process group. stdout and stderr are merged and read line by line; ANSI escapes are stripped; the level is taken from maa-cli's `[… LEVEL]` prefix when present.
- Every line goes to an in-memory ring (5000 lines, monotonically increasing `seq`), to `logs/YYYY-MM-DD.log`, and to stream subscribers. The runner adds its own lines for start, stop and exit code. Each line of the child is then read for the depot stock (9.4), unchanged in the log.
- Stop: SIGTERM to the group; SIGKILL after 20 s. App shutdown stops a running child the same way.
- `update` runs execute their target's commands through the same runner: `hot-update` is `<maa> hot-update`, `core` is `<maa> update` (MaaCore and the resource), `cli` is `<maa> self update`, `all` is `<maa> self update` then `<maa> update`.
- With the installation lock (9.1) each command runs under `maa_webui/lockhold.py`, which holds the lock and starts the command; the `$ …` line names the command itself, and the run ends with the command's exit code or signal (127 when the holder cannot start it).
- A run with several commands starts each one when the previous has ended, also when it failed (a maa-cli built without the self-updater exits with an error there). Each command gets its `$ …` line and its exit line. A stop ends the sequence; a command that cannot be started ends the run with `exit_code` `null`. The run's `exit_code` is that of the last command that ran, so `all` with a failed `self update` and a good `update` reports 0; the failure stays in the log.

### 9.1 Installation lock

All instances (12.1) use the same maa-cli, MaaCore and resource. An update replaces those files, so it must not run while another instance runs maa, and the other way round.

- One file, `.maa-webui.lock` in maa-cli's data folder, the parent of the resource folder (`~/.local/share/maa`, beside `resource/`, `lib/` and `MaaResource/`, none of which it is inside; maa-cli does not clean that folder). When it cannot be opened there (an installation in a folder this user cannot write), `maa-webui-<uid>-<hash of that folder>.lock` in `$XDG_RUNTIME_DIR`, else in the temp folder. All instances of one user compute the same path from the same resource folder.
- `flock`: every run that is not an update takes it shared, every update (any target, manual or automatic) exclusively, for all of its commands. It is taken with `LOCK_NB` before the runner is reserved, so taking it never waits and never blocks the event loop.
- The web service keeps its descriptor (close-on-exec) for the whole run and passes it to `lockhold.py`, which holds it and starts the command without it. The lock therefore lasts as long as the command, also when the web service is killed first, and ends with the command. The command and what it starts never inherit it: adb daemonizes its server, which would otherwise keep the installation locked for good.
- Released when the run ends in any way: normal end, stop, a command that cannot start, a killed command, a start that fails before maa runs.
- A run asked for while another instance updates: 409, `another maa-webui instance is updating the MAA installation (maa-cli, MaaCore, resource); start again when it has finished` (Link Start!, single task, 牛杂). An update asked for while another instance runs maa: 409, `another maa-webui instance is running maa on the same MAA installation; the update can start when it has ended`. Runs of several instances at the same time are fine.
- Timers and automatic updates: section 10.
- Each `maa run` downloads the hot-update files into maa-cli's cache (`~/.cache/maa`, also shared) under a shared lock, so two runs may do it at the same time. Whether that write is atomic is not visible from the maa-cli sources at hand; with the cache's check interval the window is small. Not handled.

### 9.2 Device container

On Windows, MAA starts the emulator before a run and closes it some minutes after. With `MAA_WEBUI_CONTAINER` (the device runs in a Docker container, as with Redroid), an instance does the same with that container.

- The name comes from the environment only (`local.env` of the main instance or of an extra one; never taken from the project's file for an extra one, 12.1), checked against Docker's pattern at startup. `docker` (`MAA_WEBUI_DOCKER_BIN`) and adb are run with argument lists, never a shell. The page and the API never see the name: `/api/state` says only whether one is configured, and docker's messages in the log have the name replaced by `(container)`.
- Runs that use the device: queue, single task and 牛杂, by button or timer. Updates never touch the container.
- **Order with the installation lock (9.1):** the lock is taken first, when the run is asked for, so an update in another instance gives its 409 (or the timer's deferral) before the container is started. The container is then started while the shared lock is held: an update in another instance waits until this run has ended, wait included.
- **Start** (`container.start`): the request returns at once with the run in `starting`; in the background, `docker inspect` tells whether it runs. Running and booted (`adb connect` for a network address, then `sys.boot_completed` = 1): maa starts at once (`container: running and booted`). Otherwise `docker start` if it is not running, then `adb connect` and `getprop sys.boot_completed` every 2 s, at most 180 s, then 10 s more when it was started here. adb is the connection's `adb_path` (what maa-cli uses), else `MAA_WEBUI_ADB_BIN`; the address is the connection's. Log lines: `container: not running; starting it`, `container: waiting for Android to boot (at most 180 s)`, `container: booted; waiting another 10 s`, `container: ready`.
- During the wait the run is active (`starting`). 停止 and a forced timer cancel it at once, also during a docker or adb command (it is killed): `run stopped while waiting for the device's container; maa was not started`. Docker missing, an unknown container, a failing `docker start` or the boot timeout end the run with `exit_code` `null` and one line, `container: <reason>; maa was not started`; maa is not started.
- **Stop** (`container.stop`): when a run that uses the device has ended, whatever its result (also stopped by hand, also when its container start failed), a stop is planned `stop_delay_minutes` later: `container: stopping it at HH:MM (N min after this run) unless a run starts before`. A run that uses the device cancels it (`container: planned stop cancelled, a run has started`) and plans its own when it ends, so the delay starts again.
- When it is due and no run is active (an update or a timer waiting for one holds it off until later): if an enabled timer is due within 10 minutes, the stop moves to 10 minutes after that timer (`container: stop postponed to HH:MM, the timer at HH:MM is due; its run plans its own stop`); otherwise `adb disconnect <address>` (an adb server keeps retrying a device that is gone) and `docker stop`, then `container: stopped (adb disconnect, docker stop)`, `container: stop failed: <reason>` or, when a run has started meanwhile, `container: stop skipped, a run has started`. With `container.stop` switched off in the meantime: `container: stop skipped, stopping after a run has been switched off`.
- The planned time is kept in `state.json` (`container_stop_at`). A restart keeps it; one that came due while the service was down is moved to one delay after the start, with a line, so the container is not stopped at once.
- Start and stop never overlap: one lock in the instance. A run that begins while `docker stop` runs waits for it (`container: waiting for the container stop in progress`) and then starts the container.
- The container is never stopped for any other reason: not at service shutdown, not after an update. A stop under way at shutdown is waited for (at most 30 s).
- When the screenshot or the connection test fails and the container is not running, their error says so instead of adb's message.
- Several instances with different containers are independent. Two instances with the same container would start and stop it for each other: give each instance its own.

### 9.3 Touch input from the screenshot

The page has no login, so this is off unless `MAA_WEBUI_TOUCH=1` is in `local.env` (main or instance, never taken from the project's file for an extra instance). Off: `POST /api/touch` answers 403 and `/api/state` has `"touch": false`, so the page shows neither the 仅查看 box nor the Back button.

- Server: `{"action": "tap", "x", "y"}`, `{"action": "swipe", "x1", "y1", "x2", "y2", "duration_ms"}` (a long press is a swipe on one point) or `{"action": "key", "key": "back"}`, with exactly those fields. Positions are integers (not booleans) inside the size of the last captured picture, read from its PNG header; `duration_ms` is 50 to 3000; `back` is the only key. No text input, no other keys. 409 while a run is active (any kind but an update), while the container (9.2) is being started or stopped, and, for a position, before any screenshot has been taken. A failing adb (the device is gone) answers 503, naming a stopped container when that is the cause. The usual guards for changing requests apply.
- The command is `adb [-s <address>] shell input tap X Y`, `... input swipe X1 Y1 X2 Y2 MS` or `... input keyevent 4`. `adb shell` joins its arguments into a command line for the device's shell, so it is built only from fixed words and the checked integers. Actions run one at a time.
- The one-second sharing of screenshots never hands out a picture whose capture started before the last action ended.
- Page: a 仅查看 box beside 自动刷新, ticked by default and remembered in the browser. Ticked, the picture is only a picture and the Back button is hidden. Unticked, a press and release without moving taps, a drag swipes with its real duration (50 to 3000 ms), holding still for 0.5 s or more is a long press of that duration; Back sends the back key. Pointer events, primary button only (right click does nothing); the picture does not scroll the page on a phone while used. Positions are mapped from the displayed picture to its own pixels (`object-fit: contain`, bars ignored; a swipe ending outside is held to the edge). A small ring shows where it went. After each action a new picture is taken after 400 ms and again 1 s after the action; the next action waits for the first.
- Never on an old picture: when the shown picture is older than 10 s or the last refresh failed, a click only refreshes it, with a hint to tap again. While a run is active (not an update), clicks send nothing and a hint says a task is running; it goes away when the run ends. The rules are in `static/js/touch.js`.

### 9.4 Depot stock

The stock numbers of the stage field (6.4) come from this instance's own runs, as in the GUI (ToolboxViewModel), and are kept in `depot.json`:

```json
{"version": 1, "items": {"30012": 1543, "31093": 37}, "synced_at": "2026-12-15T05:10:00+08:00"}
```

- **Scan.** maa-cli 0.7.8 prints a Depot task's `SubTaskExtraInfo` as `Depot: ` and the whole message as pretty JSON over many lines (`process_subtask_extra_info`): MaaCore v6.23.4 sends one per page while it scans, with `details.done` false, and one at the end with `done` true (`DepotRecognitionTask::callback_analyze_result`, `what` `DepotInfo`). `details.data` is a string holding `{"<item id>": count}`; an object there, and the older `arkplanner.object.items` (`id`, `have`), are read as well. A line whose message (without maa-cli's prefix) is `Depot: {` opens a block; lines starting with a space and a lone `}` continue and close it; any other line in between is not part of it and is read on its own. Only a block that parses, with `done` true and at least one item, replaces the stock and sets `synced_at`; an empty result keeps the stock, as in the GUI. A block cut off by the end of maa, replaced by a new `Depot: {` or longer than 4 MiB is dropped. A result on one line is read too.
- **Crafts.** The material synthesis hook (7.1, 7.2) prints one line for each craft MaaCore saw through, at any depth, with the item id: `synthesis count: crafted 3 [30165] (3/14)`, `stock crafting: crafted 2 [31094] of the top ingredient (depth 1)`. Each adds the units to the item and takes units times its amount from each ingredient of its recipe (the `formula` of the client type's `item_index.json`, else the base one), never below 0, only to a stock that has been scanned; an item the stock does not list starts at the crafted units. Crafts do not change `synced_at`.
- **Drops.** maa-cli prints `Drops: <name> × <count>, …` once per battle: `details.drops` of MaaCore's `StageDrops`, that battle's drops (the GUI adds the same numbers, `addQuantity` of `stats`). The summary maa-cli prints at the end (`1. …`, `total drops: …`) is never read, so nothing is counted twice. Names become item ids through the `item_index.json` of the instance's client type (the base one for Official and Bilibili, `global/<client>/resource/` for the others, the hot-update copy first), numeric ids only; a name of two items, or not there, is skipped. As in the GUI, drops are added only to a stock that has been scanned (without one there is nothing to add to), never furniture parts (3401), carbon (3112 to 3114) or EXP (5001), and an item the scan did not list starts at the dropped count. Drops do not change `synced_at`.
- **File.** Written atomically after each change, one write at a time. Read at startup only (a file changed while the service was stopped is taken then); missing or invalid (`version` not 1, `items` not an object of whole counts >= 0, `synced_at` not a string): no stock, with a warning line for an invalid one. `synced_at` stays in the file; the page never shows it.
- **Live.** Each change sends `event: depot` on the log stream (section 8), and open pages fetch the stage source again.

## 10. Scheduler

- Wakes every 20 s, and at once when a run ends. A timer fires when it is enabled, the local `HH:MM` matches, and that date+time slot has not fired yet (kept in `state.json`).
- `timers.force` off: idle, start the queue (one line, `timer HH:MM: starting the task queue`); busy, skip with one line. The game is never closed.
- `timers.force` on (the GUI's 强制定时启动, "stop current task, restart game and start new tasks"), on every timed start, also when nothing is running: stop the current run if there is one (one line) and wait for idle, then start the queue with the game closed first (section 5), with the line `timer HH:MM: closing the game, then starting the task queue`. The GUI's 10-second countdown with a cancel button is not reproduced.
- A running `update` (manual or automatic) is never interrupted, not even with `timers.force`: the timer is deferred, with one log line, and starts the queue (one more line; with `timers.force` the game is restarted first, as above) at the first tick after the update has ended. If the update still runs 30 minutes after the timer fired, the timer is dropped with a log line. If another run has started by the time the update ends, the ordinary busy rule above applies. One deferral at a time; a later timer replaces it. Waiting never blocks the tick.
- An update in another instance (9.1) is waited for the same way, with `timer HH:MM: another instance is updating the MAA installation; the task queue starts when it ends (waiting at most 30 min)`, then `timer HH:MM: the update has ended; starting the task queue`, or the same drop line after 30 minutes. A timer that starts the queue just as another instance begins an update is deferred too.
- The plan is decided before anything is stopped. A timer that fires on a game day for which no enabled task is scheduled (section 5: every enabled task has a weekly schedule that leaves the day out) logs one warning, `timer HH:MM: no enabled task is scheduled for <Weekday> (game day <YYYY-MM-DD>); nothing was started`; with no task enabled at all it logs `timer HH:MM: no task is enabled` (error). Either way it does nothing else: it does not stop a run or close the game (`timers.force`), wait for an update or start anything. A deferred timer that comes due on such a day ends the same way.
- `next_timer` in `/api/state` is the next enabled slot, `null` while the timer switch is off (12.4).
- Every timed start, a slot that came due or a deferred timer resuming, goes through one method, which first checks the timer switch (12.4).
- Automatic updates (`updates.auto`): a run of kind `update`, label `auto`, executing target `all` (section 9) after a first log line saying it is the automatic update. It is due `interval_hours` after the anchor and starts at the first tick where it is due, the runner is idle and no timer is deferred; it never starts while a run is active.
- While another instance runs maa (or updates), the due automatic update waits: one line, `automatic update: waiting, another maa-webui instance is running maa on the same MAA installation`, and it starts at the first tick after that. It does not move the anchor. With several instances, one with automatic updates is enough: they share the installation.
- The anchor is set to the current time (to the second) when the option is switched on, and again when an automatic update ends, whatever its result. One that cannot start at all (no maa-cli) counts as ended, with a log line, so it is not retried on every tick. Changing the interval keeps the anchor. Switching off clears it; switching on again sets a new one.
- The anchor is kept in `state.json` (`update_anchor`, ISO time), so a restart neither starts an update at once nor loses the schedule. A `state.json` without it (older version) while the option is on gets the current time as anchor on load.
- `next_update` in `/api/state` is the anchor plus the interval, `null` while the option is off. It can lie in the past while the update waits for a run to end.

## 11. Front end

- One page with three views switched in place from a top bar, like the GUI's tabs: 一键长草, 牛杂, 设置, plus the timer switch (12.4) and a run-state badge. Switching does not reload: the log keeps its scroll position and half-edited forms are kept. Each view has its own URL (`/farm`, `/niuza`, `/settings`) through the History API, so refresh, back/forward and bookmarks work; `/` shows 一键长草 and keeps its address. Behind the gateway the addresses carry the instance's prefix (`/second/farm`, 12.5) and the name badge in the top bar is a link to the instance selector at `/` (12.3).
- **URLs.** Every URL the front end builds (API requests, the event stream, the screenshot, the tabs and the History API) goes through `static/js/prefix.js`, which puts the page's prefix (`data-prefix`, checked against the same pattern, empty on the instance's own port) in front of the instance's own path. The shell's links and assets carry it from the template; module imports are relative. No request leaves the prefix.
- **Browser storage.** One key, `maa-webui.screenshot` (the screenshot panel: open, 自动刷新, 仅查看, 9.3). It belongs to one instance: behind the gateway every instance has the gateway's origin and so the same storage (12.5), and 仅查看 unticked on one instance must not untick itself on another. So the key is `maa-webui.screenshot@<slug>` there, and `maa-webui.screenshot` on an instance's own port, whose origin is its own. Nothing else is kept in the browser: no other keys, no session storage, no cookies.
- One log panel and one event stream are shared by the 一键长草 and 牛杂 views, and so is the screenshot panel below the log: its auto-refresh (every 3 s, one request at a time) runs while the panel is open, 一键长草 or 牛杂 is shown and the browser tab is visible; when that becomes true again (switching back from 设置, opening `/niuza` directly, returning to the tab) a picture older than 3 s is replaced at once.
- 一键长草: three columns. Left: task checklist (checkbox, name, select to edit, drag to reorder), 全选 / 清空 / 反选, add / rename / duplicate / delete, 任务完成后, and the Link Start! / 停止 button. Middle: settings of the selected task with 常规设置 / 高级设置 tabs, plus 周计划 for task types with `weekly_schedule` (the two tabs fill the row otherwise; selecting a task without it while 周计划 is shown switches to 常规设置). 周计划 has seven checkboxes, Monday first, all ticked for a task that has no schedule, the GUI's hint that the days follow game time (04:00 day change), and a note when no day is ticked; changes save like every other queue edit. When Link Start! finds nothing scheduled today, the page says so in its own language, naming the day. Right: log, and a collapsible screenshot panel. Columns stack on narrow screens.
- **First visit.** While no device has ever answered this instance, 一键长草 shows a small hint over both columns: no device has answered yet, enter its address under 设置 → 连接设置 and test the connection, with a button that opens that section and a close button (不再显示). It ends for good, per instance, when the connection test succeeds, when a run that uses the device (queue, single task, 牛杂) ends with exit code 0, or when it is dismissed (`POST /api/setup-hint`); a dismissal and a successful connection test are in `state.json` before they answer, and the event stream tells open pages. Kept as `setup_hint` in `state.json` (runtime state, not a setting). A `state.json` without it is decided once, at the start: no hint when maa-cli's profile (`maa/profiles/default.json`, rendered before every run) exists, so an installation that has run before never sees it.
- 牛杂: entry list by category on the left, tip + options + start button in the middle, log on the right. Entries that spend currency ask for confirmation; for 缺口材料合成 with a 合成数量 above 0 the confirmation also names that number (7.1).
- 设置: sections 连接设置, 容器 (only when `/api/state` says a container is configured: 运行前启动容器, 运行结束后停止容器, the delay in minutes, the planned stop, and a help line saying the container is set in `local.env`), 游戏设置, 定时执行, 性能设置, 软件更新, 界面设置.
- The form renderer is generic over the field format of 6.1. It edits only the keys named by fields and never drops unknown keys.
- No external assets, no build step. Light and dark through `prefers-color-scheme`.

## 12. Install script

`scripts/install.sh [--setup | --yes | --check] [--no-service]`. On a terminal (stdin and stdout), a new installation (no `local.env`, no main `config.json`, no extra instance) asks the questions of 12.6 after step 1, writes the answers after step 5 and ends with the readiness check; without a terminal, or with `--yes`, it asks nothing and does exactly the steps below. An existing installation is never asked and never changed: the steps run as below, with one line saying that `--setup` asks the questions. `--setup` asks on an existing installation too (it needs a terminal); `--check` runs only the readiness check of 12.6. Nothing runs `sudo`; what needs it is printed for the user.

1. Create `.venv` and install `requirements.txt`.
2. Find maa-cli: `MAA_WEBUI_MAA_BIN` from `local.env`, else `data/bin/maa`, else `maa` on `PATH` (its absolute path is then written to `local.env`, because a systemd user service often has a shorter `PATH` than a login shell), else download the latest release archive for this CPU from `github.com/MaaAssistantArknights/maa-cli`, check its SHA-256 against the digest GitHub's release API reports, and unpack `maa` to `data/bin/maa`.
3. If MaaCore is not installed, run `maa install`.
4. Create `local.env` from `local.env.example` when missing.
5. Build the 合成数量 hook (7.1) with `CC` (environment, else `local.env`) or `cc`. Without a compiler, or when the build fails, it says so and goes on: only that option is refused at run time, and the backend tries the build again then.
6. Unless `--no-service`: render `systemd/maa-webui.service.template` into the user's systemd directory, reload, enable and start it.

### 12.1 Extra instances

One instance manages one device. More devices: more instances from the same checkout, each with its own port, settings, task list and data, sharing maa-cli, MaaCore and the resource (and the lock of 9.1).

- An extra instance is `instances/<name>/` (git-ignored) with its own `local.env` and, by default, `data/`. Names: letters, digits, `-` and `_`, at most 32, starting with a letter or digit, checked by the scripts in the C locale.
- `scripts/run.sh NAME` loads the project's `local.env`, drops `MAA_WEBUI_PORT`, `MAA_WEBUI_ALLOWED_HOSTS`, `MAA_WEBUI_DATA`, `MAA_WEBUI_NAME`, `MAA_WEBUI_CONTAINER`, `MAA_WEBUI_TOUCH` and `MAA_WEBUI_SLUG` (from that file or the caller's environment), then loads `instances/NAME/local.env`; `MAA_WEBUI_DATA` defaults to `instances/NAME/data` and `MAA_WEBUI_NAME` to NAME. It stops with an error, never falling back to the main instance's port or data, for an invalid name, a missing `instances/NAME/local.env` or one without `MAA_WEBUI_PORT`. A maa-cli the install script put in the main data folder (`data/bin/maa`) is used when `MAA_WEBUI_MAA_BIN` is not set. Without NAME: as before. The shared shell code is `scripts/common.sh`.
- `systemd/maa-webui@.service.template` is the user unit template `maa-webui@.service`, the same settings as `maa-webui.service`, running `scripts/run.sh %i`.
- `scripts/add-instance.sh NAME PORT [--container CONTAINER] [--no-service]`: checks the name and the port (a number from 1 to 65535, not the main instance's (`local.env`, default 3001) nor another instance's, nothing listening on it), creates `instances/NAME/` (700) and its `local.env` (600) with `MAA_WEBUI_PORT`, `MAA_WEBUI_NAME` and, with `--container`, `MAA_WEBUI_CONTAINER` (checked against Docker's pattern), renders the unit template, then `systemctl --user daemon-reload`, `enable` and `start maa-webui@NAME.service`. Run again it leaves an existing `local.env` as it is (another PORT for it is an error) and installs and starts the unit again. It ends by naming the instance's path behind a gateway, `/<NAME in lower case>/`; a running gateway lists it without a restart.
- Removing an instance: `systemctl --user disable --now maa-webui@NAME.service`, then delete `instances/NAME`. There is no script for it.

### 12.2 Opening the device in scrcpy

`scripts/scrcpy.sh [NAME] [--detach] [-- SCRCPY_ARGS...]`, the Linux counterpart of a Windows launcher that starts the emulator and opens scrcpy.

- No NAME: the main instance; NAME: an extra one, with the same name check, settings loading and errors as `run.sh` (`load_settings` in `scripts/common.sh`).
- It needs `scrcpy` on `PATH` and a display (`DISPLAY` or `WAYLAND_DISPLAY`), checked first. Then `python -m maa_webui.container` reads the instance's `config.json` directly (address and `adb_path`; the web service need not run, nothing is written) and, with `MAA_WEBUI_CONTAINER`, runs the same `Container.prepare` as a run (9.2), whatever `container.start` says: opening the window is an explicit request. Without it, only `adb connect`. Progress lines go to the terminal. While Android boots it checks that the container still runs and starts it again if not, so a `docker stop` of the web service that was under way does not leave it off.
- Then `scrcpy -s <address> --no-mouse-hover --no-audio --video-bit-rate=2M --max-fps=10 --window-title=<title> [SCRCPY_ARGS...]`, with `ADB` set to the same adb. Title: `MAA_WEBUI_NAME` (an extra instance's defaults to its NAME), else the address.
- It never plans or cancels a container stop, and an open window does not hold off one the web service has planned, as on Windows.
- `--detach`: scrcpy runs in its own session (`setsid`) and the script returns after 2 s, when scrcpy is still running, so a terminal window opened by a launcher can close. If scrcpy ended at once with an error, its last lines are shown.
- Errors (scrcpy missing, no display, unknown instance, container not found, docker missing, boot timeout, scrcpy ending at once) give one `error: ...` line and exit code 1; with `--detach` and a terminal on stdin the script then waits for Enter.
- `--install-launcher` writes `maa-webui-scrcpy[-NAME].desktop` to `${XDG_DATA_HOME:-~/.local/share}/applications`: `Terminal=true`, `Exec` running the script with `--detach`, the path quoted and escaped as the Desktop Entry specification asks.
- `MAA_WEBUI_BOOT_TIMEOUT` and `MAA_WEBUI_BOOT_SETTLE` (seconds) replace the 180 and 10 of 9.2 for this entry point only; they exist for the tests.

### 12.3 Instance selector

One address for all instances of a checkout: the gateway's `/` (12.5) lists them as large boxes, and a click opens that instance under the gateway.

- **Where.** On the gateway only. An instance has none: its `/` is 一键长草, the main instance's too, so an instance opened on its own port behaves as a single installation.
- **List.** The main instance, then every `instances/<name>/local.env` with a valid name, each read by running `bash` with `scripts/common.sh` `load_settings ROOT [NAME]` (as `run.sh` does, in the gateway's environment without its `MAA_WEBUI_*` values), taking `MAA_WEBUI_NAME`, `MAA_WEBUI_HOST`, `MAA_WEBUI_PORT` (the main instance: default 3001) and, for the main instance, `MAA_WEBUI_SLUG`. Each file is read again only when it, the project's `local.env` or `common.sh` changes (time and size), and the gateway looks at most once a second, so instances added or removed show up without a restart. One that does not load (no port, not a port number, an error, more than 5 s) or has no slug of its own (12.5) is left out, with a line in the gateway's log once per change. Order: the main instance, then by port, then slug.
- **Status.** `GET /api/instances` (12.5): every instance's `GET /api/state`, the main instance's included, asked in parallel over HTTP with a 1.5 s limit each; no answer, an error status or an answer that is not a state is `offline`. One result is shared for 2 s; the asking never blocks the event loop. An instance bound to `0.0.0.0` or `::` is asked on `127.0.0.1` or `[::1]` with that as the Host value (which its guard accepts), one bound to an address or name on that address or name. Only slugs, names, run state, the run's label, the next timer and the timer switch (12.4) leave the gateway; no ports, no paths, no container names.
- **Page.** Two equal columns at every width, phones included, one box per instance, rows that fill the height up to 230 px each. The name is the main text of the box (cut off with an ellipsis when too long; the main instance without `MAA_WEBUI_NAME` shows 主实例 / Main); under it a small status line (运行中 with the run's label, 正在启动, 正在停止, 空闲 or 离线, each with its own mark: a play or stop mark, a ring, a cross and a dashed box) and the next timer when there is one. The boxes are drawn at once from the list the page was served with; the states arrive from `/api/instances` right after, then every 5 s while the page is visible and at once when it becomes visible again. A changed list rebuilds the boxes.
- **One instance.** With exactly one instance in the list, `/` redirects (302) to that instance's `/<slug>/farm` (the query kept) instead of showing a page with one box; `/?list` shows the selector whatever the number. No instance: the empty selector.
- **Links.** Each box is a plain link (`<a>`, same tab, so middle click and open-in-new-tab work, with a visible keyboard focus) to `/<slug>/farm` on the gateway, the main instance's included; an offline box stays a link (the gateway then shows its page for an instance that does not answer). Behind the gateway the name badge in an instance's top bar links back to the selector at `/?list`, with a tooltip, so that with one instance it does not lead back to the same page; on the instance's own port it stays plain text. The gateway's own pages (no such instance, an instance that does not answer) link to `/?list` for the same reason.
- **Language.** `?lang=zh|en`, else the first of Chinese and English in the browser's `Accept-Language`, else Chinese. The gateway has no settings of its own for it.

### 12.4 Timer switch

One click per instance that keeps its timers from starting anything, like closing the MAA GUI on Windows (its timers stop with it), while the page stays usable.

- **State.** `timers_enabled` in `state.json`, true by default; a `state.json` without it means on. It is the scheduler's runtime state, like the fired slots, not a setting: `config.json` stays what the settings page edits (and `PUT /api/config` cannot change the switch), and the timer settings themselves are never changed by it. Written before `POST /api/enabled` answers.
- **Off.** A timer that comes due does nothing at all: it stops no run (also with `timers.force`), starts or restarts nothing, opens no container, logs `timer HH:MM: skipped, timers are switched off` and counts as fired, so switching on a moment later does not start it. A timer waiting for an update is dropped when switching off (`timer HH:MM: dropped, timers are switched off`). The check is made in one place, the scheduler's timed start, which every timer path goes through. `next_timer` is `null`.
- **Not affected:** Link Start!, single tasks and 牛杂 started on the page or through the API, manual and automatic updates, the screenshot, touch input, scrcpy, settings, and a container stop that is planned. Switching off never stops a run, whoever started it, also not a timed one that was accepted before (one waiting for its container included); 停止 is there for that. Switching on starts nothing by itself.
- One log line for each change (`timers switched on`, `timers switched off: timed runs do not start; starting by hand works as before`); switching to the state it already has changes nothing and logs nothing.
- **API.** `POST /api/enabled` `{"enabled": bool}` on every instance, exactly that field, a boolean; behind the gateway the top bar sends it to `/<slug>/api/enabled`. The selector's boxes use the gateway's `POST /api/instances/enabled` `{"slug", "enabled"}` (12.5) for any instance in its list, the main one included, which is sent as `POST /api/enabled` to the address and Host value its state is asked on (12.3), with `X-MAA-WebUI: 1`, a 3 s limit, no redirects; afterwards the shared status result is dropped, so the next poll shows the change. Both go through the usual guards. A change is announced on the instance's event stream (`event: enabled`), so its open pages follow at once.
- **Page.** In the top bar of every view, a switch (`role="switch"`, a button, so Enter and Space work) that says 定时已启用 / 定时已停用 (Timers on / Timers off) and moves a knob; off, it is drawn in the warning colours. One click, no confirmation. 定时执行 says, in place of the next start, that the timers are off, that the times are kept and that starting by hand is not affected. No start button changes.
- **Selector.** Every box has the same switch in a strip at its foot. The strip is a sibling of the box's link laid over the link's bottom padding, not inside the `<a>`, so a click on the switch or beside it never opens the instance; on a phone the switch fills the strip's width at 40 px high. A box shows its run state as usual and 定时已停用 in place of the next timer, with a slightly darker background. A box whose instance is offline, or has not answered yet, has no switch. An error (offline, refused) is shown in the strip. A box changed here keeps its new state against an answer that was asked for before the change.

### 12.5 Gateway

One address and port for all instances of a checkout, the one to reach from elsewhere: `python -m maa_webui.gateway`, started by `scripts/run-gateway.sh` as the user unit `maa-webui-gateway.service`. A process of its own, not part of any instance: an instance that is down affects neither the others nor the selector, and every instance stays reachable on its own port.

**There is no login.** Whoever reaches the gateway's port controls every instance and its device. It belongs on the home network; it must not be opened or forwarded to the internet as it is.

- **Settings.** `gateway.env` in the project root (git-ignored; `gateway.env.example`), loaded by `scripts/run-gateway.sh`. The instances' settings are read as in 12.3; nothing else is configured.

| Variable | Default | Meaning |
|---|---|---|
| `MAA_WEBUI_GATEWAY_HOST` | `127.0.0.1` | bind address |
| `MAA_WEBUI_GATEWAY_PORT` | `3000` | bind port; not a port number: the service refuses to start |
| `MAA_WEBUI_GATEWAY_ALLOWED_HOSTS` | empty | extra `host[:port]` values accepted in the `Host` header, comma-separated |

- **Instances behind it** should listen on `127.0.0.1` only (`MAA_WEBUI_HOST=127.0.0.1` in the project's `local.env`, which the extra instances share unless they set their own), so the gateway is the only way in from other machines. Nothing changes that for you; the gateway reaches an instance on whatever it is bound to (12.3).
- **Slugs.** An extra instance is `/<its NAME in lower case>`; the main instance is `/<MAA_WEBUI_SLUG>` from the project's `local.env`, in lower case, default `/main`. A slug is letters, digits, `-` and `_`, at most 32, starting with a letter or digit. Reserved, never a slug: `api`, `static`, `login`, `logout`, `auth`. An instance whose slug is not valid or reserved is left out, with a log line; so is every instance of a slug that more than one has (two folders that differ in letter case, or one named like the main instance's slug), so that adding an instance never moves a slug to another device.
- **Routes.**

| Path | |
|---|---|
| `GET /` | the instance selector (`templates/selector.html`, 12.3); with exactly one instance a 302 to its `/<slug>/farm`, unless `?list` |
| `/static/...` | the gateway's own static files (the selector's and its pages') |
| `GET /api/instances` | `[{"slug": "main", "name": "", "main": true, "state": "idle|starting|running|stopping|offline", "label": "", "next_timer": iso or null, "enabled": bool or null}]`, the main instance first (12.3). `name` is `MAA_WEBUI_NAME` (empty for a main instance without one); `label` is the run's label while it is not idle, else empty; `enabled` is the timer switch (12.4), `true` for an instance that does not report it, `null` when offline |
| `POST /api/instances/enabled` | `{"slug", "enabled": bool}`: that instance's timer switch (12.4), answered with `{"slug", "enabled"}`. Exactly these fields (400 with the field otherwise), 404 (`"field": "slug"`) for a slug not in the list, 502 when that instance is offline, does not answer within 3 s or refuses (its error is quoted) |
| other `/api/...` | 404: an instance's API is under its slug |
| `GET /<slug>`, `/<slug>/` | 302 to `/<slug>/farm`, the query kept |
| `/<slug>/<rest>` | passed to that instance as `/<rest>`, any method: its pages, `/static`, all of `/api` |

  A GET or HEAD with the slug in other letter case is redirected (302) to the lower-case one; other methods find nothing. An unknown slug: 404, a small page with a link back to `/`, or for `/api` and `/<slug>/api/...` the usual JSON error. Errors are JSON in the format of section 8.
- **Paths.** Before anything is checked or routed, the path is normalised: empty, `.` and `..` segments are resolved (also percent-encoded ones, `%2e%2e`), `..` never above `/`. A path with an encoded slash (`%2f`), an encoded or plain backslash, or a control character is refused with 400. The guards, the login place and the routing see only the normalised path, and an instance gets exactly that path, percent-encoded again: no dot segment or encoded slash reaches another instance or another route than the one checked.
- **Passing on.** One shared `httpx` client; request and response bodies are streamed. To the instance go the browser's method, path, query, body and headers, minus the hop-by-hop ones (`Connection` and every header it names, `Keep-Alive`, `TE`, `Trailer`, `Transfer-Encoding`, `Upgrade`, `Proxy-*`) and minus `Origin`, `Cookie`, `Expect`, `Forwarded` and `X-Forwarded-*`; then `Host` is the value the instance's guard accepts (as for its state, 12.3) and `X-Forwarded-Prefix` is `/<slug>`. Back come the instance's status and headers unchanged (ETag and 304, cache headers, the CSP and the other security headers), minus the hop-by-hop ones, `Set-Cookie`, `Date` and `Server`. Redirects are never followed: a `Location` on the instance's own address or a path from its root gets the prefix (`http://127.0.0.1:3002/farm` becomes `/second/farm`), any other is passed as it is. Request bodies: at most 2 MiB, as on the instances; a larger `Content-Length` gets 413 at once, without asking the instance, and a chunked body is counted as it passes and cut off with 413 past the limit.
- **Time.** Connecting: 5 s. The instance's answer (status and headers): 90 s (the connection test, its slowest, can take about a minute). A body then has no time limit and is passed on as it arrives, chunk by chunk: the event stream arrives line by line, without buffering or a read timeout. When the browser leaves, the connection to the instance is closed, which ends its stream there too. Idle connections to instances are kept 2 s, well under their own keep-alive.
- **An instance that does not answer** (nothing listens, no connection, no answer in time): for `/<slug>/api/...` a 502 in the usual error format (`instance second (/second) is not answering (ConnectError)`), for anything else a small page (502) naming the instance, with a link back to `/`. One that stops in the middle of an answer: a body of known length is left cut off, so the browser sees it incomplete; the event stream ends and the page reconnects.
- **Guards.** The browser's `Host` and `Origin` are the gateway's, so the gateway runs the checks of section 8 itself, on every request, before anything is passed on, with its own accepted hosts: `<MAA_WEBUI_GATEWAY_HOST>:<port>`, the loopback names with its port and `MAA_WEBUI_GATEWAY_ALLOWED_HOSTS` (421 otherwise, naming that setting). A present `Origin` must be `http://` or `https://` plus one of them (403); `Sec-Fetch-Site: cross-site` is refused (403) except a top-level GET navigation to `/`, `/<slug>`, `/<slug>/` or `/<slug>/farm`, `/niuza`, `/settings`; methods other than GET and HEAD need `X-MAA-WebUI: 1` (403) and `Content-Type: application/json` with a body (415). Every answer gets the security headers of section 8 when it lacks them; the gateway's own pages carry the page CSP. A request it passes on then meets the instance's guard as well, with the instance's own Host, no Origin, and the browser's `Sec-Fetch-*`, `X-MAA-WebUI` and `Content-Type`, so the method rules are checked twice. DNS rebinding: a host name not on the gateway's list gets 421 before anything reaches an instance, and instances on 127.0.0.1 cannot be reached from other machines at all. The header that sets an instance's prefix cannot come from a foreign page: a browser sends it cross-origin only after a CORS preflight, which the guards refuse.
- **One origin for all instances.** Behind the gateway every instance's pages share the gateway's origin, unlike on their own ports. So the page of one instance can call the API of every other and read the answers (the instances are the same code from one checkout, so they do nothing the selector's page could not); a script injected into one instance's page would reach all of them; browser storage is shared, hence a key per instance (11); cookies belong to the origin, not to a path, which is why the gateway passes none on and lets no instance set one; `'self'` in the CSP covers every instance; and a login protects the origin as a whole: rights per instance would be the gateway's job, by slug.
- **Login.** None yet. Every request passes `GatewayMiddleware` before any route (the selector, static files, the API and every proxied path alike; there is no way around it): normalisation, the guards, then `GatewayMiddleware.authorize(scope, headers)`. A login fills in that one method: it sees the normalised path and headers and returns a response to end the request there, or `None` to let it on.
- **Install.** `scripts/install-gateway.sh [--no-service]` (needs `.venv` from `scripts/install.sh`): creates `gateway.env` from the example when it is missing (mode 600; an existing one is never changed), renders `systemd/maa-webui-gateway.service.template` into the user's systemd directory, then `systemctl --user daemon-reload`, `enable` and `restart`. Safe to run again. `--no-service` stops after `gateway.env`. Removing it: `systemctl --user disable --now maa-webui-gateway.service`.
- **Moving an installation behind it** (the main instance on port A, extras on B to D, all bound to a LAN address L, the gateway to take A): give the main instance another free port in `local.env`, set `MAA_WEBUI_HOST=127.0.0.1` there and drop `L:…` from `MAA_WEBUI_ALLOWED_HOSTS` (also from an extra instance's own `local.env`, and its own `MAA_WEBUI_HOST` if it has one); restart the instances; `scripts/install-gateway.sh --no-service`, set `MAA_WEBUI_GATEWAY_HOST=L` and `MAA_WEBUI_GATEWAY_PORT=A` in `gateway.env`; `scripts/install-gateway.sh`. Old addresses such as `L:A/farm` then reach the gateway's page for an unknown instance.

### 12.6 The questions of the installation and the readiness check

`python -m maa_webui.setup ask|apply|check` (`maa_webui/setup.py`; finding and checking devices: `maa_webui/devices.py`), run by `scripts/install.sh` from the project with `.venv`.

- **Form.** Plain text prompts, every text in Chinese and English: numbered choices with the default in brackets, Enter takes it, a wrong answer asks again. EOF or Ctrl-C at any question ends `ask` with `已取消，什么也没有写入。` / `Cancelled; nothing was written.` (exit code 1) and nothing written; a container started for the check is stopped again. All questions come first, then a summary and one confirmation; `ask` writes only its answers, to a file in a temporary folder of `install.sh` (mode 600). `apply` writes them after step 5, `check` ends the installation after step 6.
- **Order.** (1) Language (中文 / English; default from `LC_ALL`, else `LANG`), also the page's `ui.lang`. One line then says that the device should already be set up, with Arknights installed and logged in. (2) One person or several; several: names one after another until an empty line, at least two, any printable text up to 40 characters, no two alike. The first is the main instance (`MAA_WEBUI_NAME`, `MAA_WEBUI_SLUG`), the others extra instances (12.1) through `scripts/add-instance.sh`; their folder and slug is the name in lower case with spaces as `-` when that is a valid slug, else asked, with what is left of the name or `user<N>` as the suggestion (never a reserved or taken one). Ports: main 3001, extras from 3002, the gateway 3000, each the next one that is free and not taken. (3) For each person, the device: a Docker container (`docker ps -a` and `docker inspect`: image name with `redroid`, or port 5555/tcp published; running or stopped; the adb address from the port mapping, asked when none is published), then whether the web UI starts it before a run and stops it after (`container.start` and `container.stop`, 9.2); Waydroid (`waydroid status`: the `IP address` line plus `:5555`; one person only); an emulator or phone over adb (`adb devices`, or an address typed in); or set later on the page (the default address stays, one line points to `docs/DEVICES*.md`). A device given to one person is not offered to the next. No docker, no permission for it, its daemon not running, no such container, no Waydroid, no adb: one line saying which, then the menu again. (4) The check of 12.6 below. (5) The game version (`client_type`), default the client found on the device, else Official. (6) Who may open the page: this computer only, or the home network too: its address is taken from `ip -o -4 addr show scope global` (private IPv4 addresses on interfaces that are not containers, VMs or tunnels; chosen when there are several, typed when there is none), with a warning that there is no login. (7) Without `--no-service`: start also when nobody is logged in (`loginctl enable-linger`), default yes, not asked when it is on already. (8) With a graphical session (`DISPLAY` or `WAYLAND_DISPLAY`) and `xdg-open`: open the page at the end, default yes.
- **The device check** (during the questions; read-only, never fatal, never changes a device setting or starts the game): `adb connect` for a network address, `get-state`, `sys.boot_completed`, `wm size` (the override size when there is one; 16:9 either way round and at least 1280x720), `ro.product.cpu.abilist` (contains `arm64-v8a`: ARM64 apps run, natively or translated), `pm list packages` (the packages of the six client types, as MaaCore's `resource/config.json` names them). One `✓` or `!` line each. A stopped container is started for it only after a yes (and waited for, at most 180 s) and stopped again afterwards. When the connection itself is the problem (not reached, `unauthorized`, offline, not booted, the resolution), `再检查一次 / 仍然继续`, as often as wanted; Waydroid with a wrong resolution also gets the two `waydroid prop set persist.waydroid.width/height` commands. No ARM64 or no client found is one `!` line.
- **Writing** (`apply`). Only lines that change: `local.env` (a new one is copied from the example with mode 600), `instances/<folder>/local.env` (created by `add-instance.sh … --no-service`, then the display name), `gateway.env` (created by `install-gateway.sh --no-service`, then host, port and allowed hosts). A key's last active line is replaced; else the line goes right after its commented example; else to the end. Comments stay; values are quoted so that sourcing the file runs nothing (`shlex.quote`); a value with a line break is refused. Several people: the instances on `127.0.0.1` (an extra instance's own `MAA_WEBUI_HOST` too), the gateway on the home address and port with `<address>:<port>` in its allowed hosts; one person: the instance itself. Each instance's `config.json` only through the app's `Store` (validation as for the API): connection preset (`Waydroid` for Waydroid, else `ADB`) and address, `client_type`, `container.start` / `stop`, `ui.lang`; a missing one is created with the defaults and the default task list, as the app's first start does. Then, with services: each new or changed extra instance through `add-instance.sh NAME PORT` (and `systemctl --user restart` for a changed one), the gateway through `install-gateway.sh` when it is new, changed or not running, and `loginctl enable-linger` (a failure is a hint with the command to run). The main instance's service is step 6. Every value of the answers file is checked again before it reaches a file or a command.
- **`--setup`** on an existing installation: the current values are the defaults (language, the main instance and the extra ones by port as the people, each device as `保持现在的设置` / `Keep the current one`, client type, access), the summary lists only what changes as `old → new`; instances not among the answers are left as they are, and nothing is deleted. An instance that would be restarted while it runs a task is named, with `再检查一次 / 取消`.
- **Readiness check** (`check`; with `--plan` the people of the answers, else every instance; asks nothing, changes nothing). Per instance: it answers on its address (`GET /api/state`, waiting up to `--wait` seconds for services just started; `install.sh` waits 30, `MAA_WEBUI_SETUP_WAIT` for the tests); maa-cli, MaaCore and the resource (`GET /api/versions`); the device through the app's own connection test (`POST /api/connection/test`: same adb and address as a run); resolution, ARM64 and the game of the chosen client type as above. An instance that does not answer is checked in-process with the same code. A container that is off and started by a run counts as ready when its device was checked before (during the setup, or it has answered this instance: its first-visit hint is gone); otherwise its device is not checked and that is the missing step. One verdict per person: `✓ 就绪：打开 <address> ，点击 Link Start!` / `✓ ready: open <address> and press Link Start!`, or `! 尚未就绪：` / `! not ready yet:` with each missing thing and its one next step, then how to check again (`scripts/install.sh --check`). With a gateway its own line. Exit code 0 when every person is ready. Afterwards, with the browser answer, `xdg-open` on the address (the gateway's with several people).

## 13. Out of scope

GUI-side logic on top of MaaCore (stage fallback by open day, infrast plan rotation by time, account switching), the 自动战斗 page, result viewers for depot / operator recognition (of a depot scan only the stock numbers of 6.4 are shown), remote control, external notifications, 像素画, login (the gateway leaves one place for it, 12.5), and any coordination with other programs driving the same device.

[简体中文](README.md) | English

# maa-webui

A web UI laid out like the [MAA](https://github.com/MaaAssistantArknights/MaaAssistantArknights) desktop GUI, driving [maa-cli](https://github.com/MaaAssistantArknights/maa-cli). It is meant for Linux hosts, where there is no official graphical interface: edit tasks, start the daily routine, run the mini-game and shop helpers, and set timers from a browser.

One instance manages one device.

![Farming view](docs/images/farm.png)

![Mini-games view](docs/images/niuza.png)

## Features

- **Farming (一键长草):** the task list (enable, drag to reorder, add, rename, duplicate, delete, import a maa-cli task file), a settings form for every task type that mirrors the GUI (General / Advanced), a weekly schedule on Combat, Base, Depot and Operator tasks (Link Start! and timers run them only on the ticked days, in game time with the day changing at 4:00), a live log and a device screenshot.
- **Stock crafting (库存合成):** a task of the farming list that scans the depot, then crafts in the workshop every item of the ticked groups (all gold, all purple, 技巧概要·卷3, 卷2) up to the group's target, skipping items at or above it and crafting short ingredients on the way, and makes dual chips in a factory when that box is ticked (see below).
- **Stage drops and stock:** like the GUI, the Combat stage field shows what a stage drops and how many are in the depot, from this instance's last Depot scan plus the drops of every battle since. For stages whose drop MAA's data does not name as an item (an event stage with only `每理智0.7玉`), the Official and Bilibili clients also look at the game's stage table and show its normal drops: `UR-5: Orirock Cube (Inv: 540, 每理智0.7玉) / Sugar (Inv: 2885)` (a note about 玉 goes with 固源岩 or 装置, which 玉 is made from).
- **Mini-games (牛杂):** event shop, green and yellow certificate shops, Reclamation Algorithm shop, auto raise potential, missing material synthesis, Phantom crown reroll, Hidden Front, Reclamation Algorithm, Stronghold Protocol, plus the current event's mini-games fetched from the MAA API.
- **Settings:** connection, game (client type), timers (8 slots), performance, updates (maa-cli, MaaCore, resources; optionally automatic at a set interval, off by default), UI language (中文 / English).

Labels and task parameters follow the GUI, but each form maps directly onto MaaCore's task parameters. The GUI's own logic on top of that is not reproduced: stage fallback by open day, infrastructure plan rotation by time, account switching, the Copilot page, depot and operator recognition result pages, remote control, external notifications, pixel paint.

## Install

Before you install: the Android device should be set up, with Arknights installed and logged in. How to connect Redroid, Waydroid, an emulator or a phone: [docs/DEVICES.en.md](docs/DEVICES.en.md).

Needs Linux (or macOS), Python 3.11 or newer, `adb`, `curl` and `tar`. The number to craft of missing material synthesis and stock crafting also need a C compiler on Linux (for example `gcc`); see below.

```bash
git clone https://github.com/gypsyzz/maa-webui.git
cd maa-webui
scripts/install.sh
```

On a terminal, a new installation first asks a few questions, in Chinese or English, each with a default (Enter takes it):

- the language (also the page's);
- one person or several: several get one instance each and the gateway (below), one address for all; names may be any text;
- each person's device: a Docker container (Redroid; the ones found are listed, and whether the web UI should start it before a run and stop it after), Waydroid, an emulator or phone over adb (the devices adb knows, or an address), or set it later on the page. The device is then checked, read-only: connection, Android booted, resolution (16:9, at least 1280x720), ARM64 apps, which Arknights client is installed; a stopped container is started for that only after a yes, and stopped again;
- the game version (client), by default the one found on the device;
- who may open the page: this computer only, or the home network too (there is no login: never forward the port to the internet);
- whether it starts also when nobody is logged in (`loginctl enable-linger`), and whether to open the page at the end.

Then a summary and one confirmation; nothing is written before it, and Ctrl-C ends it with nothing written. After the steps below, a readiness check ends the installation, one verdict per person: `✓ ready: open <address> and press Link Start!`, or what is missing with the next step for each. `scripts/install.sh --check` runs that check again, asks nothing and changes nothing.

An existing installation is never asked and never changed. `scripts/install.sh --setup` asks the questions on it too, its current settings as the defaults; the summary shows what changes (old → new), instances not mentioned are left alone, and nothing is deleted. Without a terminal, or with `--yes`, the script asks nothing and installs one instance for a device at `127.0.0.1:5555`.

The script can be run again; every step checks what is already there:

1. Create `.venv` and install `requirements.txt`.
2. Find maa-cli: `MAA_WEBUI_MAA_BIN` in `local.env`, `data/bin/maa`, or `maa` on `PATH`. If none exists, download the latest release from GitHub, verify it against the SHA-256 the release API reports, and unpack it to `data/bin/maa`.
3. Run `maa install` when MaaCore is not installed.
4. Copy `local.env.example` to `local.env` when it is missing.
5. Build the small library behind the number to craft into `data/lib/` with `CC` (or `cc`). No compiler is not an install error: only that option is unavailable, everything else works.
6. Install and start the user systemd service `maa-webui.service`. `--no-service` skips this; start the app in the foreground with `scripts/run.sh` instead.

Then open <http://127.0.0.1:3001/> (or the address the check names). To keep the service running while you are logged out without the questions, run `loginctl enable-linger "$USER"` once. Until a device has answered, the Farming view shows a hint that leads to Settings → Connection.

## Configuration

Machine-specific settings go into `local.env` (not committed). Restart the service after changing it.

| Variable | Default | Meaning |
|---|---|---|
| `MAA_WEBUI_HOST` | `127.0.0.1` | bind address |
| `MAA_WEBUI_PORT` | `3001` | bind port |
| `MAA_WEBUI_ALLOWED_HOSTS` | empty | extra accepted `Host` values, comma-separated, e.g. `192.0.2.10:3001` |
| `MAA_WEBUI_DATA` | `data` | data directory |
| `MAA_WEBUI_MAA_BIN` | `data/bin/maa`, else `maa` on `PATH` | maa-cli binary |
| `MAA_WEBUI_ADB_BIN` | `adb` | adb used for screenshots and the connection test |
| `MAA_WEBUI_RESOURCE_DIR` | `resource` in maa-cli's data directory | installed MAA resource, read-only |
| `MAA_WEBUI_ACTIVITY_URL` | `StageActivityV2.json` on the MAA API | current-event list |
| `MAA_WEBUI_STAGE_TABLE_URLS` | `stage_table.json` of two game data repositories on GitHub | the game's stage table (for stage drops), comma-separated, tried in order; empty: not used |
| `MAA_WEBUI_SHARED_CACHE` | `~/.cache/maa-webui` (or `$XDG_CACHE_HOME/maa-webui`) | cache folder shared by all instances of the user |
| `MAA_WEBUI_NAME` | empty | instance name shown in the tab title and the top bar |
| `MAA_WEBUI_SLUG` | `main` | the main instance's path behind the gateway, `/main/` (see below) |
| `MAA_WEBUI_CONTAINER` | empty | the device's Docker container (see "Device in a Docker container" below) |
| `MAA_WEBUI_DOCKER_BIN` | `docker` | docker used to start and stop it |
| `MAA_WEBUI_TOUCH` | empty | `1`: the screenshot can be used to tap the device (see below) |
| `CC` | `cc` | C compiler for the number-to-craft library |

Device address, touch mode, client type, timers and the rest are edited on the Settings view and stored in `data/config.json`.

### Access from other devices

Set `MAA_WEBUI_HOST` to the machine's LAN address (or `0.0.0.0`) and list the `host:port` you type into the browser in `MAA_WEBUI_ALLOWED_HOSTS`. With several instances, the gateway (below) puts them all on one address and port instead.

**There is no login.** Anyone who can reach the port can start tasks, including shop exchanges that spend in-game resources. Use it on a trusted LAN only and never expose it to the internet. To keep other websites from driving it, the server checks `Host` and `Origin`, refuses cross-site requests, and requires a custom header on every write.

## Good to know

- **Other controllers are not checked.** If another MAA (the GUI, maa-cli, a script) drives the same device at the same time, the two will interfere. When to run is your call, and that includes the timers.
- **Shop entries spend in-game resources** (event tokens, certificates, tokens, LMD). They ask for confirmation first.
- **Using the device from the screenshot**: with `MAA_WEBUI_TOUCH=1` in `local.env`, untick View only in the screenshot panel to tap, swipe, long-press or press Back. The page has no login: once this is on, anyone who can open the page can control the device, so switch it on only in a network you trust. Clicks do nothing while a task runs.
- A run is a child process of the web service. Restarting the service ends a running task, like closing the GUI.
- One instance is one device. For more devices, add instances from the same checkout (next section).

### More devices: extra instances

The installation's questions set up several people at once (one instance each, and the gateway). By hand:

```sh
scripts/add-instance.sh second 3002
```

This creates `instances/second/` (git-ignored) with its own `local.env` (port 3002, the name `second` shown on the page) and data folder, and installs, enables and starts the user service `maa-webui@second.service`. Every other setting comes from the project's `local.env` (except port, allowed hosts, data folder and name). Then open `http://127.0.0.1:3002/` and set this device under Settings → Connection. Add `--no-service` to skip the service and start it with `scripts/run.sh second`. Running it again is safe: an existing `local.env` is not changed.

To remove one: `systemctl --user disable --now maa-webui@second.service`, then delete `instances/second`.

Each instance's top bar (and each box on the gateway's selector, below) has a Timers on / Timers off switch, one click, like closing MAA on Windows: while off, a timer that comes due does nothing (it stops no run and starts no container), while starting by hand (Link Start!, single tasks, mini-games) and updates work as before, and a run that is active is not stopped. The timer settings are kept; switch it on again to resume.

All instances share one maa-cli, MaaCore and resource, so a lock keeps them apart: while one instance updates, Link Start!, single tasks and mini-games in the others are refused (409) and their timers wait for the update (at most 30 minutes); while any instance runs maa, an update is refused and an automatic update waits. Automatic updates in one instance are enough.

### One address for all instances: the gateway

```sh
scripts/install-gateway.sh
```

The gateway is a small process of its own (`maa-webui-gateway.service`) on one port, 3000 by default. `/` lists every instance of the checkout, the main one included (with only one instance, `/` opens it directly; `/?list` shows the list anyway): one large box per instance, two per row, with its name, whether it is running (and what), its next scheduled start and its timer switch. A click opens the instance under its own path: `/main/` for the main instance (`MAA_WEBUI_SLUG` in `local.env` changes that), `/second/` for `instances/second`. The name in an instance's top bar links back to `/`. Instances added or removed show up without a restart; one instance being down affects neither the others nor the list. Every instance keeps working on its own port as well.

Its settings are in `gateway.env` (created from `gateway.env.example`): `MAA_WEBUI_GATEWAY_HOST`, `MAA_WEBUI_GATEWAY_PORT` and `MAA_WEBUI_GATEWAY_ALLOWED_HOSTS`, as for an instance. With the gateway, let the instances listen on `127.0.0.1` only (`MAA_WEBUI_HOST=127.0.0.1` in `local.env`) and open just the gateway to the LAN. `--no-service` only creates `gateway.env`; then start it with `scripts/run-gateway.sh`.

**There is no login yet.** Whoever reaches the gateway's port controls every instance and its device. Do not open or forward this port to the internet as it is.

Moving an existing setup behind the gateway, keeping the main instance's port (say 3001) as the one address:

1. In `local.env`, give the main instance another free port (`MAA_WEBUI_PORT=3005`), set `MAA_WEBUI_HOST=127.0.0.1` and drop the LAN entries from `MAA_WEBUI_ALLOWED_HOSTS`. Extra instances take the host from there; remove a `MAA_WEBUI_HOST` or LAN `MAA_WEBUI_ALLOWED_HOSTS` from their own `local.env`.
2. Restart them: `systemctl --user restart maa-webui.service maa-webui@second.service …`.
3. `scripts/install-gateway.sh --no-service`, then in `gateway.env` set `MAA_WEBUI_GATEWAY_HOST` to the LAN address and `MAA_WEBUI_GATEWAY_PORT=3001`.
4. `scripts/install-gateway.sh`, and open `http://<LAN address>:3001/`. Old bookmarks such as `/farm` now land on the gateway's "no such instance" page, with a link to the list.

### Device in a Docker container

If the device is a Docker container (Redroid, for example; see [docs/DEVICES.en.md](docs/DEVICES.en.md)), an instance can treat it as MAA on Windows treats the emulator (the installation's questions set this up): put `MAA_WEBUI_CONTAINER=<container>` in `local.env` (for an extra instance in `instances/<name>/local.env`, or pass `--container <container>` to `add-instance.sh`) and restart the service. Settings then has a Container section:

- **Start the container before a run**: before Link Start!, a single task or a mini-game, `docker start` it if it is not running and wait until Android has booted (at most 3 minutes) before maa starts. The wait can be stopped.
- **Stop the container after a run**: when the run has ended, wait the set minutes (6 by default); if no run has started by then, `adb disconnect` and `docker stop`. It stays on when a timer is due soon.

The container name is set in `local.env` only; neither the page nor the API shows it. Updates never start or stop the container.

### Opening the device in scrcpy

```sh
scripts/scrcpy.sh            # main instance
scripts/scrcpy.sh second     # extra instance second
scripts/scrcpy.sh second --install-launcher   # add a launcher to the applications menu
```

It reads the address and adb from the instance's settings, starts the container if it is off and waits until Android has booted (whatever the page's container options say), then opens `scrcpy` with the instance name as window title. It needs `scrcpy` and a desktop session. Arguments after `--` go to scrcpy unchanged. It never stops the container, and an open window does not hold off a stop the page has planned, as on Windows.
- Network: apart from maa-cli's own updates, the web service requests only the URLs in the table above: the current-event list and, for the Official and Bilibili clients when the open event has stages whose drop MAA's data does not name, the game's stage table. That file (about 20 MB, 0.8 MB compressed) is downloaded by a short-lived child process that keeps only a summary of the drops, shared by all instances; after a download that failed or did not find the stages, the next attempt waits 6 hours. With automatic updates switched on, maa-cli contacts its update servers (maa-cli, MaaCore and the resource) on that schedule by itself; the option is off by default.

### Number to craft (合成数量) of missing material synthesis

The default, 0, is MAA's behaviour: craft only what the game says is missing. A number from 1 to 999 crafts that many of the opened material, whatever the game says is missing, and crafts short ingredients on the way. Before each press of 加工 it presses + as far as the operator's morale and the units still wanted allow, reads the number back from the page (checked against the morale or 龙门币 cost) and crafts that batch; when the page cannot be read, it goes back to one unit and crafts one at a time. It stops when an ingredient is short and the game does not offer to craft it (its label says 去查看 / View, not 可加工 / Craftable), or when no workshop operator with full morale is left. It never crafts with the workshop's operator slot empty or with 超负荷加工 (overload) showing, and that cannot be switched off. The log follows each batch (`crafted 3 [30165] (6/7)`, `crafted 2 [31094] of the top ingredient (depth 1)`; the item id in brackets, which the depot stock follows) and says why the run ended.

MaaCore has no such option, so this is done by a small library preloaded into that one maa-cli process (`native/synthesis_count.c`), which replaces a few internal functions of MaaCore's material synthesis plugin. Therefore:

- it needs Linux and a C compiler (the install script builds it, or the app does on first use);
- it depends on MaaCore internals (written against v6.23.4). Before every run the app checks that the installed MaaCore still has those functions; when an update changes them, the option is refused with the reason, never quietly run as "only what is missing";
- reading the page needs a maa-cli that loads a user resource (the profile key `resource.user_resource`); such a run writes a few reading regions into `data/maa/resource/`. Without it, it crafts one unit at a time;
- 0 loads nothing and leaves MaaCore's behaviour untouched.

### Stock crafting (库存合成)

The task 库存合成 / Stock Crafting scans the depot first, then goes to the workshop and crafts every item of each ticked group (all gold, all purple, 技巧概要·卷3, 技巧概要·卷2) up to that group's target, skipping items at or above it. The order is fixed: gold first (it uses up purple), then purple, 卷3, 卷2, each group in the order of the game's list; short ingredients are crafted on the way, as with the number to craft (never with the slot empty or overloaded). It stops when no workshop operator with full morale is left. The stock comes from this run's depot scan only; without a completed scan nothing is crafted.

With 双芯片 (dual chips) ticked it then goes to a factory (also after the workshop stopped for lack of operators) and makes dual chips from 2 chip packs and 1 chip catalyst you own, class by class from Vanguard to Specialist, each up to the target, at most 10 per class and run (the factory's storage). The catalyst goes to the earlier classes first. Nothing is bought or converted; a class that cannot be made says why and is skipped, and when nothing can be made the base is not entered. It works like MAA's operator progression: it records what the production line makes, switches it to the dual chip for a moment, confirms only when the number read back is right, waits, collects, and sets the line back to its product (with the number at the most). When the line cannot be set back the log says so with an ERROR naming the product, which then has to be set back by hand; a stop while the line is switched is reported the same way. A line that was making chips is left on dual chips, as MAA does.

It uses the same preloaded library, so it has the same requirements (Linux, a C compiler, a maa-cli that loads a user resource); when MaaCore no longer matches or something is missing, a queue run leaves it out with the reason and a single run is refused. Navigation goes by templates and item names (OCR of the names in the list), no other Chinese UI text. Operator progression (干员培养) and your own missing material synthesis tasks still run as in MAA.

## Data directory

```text
data/
  config.json          settings
  queue.json           task list
  maa/                 config directory handed to maa-cli (generated before every run)
  state/               maa-cli's state directory (MaaCore debug logs)
  cache/activity.json  cached current-event list
  logs/                run output, one file per day
  bin/maa              maa-cli, only when the install script downloaded it
  lib/                 the library of the number to craft and stock crafting (built)
```

All instances of the user also share `~/.cache/maa-webui/` (`MAA_WEBUI_SHARED_CACHE`): `stage_drops.json`, the stage drops taken from the game's stage table, `stage_drops_attempt.json`, when it was last fetched and how that went, and `stage_drops.lock`, so that one instance downloads at a time.

MaaCore and the resources live in maa-cli's default data directory and are shared with anything else on the machine that uses maa-cli.

## Development

```bash
.venv/bin/python -m unittest discover -s tests   # backend and catalog, with a fake maa and a fake adb
node --test tests/js/                            # front-end logic
.venv/bin/ruff check .
```

The contract between backend, catalog and front end is in [docs/DESIGN.md](docs/DESIGN.md). Adding or changing a task form only means editing the JSON under `maa_webui/catalog/tasks/`.

## Licence and credits

Released under [AGPL-3.0](LICENSE). Labels, task parameter lists and mini-game entries are adapted from [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights) (AGPL-3.0); it runs on [maa-cli](https://github.com/MaaAssistantArknights/maa-cli). This project is not affiliated with the MAA team.

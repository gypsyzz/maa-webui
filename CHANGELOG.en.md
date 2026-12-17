[简体中文](CHANGELOG.md) | English

# Differences from MAA

Only what MAA's desktop program (GUI) and maa-cli do not have, or do differently. For what works as in the GUI, see the [README](README.en.md).

There are three ways these are done. None of them changes the installed MAA files:

- **Web**: done by the web service itself;
- **Task file**: maa-cli loads one more task configuration for the run, which overrides single steps of MAA;
- **Preloaded library**: a small library (`native/`) is loaded together with MAA for the run and replaces single functions. Only used for Stock Crafting and the number to craft; needs a C compiler.

Technical details are in [docs/DESIGN.md](docs/DESIGN.md).

## 2026-12-17

### Added

- **Exit Container** (Web): one more choice under "After tasks complete": stops the Docker container or Waydroid the device runs in. "Exit Arknights" closes only the game.
- **Waydroid** (Web): the web service starts and stops Waydroid itself. maa-cli's own preset shuts down all of Waydroid when the game is closed, and waits forever without the `auto_adb` setting.
- **Interactive installation** (Web): asks how many people use it and for each person's device, and checks at the end whether everyone is ready.

### Changed

- **Longer wait after crafting** (Task file): after "start processing", MAA gave up when it did not see the "items obtained" screen within about 7 seconds. When the screen came later, it stayed open and every following task failed. It now waits up to about 30 seconds and goes on as soon as the screen shows. Applies to Operator Progression, Missing Material Synthesis, Stock Crafting and custom crafting tasks.
- **Rested operators are no longer passed over** (Preloaded library): MAA reads the room number above each operator to skip those already stationed. Operators without a room have only artwork there, which was often read as a number, so they were skipped. Now only room numbers that exist in the base count. Applies to Stock Crafting and the number to craft.
- **The workshop is emptied** (Preloaded library): Stock Crafting takes the operator out of the workshop when it is done. The game's one-click rest only moves operators who are not in a work facility, so the last one would otherwise stay there.

## 2026-12-16

### Added

- **Stock Crafting** (Web, preloaded library): a new task type. Scans the depot, then crafts all ticked gold and purple materials and Skill Summary 3 and 2 up to their target numbers; skips what is already there and crafts missing ingredients on the way. Dual chips are made in a factory from chip packs and catalysts, never bought or converted.
- **Number to craft** (Web, preloaded library): Missing Material Synthesis takes a number; `0` is MAA's own behaviour (what the game says is missing). Crafts several at once instead of one at a time.
- **No overload** (Preloaded library): Stock Crafting and the number to craft never craft without an operator or with an overloaded one. They stop when no workshop operator with full morale is left.
- **More complete stage drops** (Web): for event stages where MAA's data names no item, the drops come from the game's stage table (Official and Bilibili clients).
- **Several users** (Web): several instances from one checkout, one device each, behind one address. A lock between them keeps MAA from being updated while a task runs.
- **Timer switch** (Web): one click per instance turns all its timers off or on. The timers keep their settings, and starting by hand still works.
- **Container follows the tasks** (Web): starts the device's Docker container before a run and stops it some time after.
- **Using the device through the screenshot** (Web): tap, swipe and long-press in the browser; off by default.

### Changed

- **Only Login starts the game** (Web): without that task in the list, the game is never started automatically, not even by a forced timed start.
- **Operator Progression** (Web): offers only goals the operator can reach; a 3★ operator, for example, has no Elite 2 and no mastery.

## 2026-12-15

### Changed

- **Number of battles: `0` means no limit** (Web): Combat needs no separate tick box for it.

## Not merged

- Branch [`server-wait-injection`](https://github.com/gypsyzz/maa-webui/tree/server-wait-injection): every task of MAA waits while the game shows that it is waiting for its server (preloaded library).

[简体中文](FEATURES.md) | English

# Feature changes

## Farming

### Stock Crafting (new task)

- Scans the depot, then crafts in the workshop up to the target number; skips what is already there (web, preloaded library, 2026-12-16)
- All gold, All purple, Skill Summary 3 and 2 can be ticked, each with its own target
- Crafts missing ingredients on the way
- Makes dual chips in a factory; never buys or converts
- Never crafts without an operator or with an overloaded one; stops when no workshop operator with full morale is left
- No longer passes over rested operators because of a misread room number (preloaded library, 2026-12-17)
- Takes the operator out of the workshop at the end, so the next base shift can send them to rest (preloaded library, 2026-12-17)

### Operator Progression

- Offers only goals the operator can reach; a 3★ operator, for example, has no Elite 2 and no mastery (web, 2026-12-16)

### After tasks complete

- "Exit Container": the counterpart of "Exit Emulator" in the Windows version, for Docker containers and Waydroid (web, 2026-12-17)

## Useful Tasks

### Missing Material Synthesis

- New field "number to craft"; `0` is MAA's own behaviour (web, preloaded library, 2026-12-16)
- Crafts several at once instead of one at a time (preloaded library, 2026-12-16)
- The same rules for operators as Stock Crafting: no overload, no rested operator passed over (preloaded library)

## Screenshot

- Tap, swipe and long-press the device in the screenshot; off by default (web, 2026-12-16)

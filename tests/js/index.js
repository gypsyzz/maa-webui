// Entry point so that `node --test tests/js/` works: Node 22 runs a directory argument as a module (this file),
// which loads every *.test.mjs next to it. `node --test tests/js/*.test.mjs` runs the same tests directly.
import {readdirSync} from "node:fs";

const here = new URL(".", import.meta.url);
for (const name of readdirSync(here).filter((file) => file.endsWith(".test.mjs")).sort()) {
  await import(new URL(name, here));
}

// Reordering helpers (static/js/drag.js): how a drag ends, and moving an entry inside an array. The pointer handling
// itself needs a browser and is not tested here.

import assert from "node:assert/strict";
import test from "node:test";

import {dragOutcome, moveItem} from "../../maa_webui/static/js/drag.js";

test("releasing the pointer commits the new position and swallows the click that follows", () => {
  assert.deepEqual(dragOutcome("drop", 7, 0), {move: true, restore: false, swallowClick: true});
  assert.deepEqual(dragOutcome("drop", 0, 3), {move: true, restore: false, swallowClick: true});
  // Dropped where it started: nothing to save, but it was still a drag, not a click on the handle.
  assert.deepEqual(dragOutcome("drop", 2, 2), {move: false, restore: false, swallowClick: true});
});

test("any other end puts the item back and commits nothing", () => {
  assert.deepEqual(dragOutcome("cancel", 7, 0), {move: false, restore: true, swallowClick: false});
  assert.deepEqual(dragOutcome("cancel", 2, 2), {move: false, restore: false, swallowClick: false});
});

test("an item that is no longer in the list (the list was rebuilt) is neither moved nor put back", () => {
  assert.deepEqual(dragOutcome("cancel", 4, -1), {move: false, restore: false, swallowClick: false});
  assert.deepEqual(dragOutcome("drop", 4, -1), {move: false, restore: false, swallowClick: true});
});

test("moveItem moves one entry in place, up or down", () => {
  const list = ["a", "b", "c", "d"];
  assert.equal(moveItem(list, 3, 0), list);
  assert.deepEqual(list, ["d", "a", "b", "c"]);
  assert.deepEqual(moveItem(list, 0, 2), ["a", "b", "d", "c"]);
  assert.deepEqual(moveItem(list, 1, 1), ["a", "b", "d", "c"]);
});

// The settings 自动战斗's game modes share with the task list (static/js/shared.js, DESIGN 7.4): the list's first task of
// the entry's type holds them while there is one, the entry's own options otherwise. The same cases as tests/test_battle.py.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {countOfType, entrySharing, goneTypes, newTaskParams, sharedEntries, sharedTask} from "../../maa_webui/static/js/shared.js";

const minigames = JSON.parse(readFileSync(new URL("../../maa_webui/catalog/minigames.json", import.meta.url), "utf8"));
const entries = minigames.entries;
const SAMI = {theme: "Sami", mode: 5};
const MIZUKI = {theme: "Mizuki", mode: 0};
const DEFAULTS = {theme: "Phantom", mode: 0};
const task = (id, type, params = {}, enabled = false) => ({id, type, name: "", enabled, weekdays: [1, 2, 3, 4, 5, 6, 7], params});

test("the catalog declares which entries share a list task, one per type", () => {
  assert.deepEqual([...sharedEntries(entries)].map(([type, entry]) => [type, entry.value]), [
    ["Roguelike", "Roguelike"],
    ["Reclamation", "Reclamation"],
    ["StrongholdProtocol", "StrongholdProtocol@Farm@Begin"],
  ]);
  assert.deepEqual([...sharedEntries([{value: "a", task_type: "X", shared_with_list: true}, {value: "b", task_type: "X", shared_with_list: true}, {value: "c", task_type: "Y", shared_with_list: "yes"}]).values()].map((entry) => entry.value), ["a"]);
});

test("the shared task: the first of its type, ticked or not; none, one or several", () => {
  const none = [task("a", "Fight")];
  const one = [task("a", "Fight"), task("b", "Roguelike", SAMI)];
  const several = [task("a", "Fight"), task("b", "Roguelike", SAMI), task("c", "Roguelike", MIZUKI, true)];
  assert.equal(sharedTask(none, "Roguelike"), null);
  assert.equal(sharedTask(one, "Roguelike").id, "b");
  assert.equal(sharedTask(several, "Roguelike").id, "b");
  assert.equal(countOfType(several, "Roguelike"), 2);
  // Reordered: the one moved up is shared now.
  assert.equal(sharedTask([several[0], several[2], several[1]], "Roguelike").id, "c");
  // The list's side: only the first one carries the line.
  assert.equal(entrySharing(several[1], several, entries).value, "Roguelike");
  assert.equal(entrySharing(several[2], several, entries), null);
  assert.equal(entrySharing(several[0], several, entries), null);
  const reclamation = task("r", "Reclamation");
  assert.equal(entrySharing(reclamation, [reclamation], entries).value, "Reclamation");
});

test("an edit on either side is one value: the entry edits the task's own params object", () => {
  const tasks = [task("b", "Roguelike", {...SAMI})];
  const shown = sharedTask(tasks, "Roguelike").params; // what 自动战斗's form edits
  shown.starts_count = 4;
  assert.equal(tasks[0].params.starts_count, 4);
});

test("adding: the first task of a type starts with the entry's settings, later ones with the defaults", () => {
  const options = {Roguelike: {...MIZUKI}, "StrongholdProtocol@Farm@Begin": {mode: "score"}};
  const added = newTaskParams("Roguelike", [task("a", "Fight")], entries, options, DEFAULTS);
  assert.deepEqual(added, MIZUKI);
  assert.notEqual(added, options.Roguelike, "a copy");
  assert.deepEqual(newTaskParams("Roguelike", [task("b", "Roguelike", SAMI)], entries, options, DEFAULTS), DEFAULTS);
  assert.deepEqual(newTaskParams("Reclamation", [], entries, options, {theme: "Tales"}), {theme: "Tales"}, "nothing kept: the defaults");
  assert.deepEqual(newTaskParams("StrongholdProtocol", [], entries, options, {mode: "badge"}), {mode: "score"}, "found by the entry's value");
  assert.deepEqual(newTaskParams("Fight", [], entries, {Fight: {stage: "1-7"}}, {stage: ""}), {stage: ""}, "a type no entry shares");
  assert.deepEqual(newTaskParams("Roguelike", [], entries, null, DEFAULTS), DEFAULTS);
});

test("removing the last one: the page picks up the settings the server kept", () => {
  const before = [task("a", "Fight"), task("b", "Roguelike", SAMI), task("c", "Roguelike", MIZUKI)];
  assert.deepEqual(goneTypes(before, before.slice(0, 2), entries), [], "one is left");
  assert.deepEqual(goneTypes(before, before.slice(0, 1), entries), ["Roguelike"]);
  assert.deepEqual(goneTypes([], before, entries), [], "imported or added: nothing to pick up");
  assert.deepEqual(goneTypes([task("r", "Reclamation"), task("s", "StrongholdProtocol")], [], entries), ["Reclamation", "StrongholdProtocol"]);
});

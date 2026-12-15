// A task's weekday schedule (static/js/weekdays.js): all seven days by default, Monday first, sorted lists, and the
// 周计划 tab only for task types whose schema has `weekly_schedule`.

import assert from "node:assert/strict";
import test from "node:test";

import {WEEKDAYS, setWeekday, settingsTabs, taskWeekdays} from "../../maa_webui/static/js/weekdays.js";

test("the week starts on Monday (1) and ends on Sunday (7)", () => {
  assert.deepEqual(WEEKDAYS, [1, 2, 3, 4, 5, 6, 7]);
});

test("a task without the key runs every day; a stored list is used as it is", () => {
  const every = taskWeekdays({type: "Fight"});
  assert.deepEqual(every, WEEKDAYS);
  every.pop();
  assert.deepEqual(WEEKDAYS, [1, 2, 3, 4, 5, 6, 7], "the default is a copy");
  assert.deepEqual(taskWeekdays({weekdays: [6, 7]}), [6, 7]);
  assert.deepEqual(taskWeekdays({weekdays: []}), []);
  assert.deepEqual(taskWeekdays({weekdays: "1-7"}), WEEKDAYS);
});

test("ticking and unticking keeps the list sorted, without duplicates", () => {
  assert.deepEqual(setWeekday(WEEKDAYS, 3, false), [1, 2, 4, 5, 6, 7]);
  assert.deepEqual(setWeekday([6], 1, true), [1, 6]);
  assert.deepEqual(setWeekday([1, 6], 6, true), [1, 6]);
  assert.deepEqual(setWeekday([2], 2, false), []);
  const days = [5];
  setWeekday(days, 1, true);
  assert.deepEqual(days, [5], "the input is not changed");
});

test("the weekly tab is there only for task types with a weekly schedule", () => {
  assert.deepEqual(settingsTabs({type: "Fight", weekly_schedule: true}), ["general", "advanced", "weekdays"]);
  assert.deepEqual(settingsTabs({type: "StartUp", weekly_schedule: false}), ["general", "advanced"]);
  assert.deepEqual(settingsTabs({type: "Custom"}), ["general", "advanced"]);
  assert.deepEqual(settingsTabs({type: "Odd", weekly_schedule: "yes"}), ["general", "advanced"]);
  assert.deepEqual(settingsTabs(null), ["general", "advanced"], "no schema, or no task selected");
});

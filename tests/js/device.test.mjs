// The device rules of the page (static/js/device.js): the address's placeholder and the help line with the preset Waydroid, when
// 任务完成后 offers 退出容器, and the choices of 设置 → 容器.

import assert from "node:assert/strict";
import test from "node:test";

import {CONTAINER_PROBLEMS, addressPlaceholderKey, containerChoices, postActions, presetHelpKey} from "../../maa_webui/static/js/device.js";

test("with the preset Waydroid the page says that the address may stay empty", () => {
  assert.equal(addressPlaceholderKey("ADB"), "settings.connection.address_placeholder");
  assert.equal(addressPlaceholderKey("Waydroid"), "settings.connection.address_placeholder_waydroid");
  assert.equal(addressPlaceholderKey(undefined), "settings.connection.address_placeholder", "no config yet");
  assert.equal(presetHelpKey("ADB"), "settings.connection.preset_help");
  assert.equal(presetHelpKey("Waydroid"), "settings.connection.preset_help_waydroid");
});

test("退出容器 is offered when there is something to stop, in the order of the GUI", () => {
  assert.deepEqual(postActions("none", "ADB", null), ["none", "exit_game"]);
  assert.deepEqual(postActions("none", "ADB", {configured: true, stop_at: null}), ["none", "exit_game", "exit_container"]);
  assert.deepEqual(postActions("exit_game", "Waydroid", null), ["none", "exit_game", "exit_container"]);
});

test("a stored 退出容器 stays visible when there is nothing to stop", () => {
  assert.deepEqual(postActions("exit_container", "ADB", null), ["none", "exit_game", "exit_container"]);
  assert.deepEqual(postActions("exit_game", "ADB", null), ["none", "exit_game"]);
});

const T = {"settings.container.none": "None", "settings.container.not_found": " (not found)"};
const tr = (key) => T[key] || key;
const ANSWER = {current: "redroid-a", containers: [{name: "phone-b", running: false, address: "127.0.0.1:5556"}, {name: "redroid-a", running: true, address: ""}], problem: null};

test("the container select: none, the containers found with their address, the one in effect selected", () => {
  assert.deepEqual(containerChoices(ANSWER, null, tr), {
    options: [
      {value: "", label: "None"},
      {value: "phone-b", label: "phone-b · 127.0.0.1:5556"},
      {value: "redroid-a", label: "redroid-a"},
    ],
    selected: "redroid-a",
    known: true,
    problem: null,
  });
  assert.equal(containerChoices(ANSWER, "phone-b", tr).selected, "phone-b", "the stored choice, also before the server's answer follows it");
  assert.equal(containerChoices(ANSWER, "", tr).selected, "", "none, whatever the default is");
  assert.equal(containerChoices({...ANSWER, current: ""}, null, tr).selected, "");
});

test("a container in effect that docker did not find stays, marked and selected", () => {
  const choices = containerChoices({...ANSWER, current: "gone-one"}, null, tr);
  assert.deepEqual(choices.options.at(-1), {value: "gone-one", label: "gone-one (not found)"});
  assert.equal(choices.selected, "gone-one");
  assert.equal(containerChoices(ANSWER, "gone-two", tr).options.at(-1).label, "gone-two (not found)");
  assert.equal(containerChoices(ANSWER, "phone-b", tr).options.length, 3, "a listed one is not added twice");
});

test("before the list has arrived, and when docker could not be asked", () => {
  assert.deepEqual(containerChoices(null, null, tr), {options: [{value: "", label: "None"}], selected: "", known: false, problem: null}, "the default is not known yet");
  assert.deepEqual(containerChoices(null, "phone-b", tr).options, [{value: "", label: "None"}, {value: "phone-b", label: "phone-b"}], "not marked as not found before docker was asked");
  assert.ok(containerChoices(null, "phone-b", tr).known);
  for (const problem of CONTAINER_PROBLEMS) {
    const choices = containerChoices({current: "redroid-a", containers: [], problem}, null, tr);
    assert.equal(choices.problem, `settings.container.problem.${problem}`);
    assert.deepEqual(choices.options.at(-1), {value: "redroid-a", label: "redroid-a"}, "docker was not asked: not marked as not found");
  }
  assert.equal(containerChoices({...ANSWER, problem: "other"}, null, tr).problem, null);
  assert.equal(containerChoices({current: "", containers: [{name: ""}, null, {address: "x"}], problem: null}, null, tr).options.length, 1, "entries without a name are left out");
});

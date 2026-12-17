// The device rules of the page (static/js/device.js): the address's placeholder and the help line with the preset Waydroid, and when
// 任务完成后 offers 退出容器.

import assert from "node:assert/strict";
import test from "node:test";

import {addressPlaceholderKey, postActions, presetHelpKey} from "../../maa_webui/static/js/device.js";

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

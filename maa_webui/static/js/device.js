// What the page offers for the device (DESIGN 9.5, 11): the texts of the connection rows that depend on the preset, and the choices
// of 任务完成后. Kept apart from the views so that tests/js can check them without a DOM.

export const POST_ACTIONS = ["none", "exit_game", "exit_container"];

// Waydroid's address may stay empty: the server then looks it up (`waydroid status`). One that is filled in is used as it is.
export function addressPlaceholderKey(preset) {
  return preset === "Waydroid" ? "settings.connection.address_placeholder_waydroid" : "settings.connection.address_placeholder";
}

// The preset's help line.
export function presetHelpKey(preset) {
  return preset === "Waydroid" ? "settings.connection.preset_help_waydroid" : "settings.connection.preset_help";
}

// 任务完成后: 退出容器 only when there is something to stop, a configured container (`container`, from /api/state) or the
// preset Waydroid. A stored value stays in the list, so the select shows what is saved (the server then closes the game).
export function postActions(current, preset, container) {
  return POST_ACTIONS.filter((value) => value !== "exit_container" || Boolean(container) || preset === "Waydroid" || current === value);
}

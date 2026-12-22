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

// 设置 → 容器 (DESIGN 9.2): why docker could not be asked (GET /api/containers `problem`), each with its line under the select.
export const CONTAINER_PROBLEMS = ["missing", "denied", "daemon", "failed"];

function problemOf(answer) {
  return answer && CONTAINER_PROBLEMS.includes(answer.problem) ? answer.problem : null;
}

// The container select: 无, each Android container docker found (`name · address`), then the one in effect when it was
// not found, marked so (unmarked when docker could not be asked: nothing was looked for then). `answer`: GET
// /api/containers, null until it has arrived; `stored`: config container.name, null for the server's default, which
// only the answer names. `selected` is the one in effect; `known` whether that is known yet; `problem` the key of the
// line under the select, or null.
export function containerChoices(answer, stored, t) {
  const listed = answer && Array.isArray(answer.containers) ? answer.containers.filter((item) => item && typeof item.name === "string" && item.name) : [];
  const known = typeof stored === "string" || Boolean(answer && typeof answer.current === "string");
  const selected = typeof stored === "string" ? stored : known ? answer.current : "";
  const options = [{value: "", label: t("settings.container.none")}];
  for (const item of listed) options.push({value: item.name, label: item.address ? `${item.name} · ${item.address}` : item.name});
  if (selected && !listed.some((item) => item.name === selected)) options.push({value: selected, label: answer && !problemOf(answer) ? `${selected}${t("settings.container.not_found")}` : selected});
  const problem = problemOf(answer) ? `settings.container.problem.${answer.problem}` : null;
  return {options, selected, known, problem};
}

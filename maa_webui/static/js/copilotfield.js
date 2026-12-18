// The 作业 of a 抄作业 Copilot entry (DESIGN 7.3), above its options on the 牛杂 page: a box for a code of prts.plus and
// 读取, then the entry's rows (`options.jobs`), each with its stage and title and what the 作业 says of itself, 突袭 on
// 自动战斗's rows, remove, and reorder by dragging the grip or with ↑ / ↓ on it. Everything prts.plus wrote is shown as
// text (textContent only). The server keeps the files; the page only ever holds numbers. The rules are in copilot.js.

import {ApiError, get, post} from "./api.js";
import {h, icon, iconButton, nextId} from "./dom.js";
import {makeSortable, moveItem} from "./drag.js";
import {L, t} from "./i18n.js";
import {addRows, difficultyText, errorText, jobRows, loadedText, operText, parseCode, sendMode, stageText, storedRows} from "./copilot.js";
import {catalog} from "./store.js";
import {confirmDialog} from "./ui.js";

// What the page has been told of each 作业 (null: no file on the server), and the last message of each entry.
const summaries = new Map();
const statuses = new Map();

function entryLabels() {
  return Object.fromEntries((catalog.minigames.entries || []).map((entry) => [entry.value, entry.label]));
}

async function fetchSummaries(ids) {
  const missing = ids.filter((id) => !summaries.has(id));
  if (!missing.length) return;
  try {
    const doc = await get(`/api/copilot/summary?ids=${missing.join(",")}`);
    for (const id of missing) summaries.set(id, doc && doc.items ? (doc.items[String(id)] ?? null) : null);
  } catch (error) {
    console.warn(`copilot summaries: ${error.message}`);
  }
}

// A class as a 保全派驻 作业 writes it (the GUI's aliases), in the page's words; anything else as it is.
const ROLE_ALIASES = {pioneer: "Pioneer", vanguard: "Pioneer", warrior: "Warrior", guard: "Warrior", tank: "Tank", defender: "Tank", sniper: "Sniper", caster: "Caster", medic: "Medic", support: "Support", supporter: "Support", special: "Special", specialist: "Special"};

function roleName(role) {
  const known = ROLE_ALIASES[String(role).toLowerCase()];
  return known ? t(`oper.role.${known}`) : role;
}

function line(labelKey, text) {
  return h("p", {class: "copilot-line"}, h("span", {class: "copilot-key", i18n: labelKey}), h("span", {text}));
}

// What a 作业 says of itself: its stage, description, difficulty and operators; plain text only.
function summaryCard(type, row, summary) {
  const card = h("div", {class: "copilot-summary"});
  if (!summary) {
    card.append(h("p", {class: "field-note", text: t("copilot.no_file", {id: row.id})}));
    return card;
  }
  const stage = summary.stage || {};
  if (summary.kind === "ParadoxCopilot" && summary.operator) card.append(line("copilot.operator", L(summary.operator)));
  // 保全派驻 names a map, not a stage of the resource's stage files: shown as it is.
  if (summary.kind === "SSSCopilot") card.append(line("copilot.stage", stage.name || "?"));
  else if (stage.known) card.append(line("copilot.stage", [stage.code, stage.title].filter(Boolean).join(" ") + (stage.name && stage.name !== stage.code ? ` · ${stage.name}` : "")));
  else card.append(h("p", {class: "field-note", text: t("copilot.unknown_stage", {stage: stage.name || "?"})}));
  if (type === "Copilot") card.append(line("copilot.difficulty", difficultyText(summary.difficulty)));
  if (summary.details) card.append(h("p", {class: "copilot-details", text: summary.details}));
  if (summary.opers && summary.opers.length) card.append(line("copilot.opers", summary.opers.map(operText).join(t("copilot.sep"))));
  for (const group of summary.groups || []) card.append(line("copilot.group", `${group.name}: ${(group.opers || []).map(operText).join(" / ")}`));
  const sss = summary.sss;
  if (sss) {
    if (sss.buff) card.append(line("copilot.buff", sss.buff));
    if (sss.strategy) card.append(line("copilot.strategy", sss.strategy));
    if (sss.tool_men && sss.tool_men.length) card.append(line("copilot.tool_men", sss.tool_men.map((item) => `${roleName(item.role)} ${item.count}`).join(t("copilot.sep"))));
    if (sss.equipment && sss.equipment.length) card.append(line("copilot.equipment", sss.equipment.join(t("copilot.sep"))));
  }
  card.append(h("p", {class: "muted copilot-id", text: t("copilot.job_id", {id: summary.id})}));
  return card;
}

// `options` is the entry's live options object; `save()` stores it, `rerender()` rebuilds the entry's page (after a
// load that ticked 自动编队) and its start button.
export function copilotControl(entry, {options, save, rerender}) {
  const type = entry.task_type;
  const inputId = nextId("code");
  const input = h("input", {type: "text", id: inputId, class: "input", autocomplete: "off", spellcheck: false, i18nPlaceholder: "copilot.code_placeholder"});
  const loadButton = h("button", {type: "button", class: "btn btn-primary", i18n: "copilot.load"});
  const status = h("p", {class: "copilot-status", hidden: true, attrs: {"aria-live": "polite"}});
  const list = h("ol", {class: "plan-list copilot-list", i18nLabel: "copilot.list"});
  const modeLine = h("p", {class: "help copilot-mode"});
  const clearButton = h("button", {type: "button", class: "btn btn-small btn-quiet plan-clear", i18n: "btn.clear"});
  const tools = h("div", {class: "plan-tools"}, clearButton);
  const open = new Set(); // rows whose summary is shown, when there are several

  const rows = () => jobRows(options);
  const setStatus = (message, level) => {
    statuses.set(entry.value, message ? {message, level} : null);
    status.hidden = !message;
    status.textContent = message || "";
    status.className = ["copilot-status", level === "error" ? "error-text" : "muted"].join(" ");
  };
  const keep = (next) => {
    options.jobs = storedRows(type, next);
    save();
  };

  const rowElement = (row, index, all) => {
    const summary = summaries.get(row.id);
    const grip = h("button", {type: "button", class: "grip", i18nLabel: "btn.drag", i18nTitle: "btn.drag"}, icon("grip", 14));
    const stage = h("span", {class: "copilot-stage", text: summary === undefined ? "…" : stageText(summary) || `#${row.id}`});
    const title = summary && summary.title ? summary.title : summary === null ? t("copilot.no_file_short") : "";
    const head = h("div", {class: "plan-head"}, grip, h("span", {class: "plan-num", text: `${index + 1}.`}), stage, h("span", {class: "plan-name", text: title, title}));
    if (type === "Copilot") {
      const raid = h("input", {type: "checkbox", checked: row.raid});
      raid.addEventListener("change", () => {
        const next = rows().rows;
        next[index] = {...next[index], raid: raid.checked};
        keep(next);
        renderMode();
        rerender(false);
      });
      head.append(h("label", {class: "check copilot-raid"}, raid, h("span", {i18n: "copilot.raid"})));
    }
    const several = all.length > 1;
    const key = `${index}:${row.id}`;
    if (several) {
      const toggle = iconButton("info", "copilot.show_summary", () => {
        if (open.has(key)) open.delete(key);
        else open.add(key);
        render(index, ".copilot-toggle");
      });
      toggle.classList.add("copilot-toggle");
      toggle.setAttribute("aria-expanded", String(open.has(key)));
      head.append(toggle);
    }
    head.append(
      iconButton("x", "btn.delete", () => {
        const next = rows().rows;
        next.splice(index, 1);
        open.clear();
        keep(next);
        render(Math.min(index, next.length - 1));
        rerender(false);
      }),
    );
    const item = h("li", {class: "plan-row copilot-row"}, head);
    if (!several || open.has(key)) item.append(summaryCard(type, row, summary));
    return item;
  };

  const renderMode = () => {
    const mode = sendMode(type, rows().rows);
    modeLine.hidden = mode === "none";
    modeLine.textContent = mode === "none" ? "" : t(`copilot.mode.${type}.${mode}`);
  };

  const render = (focusIndex = -1, focusSelector = ".grip") => {
    const {rows: all, bad} = rows();
    list.replaceChildren(...all.map((row, index) => rowElement(row, index, all)));
    list.hidden = !all.length;
    tools.hidden = !all.length;
    if (bad && !status.textContent) setStatus(t("copilot.bad_rows"), "error");
    renderMode();
    if (focusIndex >= 0) list.children[focusIndex]?.querySelector(focusSelector)?.focus();
    const unknown = all.map((row) => row.id).filter((id) => !summaries.has(id));
    if (unknown.length) fetchSummaries(unknown).then(() => list.isConnected && render());
  };

  makeSortable(list, {
    item: ".copilot-row",
    handle: ".grip",
    onMove: (from, to, how) => {
      const next = rows().rows;
      moveItem(next, from, to);
      open.clear();
      keep(next);
      render(how.keyboard ? to : -1);
      rerender(false);
    },
  });

  const load = async () => {
    const code = input.value.trim();
    if (!parseCode(code)) {
      setStatus(t("copilot.err.bad_code"), "error");
      input.focus();
      return;
    }
    loadButton.disabled = true;
    setStatus(t("copilot.loading"), "info");
    try {
      const result = await post("/api/copilot/load", {entry: entry.value, code});
      for (const [id, summary] of Object.entries(result.items || {})) summaries.set(Number(id), summary);
      const before = rows().rows;
      const {rows: next, error} = addRows(type, before, result.jobs || []);
      if (error) {
        setStatus(t("copilot.err.too_many", {max: 50}), "error");
        return;
      }
      let message = loadedText(result, next.length - (type === "SSSCopilot" ? 0 : before.length));
      // A list needs 自动编队, as the GUI ticks it when its list mode is turned on.
      if (type === "Copilot" && sendMode(type, before) !== "list" && sendMode(type, next) === "list" && options.formation !== true) {
        options.formation = true;
        message = `${message} ${t("copilot.formation_on")}`;
      }
      options.jobs = storedRows(type, next);
      save();
      input.value = "";
      setStatus(message, "info");
      rerender(true);
    } catch (error) {
      setStatus(error instanceof ApiError ? errorText(error.body, entryLabels()) : String(error), "error");
    } finally {
      loadButton.disabled = false;
    }
  };

  loadButton.addEventListener("click", load);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      load();
    }
  });
  clearButton.addEventListener("click", async () => {
    const ok = await confirmDialog({titleKey: "oper.clear_title", message: t("copilot.clear_confirm"), okKey: "btn.clear", danger: true});
    if (!ok) return;
    open.clear();
    keep([]);
    setStatus(null);
    render();
    rerender(false);
  });

  const previous = statuses.get(entry.value);
  if (previous) setStatus(previous.message, previous.level);
  render();
  return h(
    "section",
    {class: "copilot"},
    h("h3", {class: "sub-title"}, h("label", {htmlFor: inputId, i18n: type === "SSSCopilot" ? "copilot.title_one" : "copilot.title"})),
    h("div", {class: "plan-add copilot-load"}, input, loadButton),
    h("p", {class: "help", i18n: type === "SSSCopilot" ? "copilot.code_help_one" : "copilot.code_help"}),
    status,
    list,
    modeLine,
    tools,
  );
}

// Stage suggestions of `options_from: stages` (DESIGN 6.4): which entries to offer, the note under the field when
// the value will not work today, and what a stage drops with the depot stock (9.4). Pure: no DOM, so tests/js/ can run
// it under node. `doc` is the response of GET /api/options/stages.

import {L, t} from "./i18n.js";

// The GUI treats an unknown code of two letters and one or two digits ("AD-7") as a stage of an event that has ended.
export const EVENT_CODE_RE = /^[A-Za-z]{2}-\d{1,2}$/;
// A typed stage as the resource's stages.json names it: "12-17-HARD" drops what "12-17" does.
const DIFFICULTY_RE = /-(HARD|NORMAL)$/i;

const own = (object, key) => !!object && typeof object === "object" && Object.prototype.hasOwnProperty.call(object, key);

function entriesOf(doc) {
  return doc && Array.isArray(doc.options) ? doc.options : [];
}

// Entries to suggest: never hidden ones; with `hide` (ui.hide_closed_stages) only those open now and usable.
export function visibleStages(doc, hide) {
  return entriesOf(doc).filter((entry) => !entry.hidden && (!hide || (entry.open && entry.usable !== false)));
}

// A permanent stage with the same two letters, so "CE-5" follows CE-6's open days; null when there is none.
function sameSeries(entries, value) {
  const prefix = value.slice(0, value.indexOf("-") + 1);
  return entries.find((entry) => entry.kind === "permanent" && EVENT_CODE_RE.test(entry.value) && entry.value.startsWith(prefix)) || null;
}

// Why `value` will not work today, or null. A warning only; it never blocks saving or running.
//   {kind: "closed_today", days}            a permanent stage that is not open on this game day
//   {kind: "not_started", start}            a stage of an event that has not started
//   {kind: "unusable", reason, minimum}     an event stage the installed MAA cannot run (reason as in the response)
//   {kind: "event_ended"}                   an event-like code that is not a stage of an open event
// Empty values and other hand-typed stages ("4-10", "H10-1-Hard", "SSReopen-XX", Annihilation) get no note, and
// without activity data there is no "event_ended" note, since the open event is not known.
export function stageNote(doc, value) {
  if (!doc || typeof value !== "string" || value === "") return null;
  const entries = entriesOf(doc);
  let entry = entries.find((item) => item.value === value) || null;
  if (!entry && EVENT_CODE_RE.test(value)) entry = sameSeries(entries, value);
  if (entry && entry.kind === "permanent") return entry.open ? null : {kind: "closed_today", days: entry.days || []};
  if (entry && entry.kind === "event") {
    if (entry.usable === false) return {kind: "unusable", reason: entry.reason, minimum: entry.minimum_required || ""};
    return entry.open ? null : {kind: "not_started", start: entry.start};
  }
  if (EVENT_CODE_RE.test(value) && doc.activity) return {kind: "event_ended"};
  return null;
}

// What `value` drops, as groups of {id, name, count} (count null when the depot does not list it or was never
// scanned): a listed stage its own `drops`, a code typed by hand the resource's one main drop. [] for none.
export function stageDrops(doc, value) {
  if (!doc || typeof value !== "string" || value === "") return [];
  const entry = entriesOf(doc).find((item) => item.value === value);
  let groups = entry ? entry.drops : null;
  if (!entry) {
    const code = own(doc.main_drops, value) ? value : value.replace(DIFFICULTY_RE, "");
    groups = own(doc.main_drops, code) && typeof doc.main_drops[code] === "string" ? [[doc.main_drops[code]]] : [];
  }
  if (!Array.isArray(groups)) return [];
  return groups
    .filter((group) => Array.isArray(group) && group.length)
    .map((group) =>
      group.map((id) => {
        const item = own(doc.items, id) ? doc.items[id] : {};
        const named = item.name && typeof item.name === "object" && (item.name.zh || item.name.en);
        return {id, name: named ? item.name : null, count: Number.isInteger(item.count) ? item.count : null};
      }),
    );
}

// The stock numbers as the GUI writes them: "12" for one item, "12&3 / 4&-- / 0&1" for groups ("--" not known);
// "" when no number is known, so that no bracket is shown at all.
export function stockText(groups) {
  if (!groups.some((group) => group.some((item) => item.count !== null))) return "";
  return groups.map((group) => group.map((item) => (item.count === null ? "--" : String(item.count))).join("&")).join(" / ");
}

// The line under the stage field, the GUI's stage tip: "UR-8: 扭转醇 (库存 12)" for a stage with one item, the
// catalog's tip for the others, "PR-A-1/2: 奶&盾芯片 (库存 12&3 / 4&5 / 0&1)". Without a known drop item there is no
// number: an event stage's text ("UR-5: 每理智0.7玉") or the tip alone ("CE-6: 龙门币"). Null for 当前/上次 (empty) and
// for stages nothing is known about.
export function dropLine(doc, value) {
  const groups = stageDrops(doc, value);
  const entry = value ? entriesOf(doc).find((item) => item.value === value) : null;
  const tip = entry && entry.kind === "permanent" ? L(entry.tip) : "";
  if (!groups.length) return tip || (entry && typeof entry.drop_text === "string" && entry.drop_text ? `${value}: ${entry.drop_text}` : null);
  const single = groups.length === 1 && groups[0].length === 1 ? groups[0][0] : null;
  const head = tip || (single && single.name ? `${value}: ${L(single.name, single.id)}` : "");
  if (!head) return null;
  const stock = stockText(groups);
  return stock ? `${head} (${t("stages.inventory")} ${stock})` : head;
}

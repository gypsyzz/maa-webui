// Stage suggestions of `options_from: stages` (DESIGN 6.4): which entries to offer, the note under the field when
// the value will not work today, and what a stage drops with the depot stock (9.4), from MAA's data or, where that names
// no item, the game's stage table. Pure: no DOM, so tests/js/ can run it under node. `doc` is the response of
// GET /api/options/stages.

import {L, lang, t} from "./i18n.js";

// The GUI treats an unknown code of two letters and one or two digits ("AD-7") as a stage of an event that has ended.
export const EVENT_CODE_RE = /^[A-Za-z]{2}-\d{1,2}$/;
// A typed stage as the resource's stages.json names it: "12-17-HARD" drops what "12-17" does.
const DIFFICULTY_RE = /-(HARD|NORMAL)$/i;
// What 合成玉 is made from: 源石碎片, which a factory makes from 固源岩 or 装置 only. An event's text about 玉 ("每理智0.7玉")
// belongs to these items of the stage table.
const JADE_SOURCES = ["30012", "30062"];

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

// An item id as {id, name, count}: name null when the item index does not name it, count null when the depot does not
// list it or was never scanned.
function itemOf(doc, id) {
  const item = own(doc.items, id) ? doc.items[id] : {};
  const named = item.name && typeof item.name === "object" && (item.name.zh || item.name.en);
  return {id, name: named ? item.name : null, count: Number.isInteger(item.count) ? item.count : null};
}

// A code typed by hand as a key of `map`: as typed, else without "-HARD" / "-NORMAL" ("12-17-HARD" drops what "12-17" does).
function codeIn(map, value) {
  const code = own(map, value) ? value : value.replace(DIFFICULTY_RE, "");
  return own(map, code) ? code : null;
}

// What `value` drops by MAA's data, as groups of {id, name, count}: a listed stage its own `drops`, a code typed by
// hand the resource's one main drop. [] for none.
export function stageDrops(doc, value) {
  if (!doc || typeof value !== "string" || value === "") return [];
  const entry = entriesOf(doc).find((item) => item.value === value);
  let groups = entry ? entry.drops : null;
  if (!entry) {
    const code = codeIn(doc.main_drops, value);
    groups = code !== null && typeof doc.main_drops[code] === "string" ? [[doc.main_drops[code]]] : [];
  }
  if (!Array.isArray(groups)) return [];
  return groups.filter((group) => Array.isArray(group) && group.length).map((group) => group.map((id) => itemOf(doc, id)));
}

// What `value` drops by the game's stage table, separate items {id, name, count} (each a main drop of its own, unlike
// the groups of the chip stages): a listed stage its `table_drops`, a code typed by hand the top-level `table_drops`.
// Only used where stageDrops gives none; [] for none. Items without a name are left out.
export function tableDrops(doc, value) {
  if (!doc || typeof value !== "string" || value === "") return [];
  const entry = entriesOf(doc).find((item) => item.value === value);
  const code = entry ? null : codeIn(doc.table_drops, value);
  const ids = entry ? entry.table_drops : code !== null ? doc.table_drops[code] : null;
  if (!Array.isArray(ids)) return [];
  return ids.filter((id) => typeof id === "string").map((id) => itemOf(doc, id)).filter((item) => item.name);
}

// The stock numbers as the GUI writes them: "12" for one item, "12&3 / 4&-- / 0&1" for groups ("--" not known);
// "" when no number is known, so that no bracket is shown at all.
export function stockText(groups) {
  if (!groups.some((group) => group.some((item) => item.count !== null))) return "";
  return groups.map((group) => group.map((item) => (item.count === null ? "--" : String(item.count))).join("&")).join(" / ");
}

// The stage table's items of `value` in the order of the line, and the event's text: `inside` when the text is about 玉
// and an item is what 玉 is made from (JADE_SOURCES). Those items come first then, the text in the first one's bracket;
// any other text goes at the end of the line.
function tableLayout(doc, value) {
  const items = tableDrops(doc, value);
  const entry = items.length ? entriesOf(doc).find((item) => item.value === value) : null;
  const text = entry && typeof entry.drop_text === "string" ? entry.drop_text : "";
  const jade = text.includes("玉") ? items.filter((item) => JADE_SOURCES.includes(item.id)) : [];
  return jade.length ? {items: [...jade, ...items.filter((item) => !jade.includes(item))], text, inside: true} : {items, text, inside: false};
}

// The numbers at the end of a suggestion row: those of the line's bracket, or "540 / 2885" for the stage table's items
// (in the line's order).
export function dropStock(doc, value) {
  const groups = stageDrops(doc, value);
  return stockText(groups.length ? groups : tableLayout(doc, value).items.map((item) => [item]));
}

// The stage table's items for the line, one part each: "固源岩 (库存 540)", "糖 (库存 --)", without brackets when no
// count is known; `note` goes into the first one's bracket: "固源岩 (库存 540，每理智0.7玉)", "固源岩 (每理智0.7玉)".
function tableParts(items, note) {
  const known = items.some((item) => item.count !== null);
  return items.map((item, index) => {
    const inside = [known ? `${t("stages.inventory")} ${item.count === null ? "--" : item.count}` : "", index === 0 ? note : ""].filter(Boolean);
    const name = L(item.name, item.id);
    return inside.length ? `${name} (${inside.join(lang() === "zh" ? "，" : ", ")})` : name;
  });
}

// The line under the stage field in parts that are kept whole where it wraps (the stage table's items one by one, each
// with the separator that follows it, then the event's text unless it went into a bracket), else the line as one part.
// dropLine joins them.
export function dropParts(doc, value) {
  const groups = stageDrops(doc, value);
  const entry = value ? entriesOf(doc).find((item) => item.value === value) : null;
  const tip = entry && entry.kind === "permanent" ? L(entry.tip) : "";
  const text = entry && typeof entry.drop_text === "string" ? entry.drop_text : "";
  if (!groups.length) {
    const table = tip ? {items: []} : tableLayout(doc, value);
    if (table.items.length) {
      const parts = [...tableParts(table.items, table.inside ? text : ""), ...(text && !table.inside ? [text] : [])];
      parts[0] = `${value}: ${parts[0]}`;
      return parts.map((part, index) => (index === parts.length - 1 ? part : `${part} ${index < table.items.length - 1 ? "/" : "·"}`));
    }
    const line = tip || (text ? `${value}: ${text}` : "");
    return line ? [line] : null;
  }
  const single = groups.length === 1 && groups[0].length === 1 ? groups[0][0] : null;
  const head = tip || (single && single.name ? `${value}: ${L(single.name, single.id)}` : "");
  if (!head) return null;
  const stock = stockText(groups);
  return [stock ? `${head} (${t("stages.inventory")} ${stock})` : head];
}

// The line under the stage field, the GUI's stage tip: "UR-8: 扭转醇 (库存 12)" for a stage with one item, the
// catalog's tip for the others, "PR-A-1/2: 奶&盾芯片 (库存 12&3 / 4&5 / 0&1)". Without a drop item from MAA's data:
// the stage table's items, each with its count, and the event stage's text, in the bracket of what 玉 is made from when
// it is about 玉 ("UR-5: 固源岩 (库存 540，每理智0.7玉) / 糖 (库存 2885)"), else at the end ("XX-1: 糖 (库存 2885) · 代理");
// else no number: the text ("UR-5: 每理智0.7玉") or the tip alone ("CE-6: 龙门币"). Null for 当前/上次 (empty) and for
// stages nothing is known about.
export function dropLine(doc, value) {
  const parts = dropParts(doc, value);
  return parts ? parts.join(" ") : null;
}

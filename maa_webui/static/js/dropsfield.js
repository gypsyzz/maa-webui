// The control of a `drops` field (指定材料, DESIGN 6.7): a material select (不选择 first, then the GUI's list in its order)
// and the quantity, shown once a material is chosen. A stored value it cannot show stays selected as the current value,
// named in plain text, and is sent as it is until another choice replaces it. The rules are in drops.js.

import {h, nextId} from "./dom.js";
import {L, t} from "./i18n.js";
import {DROP_MAX, DROP_MIN, dropsValue, keptText, readDrops, validCount} from "./drops.js";
import {optionEvents, optionsDoc} from "./store.js";

const KEPT = "\u0000kept";

export function dropsControl(field, {id, value, write}) {
  let items = null;
  let loaded = false;
  const select = h("select", {id, class: "input"});
  const countId = nextId("drop-count");
  const count = h("input", {type: "number", id: countId, class: "input input-number", min: String(DROP_MIN), max: String(DROP_MAX), step: "1", inputMode: "numeric"});
  const countRow = h("div", {class: "drops-count"}, h("label", {htmlFor: countId, i18n: "drops.quantity"}), count);
  const error = h("p", {class: "field-error", hidden: true, attrs: {"aria-live": "polite"}});
  const note = h("p", {class: "field-note", hidden: true});

  const render = () => {
    const current = value();
    const state = readDrops(current, items);
    select.replaceChildren(h("option", {value: "", text: t("drops.none")}));
    if (state.state === "kept") select.append(h("option", {value: KEPT, text: t("form.current_value", {value: keptText(current, items)})}));
    for (const item of items || []) select.append(h("option", {value: item.value, text: L(item.label, item.value), title: item.value}));
    select.value = state.state === "one" ? state.id : state.state === "kept" ? KEPT : "";
    countRow.hidden = state.state !== "one";
    if (state.state === "one") count.value = String(state.count);
    note.hidden = !(state.state === "kept" || (loaded && !items));
    note.textContent = state.state === "kept" ? t("drops.kept") : loaded && !items ? t("drops.unavailable") : "";
    error.hidden = true;
  };

  select.addEventListener("change", () => {
    if (select.value === KEPT) return;
    const quantity = Number(count.value);
    write(dropsValue(select.value, validCount(quantity) ? quantity : DROP_MIN));
    render();
  });
  const commit = (final) => {
    const quantity = Number(count.value.trim() === "" ? NaN : count.value);
    const ok = validCount(quantity);
    count.setAttribute("aria-invalid", String(!ok));
    if (ok) {
      error.hidden = true;
      if (select.value && select.value !== KEPT) write(dropsValue(select.value, quantity));
    } else if (final) {
      error.hidden = false;
      error.textContent = t("drops.err_count", {max: DROP_MAX});
    }
  };
  count.addEventListener("input", () => commit(false));
  count.addEventListener("change", () => commit(true));

  const load = () =>
    optionsDoc(field.options_from).then((doc) => {
      loaded = true;
      items = doc.available === true && Array.isArray(doc.options) ? doc.options : null;
      render();
    });
  const off = optionEvents.on("stale", (source) => {
    if (!select.isConnected) off();
    else if (source === field.options_from) load();
  });
  render();
  load();
  return {control: h("div", {class: "field-control drops-control"}, select, countRow), error, note};
}

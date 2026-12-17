// The quiet label in the top row (DESIGN 11, 13): a new web UI version (`有新版本 0.3.0`), else a failed automatic MAA
// update. Grey text, a thin border and a small up arrow; on narrow screens only the arrow, with the text as its name.
// A click opens 设置 at 软件更新; it is a real link, so it also opens in a new tab.

import {h, icon} from "./dom.js";
import {onLangChange, t} from "./i18n.js";
import {at} from "./prefix.js";
import {runState} from "./store.js";
import {topNotice} from "./webui.js";

export const UPDATE_HASH = "#update";

export function initUpdateLabel(slot, onOpen) {
  const text = h("span", {class: "update-label-text"});
  const link = h("a", {class: "update-label", href: at(`/settings${UPDATE_HASH}`), hidden: true}, icon("arrowUp", 14), text);
  link.addEventListener("click", (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onOpen();
  });
  const render = () => {
    const notice = topNotice({webui_latest: runState.webuiLatest, maa_update_failed: runState.maaUpdateFailed});
    link.hidden = !notice;
    if (!notice) return;
    const words = notice.kind === "webui" ? t("label.new_version", {version: notice.version}) : t("label.maa_failed");
    const tip = notice.kind === "webui" ? t("label.new_version_tip", {version: notice.version}) : t("label.maa_failed_tip");
    link.dataset.kind = notice.kind;
    text.textContent = words;
    link.setAttribute("aria-label", words);
    link.title = tip;
  };
  runState.on("state", render);
  onLangChange(render);
  slot.replaceWith(link);
  render();
}

// The timer switch in the top bar of every view (DESIGN 12.4): off, no timer starts a run; starting by hand works as
// before and a run that is active goes on. One click, no confirmation. Changes made elsewhere (another tab, the
// instance selector) arrive as an `enabled` event on the log stream, and with the regular /api/state refresh.

import {errorText, post} from "./api.js";
import {onLangChange, t} from "./i18n.js";
import {runState} from "./store.js";
import {createTimerSwitch} from "./timerswitch.js";
import {toast} from "./ui.js";

export function initTimerSwitch(slot) {
  let busy = false;
  const control = createTimerSwitch({
    label: t("timers.label"),
    className: "topbar-switch",
    onToggle: async (on) => {
      busy = true;
      render();
      try {
        runState.apply(await post("/api/enabled", {enabled: on}));
      } catch (error) {
        toast(t("timers.failed", {error: errorText(error)}), "error");
      } finally {
        busy = false;
        render();
      }
    },
  });
  const render = () => control.set(runState.enabled !== false, {busy, name: t("timers.label")});
  runState.on("state", render);
  onLangChange(render);
  slot.replaceWith(control.el);
  render();
}

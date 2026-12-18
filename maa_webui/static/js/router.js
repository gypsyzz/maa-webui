// Four views switched in place; each has its own URL through the History API (DESIGN 11). Behind the gateway the
// URLs carry its prefix (/second/farm, DESIGN 12.5).

import {PREFIX, within} from "./prefix.js";

// `/` shows 一键长草 too.
export const VIEW_PATHS = {farm: "/farm", battle: "/battle", niuza: "/niuza", settings: "/settings"};

// Views that show the side column (log and screenshot panel); 设置 does not.
export function hasSideColumn(view) {
  return view in VIEW_PATHS && view !== "settings";
}

export function viewOfPath(pathname, prefix = "") {
  const path = within(pathname, prefix).replace(/\/+$/, "") || "/";
  return Object.keys(VIEW_PATHS).find((view) => VIEW_PATHS[view] === path) || "farm";
}

// The address of a view, as the browser shows it.
export function viewHref(view, prefix = "") {
  return prefix + VIEW_PATHS[view];
}

export class Router {
  constructor(nav, onShow) {
    this.nav = nav;
    this.onShow = onShow;
    this.current = null;
    nav.addEventListener("click", (event) => {
      const link = event.target.closest("a[data-view]");
      if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      this.go(link.dataset.view);
    });
    window.addEventListener("popstate", () => this.show(viewOfPath(location.pathname, PREFIX)));
  }

  start(initial) {
    const view = VIEW_PATHS[initial] ? initial : viewOfPath(location.pathname, PREFIX);
    history.replaceState({view}, "", location.href);
    this.show(view);
  }

  go(view) {
    if (!VIEW_PATHS[view]) return;
    if (view !== this.current) history.pushState({view}, "", viewHref(view, PREFIX) + location.search);
    this.show(view);
  }

  show(view) {
    const previous = this.current;
    this.current = view;
    for (const link of this.nav.querySelectorAll("a[data-view]")) {
      if (link.dataset.view === view) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    this.onShow(view, previous);
  }
}

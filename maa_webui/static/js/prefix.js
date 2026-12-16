// Where this page's instance is served (DESIGN 12.5): behind the gateway under /<slug>, opened on its own port at the
// root. Every URL the front end builds goes through `at`: the API, the event stream, the screenshot, the tabs.

// The server puts the prefix into the page (data-prefix); anything else than /<slug> counts as none.
const PREFIX_RE = /^\/[a-z0-9][a-z0-9_-]{0,31}$/;

export function cleanPrefix(value) {
  return typeof value === "string" && PREFIX_RE.test(value) ? value : "";
}

export const PREFIX = typeof document === "undefined" || !document.body ? "" : cleanPrefix(document.body.dataset.prefix);

// An absolute path of this instance (`/api/state`, `/farm`) as the browser has to ask for it.
export function at(path, prefix = PREFIX) {
  return prefix + path;
}

// The path inside this instance (`/farm`) of a path the browser shows (`/second/farm`).
export function within(pathname, prefix = PREFIX) {
  if (!prefix) return pathname;
  if (pathname === prefix) return "/";
  return pathname.startsWith(`${prefix}/`) ? pathname.slice(prefix.length) : pathname;
}

// localStorage key of a setting that belongs to one instance. Behind the gateway every instance has the same origin,
// and so the same storage: the key carries the slug. On its own port the origin is the instance's alone.
export function storageKey(name, prefix = PREFIX) {
  return prefix ? `${name}@${prefix.slice(1)}` : name;
}

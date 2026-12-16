// HTTP client for DESIGN section 8. Every non-GET request carries X-MAA-WebUI: 1, and Content-Type: application/json
// when it has a body. Errors become ApiError with the server's `error` and `field`. Paths are the instance's own
// (`/api/state`); behind the gateway they get its prefix (DESIGN 12.5).

import {t} from "./i18n.js";
import {at} from "./prefix.js";

export class ApiError extends Error {
  constructor(status, message, field = null, body = null) {
    super(message);
    this.status = status;
    this.field = field;
    this.body = body;
  }
}

export async function request(method, path, body) {
  const init = {method, headers: {}, cache: "no-store", credentials: "same-origin"};
  if (method !== "GET" && method !== "HEAD") init.headers["X-MAA-WebUI"] = "1";
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
    // Lets a save started while the page is being closed finish (browsers cap keepalive bodies at 64 KiB).
    if (new TextEncoder().encode(init.body).length < 60000) init.keepalive = true;
  }
  let response;
  try {
    response = await fetch(at(path), init);
  } catch {
    throw new ApiError(0, t("msg.network_error"));
  }
  const text = await response.text().catch(() => "");
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    const message = data && typeof data.error === "string" ? data.error : `HTTP ${response.status}`;
    throw new ApiError(response.status, message, data && typeof data.field === "string" ? data.field : null, data);
  }
  return data;
}

export const get = (path) => request("GET", path);
export const put = (path, body) => request("PUT", path, body);
export const post = (path, body) => request("POST", path, body);

// Error text for the user: the server's message, prefixed with the field path when there is one.
export function errorText(error) {
  if (!(error instanceof ApiError)) return String((error && error.message) || error);
  return error.field && !error.message.includes(error.field) ? `${error.message} (${error.field})` : error.message;
}

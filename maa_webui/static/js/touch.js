// Touch input on the screenshot (DESIGN 9.3): where a pointer lands on the picture, what a gesture sends, and when
// nothing may be sent. No DOM here; tests/js/touch.test.mjs runs it under node.

export const MOVE_SLOP_PX = 8; // displayed pixels a press may move and still be a tap or a long press
export const LONG_PRESS_MS = 500; // held this long without moving: a long press
export const DURATION_MS = [50, 3000]; // the server's range for swipes and long presses
export const MAX_AGE_MS = 10000; // an older picture is refreshed instead of tapped on

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

// The picture pixel under a client point, for an <img> drawn with `object-fit: contain` in `box` (its client rect):
// the picture is scaled to fit and centred, with empty bars on two sides. Outside the picture: null, or with `clampTo`
// the nearest pixel on its edge (the end of a swipe that left the picture).
export function toImagePoint(box, natural, point, clampTo = false) {
  if (!(natural.width > 0 && natural.height > 0 && box.width > 0 && box.height > 0)) return null;
  const scale = Math.min(box.width / natural.width, box.height / natural.height);
  const left = box.left + (box.width - natural.width * scale) / 2;
  const top = box.top + (box.height - natural.height * scale) / 2;
  let x = Math.floor((point.x - left) / scale);
  let y = Math.floor((point.y - top) / scale);
  const inside = x >= 0 && y >= 0 && x < natural.width && y < natural.height;
  if (!inside && !clampTo) return null;
  x = clamp(x, 0, natural.width - 1);
  y = clamp(y, 0, natural.height - 1);
  return {x, y};
}

// The request for a finished gesture: `start` and `end` in picture pixels, `moved` the largest distance from the start
// in displayed pixels, `heldMs` from press to release. Little movement: a tap, or a long press (a swipe on one point)
// when held; otherwise a swipe with its real duration, clamped to the server's range.
export function gestureAction(start, end, moved, heldMs) {
  const duration = clamp(Math.round(heldMs), DURATION_MS[0], DURATION_MS[1]);
  if (moved < MOVE_SLOP_PX) {
    if (heldMs < LONG_PRESS_MS) return {action: "tap", x: start.x, y: start.y};
    return {action: "swipe", x1: start.x, y1: start.y, x2: start.x, y2: start.y, duration_ms: duration};
  }
  return {action: "swipe", x1: start.x, y1: start.y, x2: end.x, y2: end.y, duration_ms: duration};
}

// A run that uses the device (any kind but an update) blocks touch input.
export function runBlocks(run) {
  return Boolean(run && run.state && run.state !== "idle" && run.kind !== "update");
}

// Why a pointer action on the picture sends nothing, or null when it may be sent:
//   "off"        touch input is not allowed by the server (MAA_WEBUI_TOUCH), or 仅查看 is ticked: the picture is only a picture
//   "running"    a task is running: nothing is sent, a hint says why
//   "stale"      the picture is older than MAX_AGE_MS or the last refresh failed: the click refreshes it instead
// `needsPicture` false (the back key): an old picture does not matter.
export function blockReason({enabled, viewOnly, run, pictureAt, failed, now}, needsPicture = true) {
  if (!enabled || viewOnly) return "off";
  if (runBlocks(run)) return "running";
  if (needsPicture && (failed || !pictureAt || now - pictureAt > MAX_AGE_MS)) return "stale";
  return null;
}

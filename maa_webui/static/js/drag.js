// Reordering a list by dragging a handle, with pointer events (mouse, pen and touch alike). The handle is a
// button: ArrowUp / ArrowDown on it moves the item for keyboard users.
//
// While the pointer is down the dragged item never leaves the document: its siblings are moved around it instead,
// because removing the element that holds the pointer capture, even to insert it again at once, releases the capture.
// Only releasing the pointer commits a drag. Everything else that ends one (pointercancel, losing the capture, the
// window losing focus, the list being rebuilt, a new drag, a key move) puts the item back where it started.

const THRESHOLD = 4;
const EDGE = 48;

function scrollParent(el) {
  for (let node = el.parentElement; node; node = node.parentElement) {
    const style = getComputedStyle(node);
    if (/(auto|scroll)/.test(style.overflowY) && node.scrollHeight > node.clientHeight) return node;
  }
  return document.scrollingElement || document.documentElement;
}

// What ending a drag that got past the threshold does. `reason`: "drop" (the pointer was released) or "cancel".
// `from`: the item's index when the drag started; `to`: its index now, -1 when it is no longer in the list.
export function dragOutcome(reason, from, to) {
  const drop = reason === "drop";
  const moved = to >= 0 && to !== from;
  return {move: drop && moved, restore: !drop && moved, swallowClick: drop};
}

// makeSortable(list, {item: ".row", handle: ".grip", onMove(from, to)})
export function makeSortable(list, {item: itemSelector, handle: handleSelector, onMove}) {
  const items = () => [...list.children].filter((child) => child.matches(itemSelector));
  let finishActive = null; // ends the drag in progress

  list.addEventListener("keydown", (event) => {
    const handle = event.target.closest(handleSelector);
    if (!handle || !list.contains(handle) || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
    event.preventDefault();
    finishActive?.("cancel"); // so the indices below are those of the saved order
    const all = items();
    const from = all.indexOf(handle.closest(itemSelector));
    const to = event.key === "ArrowUp" ? from - 1 : from + 1;
    if (from >= 0 && to >= 0 && to < all.length) onMove(from, to, {keyboard: true});
  });

  list.addEventListener("pointerdown", (down) => {
    const handle = down.target.closest(handleSelector);
    if (!handle || !list.contains(handle) || (down.pointerType === "mouse" && down.button !== 0)) return;
    const item = handle.closest(itemSelector);
    if (!item) return;
    finishActive?.("cancel");
    down.preventDefault();
    handle.setPointerCapture(down.pointerId);
    const from = items().indexOf(item);
    const grabDelta = down.clientY - item.getBoundingClientRect().top;
    const scroller = scrollParent(list);
    let dragging = false;
    let lastY = down.clientY;
    let scrollTimer = null;

    const place = () => {
      item.style.transform = "";
      const height = item.offsetHeight;
      const center = lastY - grabDelta + height / 2;
      let sibling = item.previousElementSibling;
      while (sibling && sibling.matches(itemSelector)) {
        const rect = sibling.getBoundingClientRect();
        if (center >= rect.top + rect.height / 2) break;
        item.after(sibling);
        sibling = item.previousElementSibling;
      }
      sibling = item.nextElementSibling;
      while (sibling && sibling.matches(itemSelector)) {
        const rect = sibling.getBoundingClientRect();
        if (center <= rect.top + rect.height / 2) break;
        item.before(sibling);
        sibling = item.nextElementSibling;
      }
      const natural = item.getBoundingClientRect().top;
      item.style.transform = `translateY(${Math.round(lastY - grabDelta - natural)}px)`;
    };

    const autoscroll = () => {
      if (item.parentNode !== list) return finish("cancel"); // the list was rebuilt
      const isRoot = scroller === document.scrollingElement || scroller === document.documentElement;
      const top = isRoot ? 0 : scroller.getBoundingClientRect().top;
      const bottom = isRoot ? window.innerHeight : scroller.getBoundingClientRect().bottom;
      let delta = 0;
      if (lastY < top + EDGE) delta = -Math.ceil((top + EDGE - lastY) / 4);
      else if (lastY > bottom - EDGE) delta = Math.ceil((lastY - bottom + EDGE) / 4);
      if (delta) {
        scroller.scrollTop += delta;
        place();
      }
    };

    const move = (event) => {
      if (item.parentNode !== list) return finish("cancel");
      lastY = event.clientY;
      if (!dragging) {
        if (Math.abs(lastY - down.clientY) < THRESHOLD) return;
        dragging = true;
        item.classList.add("dragging");
        list.classList.add("sorting");
        scrollTimer = setInterval(autoscroll, 30);
      }
      event.preventDefault();
      place();
    };

    // Runs once, whatever ends the drag.
    const finish = (reason) => {
      if (finishActive !== finish) return;
      finishActive = null;
      for (const [type, listener] of listeners) window.removeEventListener(type, listener, true);
      window.removeEventListener("blur", blur);
      clearInterval(scrollTimer);
      item.style.transform = "";
      item.classList.remove("dragging");
      list.classList.remove("sorting");
      if (!dragging) return;
      const to = item.parentNode === list ? items().indexOf(item) : -1;
      const outcome = dragOutcome(reason, from, to);
      if (outcome.restore) {
        const others = items().filter((other) => other !== item);
        if (others[from]) others[from].before(item);
        else others.at(-1).after(item);
      }
      if (outcome.swallowClick) {
        // A click follows pointerup on the handle in the same input task; swallow that one only.
        const swallow = (click) => {
          click.preventDefault();
          click.stopImmediatePropagation();
        };
        handle.addEventListener("click", swallow, {once: true, capture: true});
        setTimeout(() => handle.removeEventListener("click", swallow, {capture: true}), 0);
      }
      if (outcome.move) onMove(from, to, {keyboard: false});
    };

    const ofThisPointer = (handler) => (event) => {
      if (event.pointerId === down.pointerId) handler(event);
    };
    // On the window, so a release or cancel is seen wherever the pointer is. Losing the capture before the release
    // means the handle left the document (the list was rebuilt) or another element took the pointer.
    const listeners = [
      ["pointermove", ofThisPointer(move)],
      ["pointerup", ofThisPointer(() => finish("drop"))],
      ["pointercancel", ofThisPointer(() => finish("cancel"))],
      ["lostpointercapture", ofThisPointer((event) => (event.target === handle || !handle.isConnected) && finish("cancel"))],
    ];
    const blur = (event) => event.target === window && finish("cancel");
    for (const [type, listener] of listeners) window.addEventListener(type, listener, true);
    window.addEventListener("blur", blur);
    finishActive = finish;
  });
}

export function moveItem(array, from, to) {
  const [entry] = array.splice(from, 1);
  array.splice(to, 0, entry);
  return array;
}

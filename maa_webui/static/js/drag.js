// Reordering a list by dragging a handle, with pointer events (mouse, pen and touch alike). The handle is a
// button: ArrowUp / ArrowDown on it moves the item for keyboard users.

const THRESHOLD = 4;
const EDGE = 48;

function scrollParent(el) {
  for (let node = el.parentElement; node; node = node.parentElement) {
    const style = getComputedStyle(node);
    if (/(auto|scroll)/.test(style.overflowY) && node.scrollHeight > node.clientHeight) return node;
  }
  return document.scrollingElement || document.documentElement;
}

// makeSortable(list, {item: ".row", handle: ".grip", onMove(from, to)})
export function makeSortable(list, {item: itemSelector, handle: handleSelector, onMove}) {
  const items = () => [...list.children].filter((child) => child.matches(itemSelector));

  list.addEventListener("keydown", (event) => {
    const handle = event.target.closest(handleSelector);
    if (!handle || !list.contains(handle) || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
    event.preventDefault();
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
        list.insertBefore(item, sibling);
        sibling = item.previousElementSibling;
      }
      sibling = item.nextElementSibling;
      while (sibling && sibling.matches(itemSelector)) {
        const rect = sibling.getBoundingClientRect();
        if (center <= rect.top + rect.height / 2) break;
        list.insertBefore(sibling, item);
        sibling = item.nextElementSibling;
      }
      const natural = item.getBoundingClientRect().top;
      item.style.transform = `translateY(${Math.round(lastY - grabDelta - natural)}px)`;
    };

    const autoscroll = () => {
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
      if (event.pointerId !== down.pointerId) return;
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

    const end = (event) => {
      if (event.pointerId !== down.pointerId) return;
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", end);
      handle.removeEventListener("pointercancel", end);
      clearInterval(scrollTimer);
      item.style.transform = "";
      item.classList.remove("dragging");
      list.classList.remove("sorting");
      if (!dragging) return;
      // A click follows pointerup on the handle in the same input task; swallow that one only.
      const swallow = (click) => {
        click.preventDefault();
        click.stopImmediatePropagation();
      };
      handle.addEventListener("click", swallow, {once: true, capture: true});
      setTimeout(() => handle.removeEventListener("click", swallow, {capture: true}), 0);
      const to = items().indexOf(item);
      if (to !== from && to >= 0) onMove(from, to, {keyboard: false});
    };

    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
  });
}

export function moveItem(array, from, to) {
  const [entry] = array.splice(from, 1);
  array.splice(to, 0, entry);
  return array;
}

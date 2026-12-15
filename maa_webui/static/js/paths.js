// Dot paths into plain JSON objects (DESIGN 6.1). Every segment is an object key, also when it is a number:
// `recruitment_time.3` is obj["recruitment_time"]["3"], never an array index. Mirrors maa_webui/util.py.

export function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function own(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}

// Assignment that cannot reach the prototype (`__proto__` as a key is a plain property here, as in JSON.parse).
function assign(obj, key, value) {
  if (key === "__proto__") {
    Object.defineProperty(obj, key, {value, writable: true, enumerable: true, configurable: true});
  } else {
    obj[key] = value;
  }
}

export function clone(value) {
  return value === undefined ? undefined : structuredClone(value);
}

export function hasPath(obj, path) {
  let current = obj;
  for (const part of String(path).split(".")) {
    if (!isObject(current) || !own(current, part)) return false;
    current = current[part];
  }
  return true;
}

export function getPath(obj, path, fallback = undefined) {
  let current = obj;
  for (const part of String(path).split(".")) {
    if (!isObject(current) || !own(current, part)) return fallback;
    current = current[part];
  }
  return current;
}

// Set a dot path, creating intermediate objects; a non-object in the way is replaced.
export function setPath(obj, path, value) {
  const parts = String(path).split(".");
  let current = obj;
  for (const part of parts.slice(0, -1)) {
    if (!own(current, part) || !isObject(current[part])) assign(current, part, {});
    current = current[part];
  }
  assign(current, parts[parts.length - 1], value);
  return obj;
}

// Delete a dot path. Parents that this removal leaves empty are deleted too; objects that were already empty stay.
export function deletePath(obj, path) {
  const parts = String(path).split(".");
  const chain = [obj];
  for (const part of parts.slice(0, -1)) {
    const parent = chain[chain.length - 1];
    if (!own(parent, part) || !isObject(parent[part])) return false;
    chain.push(parent[part]);
  }
  const last = parts[parts.length - 1];
  if (!isObject(chain[chain.length - 1]) || !own(chain[chain.length - 1], last)) return false;
  delete chain[chain.length - 1][last];
  for (let depth = chain.length - 1; depth > 0; depth--) {
    if (Object.keys(chain[depth]).length) break;
    delete chain[depth - 1][parts[depth - 1]];
  }
  return true;
}

// Equality of JSON values: true/false never equal 1/0, numbers compare by value, objects ignore key order.
export function jsonEqual(left, right) {
  if (typeof left === "boolean" || typeof right === "boolean") return left === right;
  if (typeof left === "number" && typeof right === "number") return left === right;
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) return false;
    return left.every((item, index) => jsonEqual(item, right[index]));
  }
  if (isObject(left) && isObject(right)) {
    const keys = Object.keys(left);
    if (keys.length !== Object.keys(right).length) return false;
    return keys.every((key) => own(right, key) && jsonEqual(left[key], right[key]));
  }
  if (left === undefined) left = null;
  if (right === undefined) right = null;
  return left === right;
}

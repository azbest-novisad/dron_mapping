const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  attributes = {};
  handlers = {};
  children = [];
  classList = {toggle() {}};

  setAttribute(name, value) { this.attributes[name] = String(value); }
  toggleAttribute(name, enabled) { this.attributes[name] = enabled; }
  addEventListener(name, handler) { this.handlers[name] = handler; }
  append(...elements) { this.children.push(...elements); }
  fire(name, event) { this.handlers[name](event); }
}

const elements = new Map();
const get = (id) => {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};
const document = {
  getElementById: get,
  createElement: () => new Element(),
  createElementNS: () => new Element(),
};
get("preview-data").textContent = fs.readFileSync(0, "utf8");
vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), {document});

assert.equal(get("map-status").textContent, "2 of 4 time points mapped");
assert.equal(get("previous").disabled, true);
assert.equal(get("timeline").max, "3");
assert.equal(get("seconds").textContent, "00:00:01.000");
assert.match(get("heading").attributes.transform, /rotate\(90\)$/);
assert.equal(get("gimbal_yaw").textContent, "-12°");
assert.equal(get("gimbal_roll").textContent, "-90°");
assert.equal(get("warnings").children[1].textContent, "</script><img src=x>");
assert.match(get("reversal-summary").textContent, /before the interval/);
assert.equal((get("route").children[0].attributes.d.match(/M/g) || []).length, 2);

get("next").fire("click");
assert.equal(get("position").textContent, "Point 2 of 4");
assert.equal(get("heading").attributes.hidden, true);
assert.equal(get("aircraft_yaw").textContent, "Unavailable");
assert.match(get("selection-status").textContent, /GPS unavailable/);

get("timeline").value = "3";
get("timeline").fire("input");
assert.equal(get("next").disabled, true);
assert.equal(get("position").textContent, "Point 4 of 4");

const marker = get("markers").children[1];
marker.fire("click");
assert.equal(marker.attributes["aria-pressed"], "true");
assert.equal(get("seconds").textContent, "00:00:03.250");
assert.equal(get("timeline").value, "2");
assert.equal(get("heading").attributes.hidden, false);
get("markers").children[0].fire("keydown", {key: "Enter", preventDefault() {}});
assert.equal(get("position").textContent, "Point 1 of 4");
get("zoom-in").fire("click");
assert.notEqual(get("map").attributes.viewBox, "0 0 1000 650");
get("fit").fire("click");
assert.equal(get("map").attributes.viewBox, "0 0 1000 650");

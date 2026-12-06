const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  attributes = {};
  handlers = {};
  children = [];
  checked = true;
  classList = {toggle() {}, add() {}, remove() {}};

  setAttribute(name, value) { this.attributes[name] = String(value); }
  toggleAttribute(name, enabled) { this.attributes[name] = enabled; }
  addEventListener(name, handler) { this.handlers[name] = handler; }
  append(...elements) {
    for (const element of elements) element.parent = this;
    this.children.push(...elements);
  }
  remove() { this.parent.children = this.parent.children.filter((element) => element !== this); }
  replaceChildren(...elements) { this.children = elements; }
  fire(name, event) { this.handlers[name](event); }
}

let elements = new Map();
const get = (id) => {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};
const images = [];
const document = {
  getElementById: get,
  createElement: (tag) => {
    const element = new Element();
    if (tag === "img") images.push(element);
    return element;
  },
  createElementNS: () => new Element(),
};
const preview = JSON.parse(fs.readFileSync(0, "utf8"));
const script = fs.readFileSync(process.argv[2], "utf8");
function openPreview(data) {
  elements = new Map();
  get("preview-data").textContent = JSON.stringify(data);
  vm.runInNewContext(script, {document});
}
const bounds = [25, 12, 26, 13];
openPreview({...preview, basemap: {bounds, source_crs: "OGC:CRS84", tile_size: 256,
  levels: [{width: 256, height: 256}]}});

assert.equal(get("map-status").textContent, "2 of 4 time points mapped");
assert.equal(get("previous").disabled, true);
assert.equal(get("timeline").max, "3");
assert.equal(get("seconds").textContent, "00:00:01.000");
assert.match(get("heading").attributes.transform, /rotate\(90\)$/);
assert.match(get("camera-direction").attributes.transform, /rotate\(-12\)$/);
assert.equal(get("gimbal_yaw").textContent, "-12°");
assert.equal(get("gimbal_roll").textContent, "-90°");
assert.equal(get("latitude").textContent, "12.5°");
assert.equal(get("longitude").textContent, "25.5°");
assert.equal(get("camera-heading").textContent, "348° · Experimental");
assert.equal(images[0].src, "/frames/0.jpg");
assert.equal(get("warnings").children[1].textContent, "</script><img src=x>");
assert.match(get("reversal-summary").textContent, /before the interval/);
assert.equal((get("route").children[0].attributes.d.match(/M/g) || []).length, 2);
const [building, multi] = get("objects").children;
assert.equal(building.attributes["fill-rule"], "evenodd");
assert.equal((building.attributes.d.match(/M/g) || []).length, 2);
building.fire("click");
assert.equal(building.attributes["aria-pressed"], "true");
assert.equal(get("object-status").textContent, "</script><Roof>");
multi.fire("keydown", {key: " ", preventDefault() {}});
assert.equal(building.attributes["aria-pressed"], "false");
assert.equal(multi.attributes["aria-pressed"], "true");
assert.equal(get("object-status").textContent, "B-2");
assert.match(get("object-id").textContent, /^GIS ID [a-f0-9]{64}$/);
assert.match(get("object-source-id").textContent, /Source .*Feature.id B-2/);

get("next").fire("click");
assert.equal(get("position").textContent, "Point 2 of 4");
assert.equal(get("heading").attributes.hidden, true);
assert.equal(get("camera-direction").attributes.hidden, true);
assert.equal(get("aircraft_yaw").textContent, "Unavailable");
assert.match(get("selection-status").textContent, /GPS unavailable/);
images[0].fire("load");
assert.equal(get("frame-image").children.length, 0);
assert.equal(images[1].src, "/frames/1.jpg");
images[1].fire("load");
assert.equal(get("frame-image").children[0], images[1]);

get("timeline").value = "3";
get("timeline").fire("input");
assert.equal(get("next").disabled, true);
assert.equal(get("position").textContent, "Point 4 of 4");
assert.equal(images[2].src, "/frames/3.jpg");
assert.equal(get("frame-image").children.length, 0);
images[2].fire("error");
assert.match(get("frame-status").textContent, /Frame unavailable/);

const marker = get("markers").children[1];
marker.fire("click");
assert.equal(marker.attributes["aria-pressed"], "true");
assert.equal(get("seconds").textContent, "00:00:03.250");
assert.equal(get("timeline").value, "2");
assert.equal(get("heading").attributes.hidden, false);
assert.equal(images[3].src, "/frames/2.jpg");
images[3].fire("load");
assert.equal(get("frame-image").children[0], images[3]);
get("markers").children[0].fire("keydown", {key: "Enter", preventDefault() {}});
assert.equal(get("position").textContent, "Point 1 of 4");
get("zoom-in").fire("click");
assert.notEqual(get("map").attributes.viewBox, "0 0 1000 650");
get("fit").fire("click");
assert.equal(get("map").attributes.viewBox, "0 0 1000 650");
const map = get("map");
map.getScreenCTM = () => ({a: 2, inverse: () => ({})});
get("map-world").getScreenCTM = map.getScreenCTM;
map.createSVGPoint = () => ({matrixTransform() { return this; }});
map.setPointerCapture = () => {};
let prevented = false;
map.fire("wheel", {clientX: 650, clientY: 400, deltaY: -100, preventDefault() { prevented = true; }});
assert.equal(prevented, true);
assert.deepEqual(map.attributes.viewBox.split(" ").map(Number), [130, 80, 800, 520]);
map.fire("pointerdown", {pointerId: 1, button: 0, clientX: 200, clientY: 200, target: multi});
map.fire("pointermove", {pointerId: 1, clientX: 220, clientY: 210});
map.fire("pointerup", {pointerId: 1});
assert.deepEqual(map.attributes.viewBox.split(" ").map(Number), [120, 75, 800, 520]);
assert.equal(get("longitude").textContent, "25.5°");
get("fit-flight").fire("click");
assert.ok(Number(map.attributes.viewBox.split(" ")[2]) < 800);
get("fit-building").fire("click");
assert.ok(Number(map.attributes.viewBox.split(" ")[2]) < 50);
const visibleMulti = get("objects").children.find((shape) => shape.attributes["aria-label"] === "B-2");
assert.equal(visibleMulti.attributes["aria-pressed"], "true");
get("objects").children.find((shape) => shape.attributes["aria-label"].includes("Roof")).fire("click", {detail: 0});
assert.equal(get("object-status").textContent, "</script><Roof>");
for (let step = 0; step < 100 && !get("zoom-in").disabled; step++) get("zoom-in").fire("click");
assert.equal(get("zoom-in").disabled, true);
assert.ok(Number(map.attributes.viewBox.split(" ")[2]) < 1);
get("fit").fire("click");
assert.equal(map.attributes.viewBox, "0 0 1000 650");

const [raster] = get("basemap").children;
assert.equal(raster.attributes.href, "/basemap/0/0/0.png");
assert.equal(get("show-basemap").disabled, false);
assert.match(get("basemap-status").textContent, /Local orthophoto/);
for (const checked of [false, true]) {
  get("show-basemap").checked = checked;
  get("show-basemap").fire("change");
  assert.equal(get("basemap").attributes.visibility, checked ? "visible" : "hidden");
}

for (const [control, layer] of [["show-buildings", "objects"], ["show-flight", "route"], ["show-camera", "camera-direction"]]) {
  get(control).checked = false;
  get(control).fire("change");
  assert.equal(get(layer).attributes.hidden, true);
}
assert.equal(get("markers").children.length, 2);
get("map-reset").fire("click");
assert.equal(map.attributes.viewBox, "0 0 1000 650");
assert.equal(get("camera-direction").attributes.hidden, false);

const many = Array.from({length: 6000}, (_, index) => {
  const x = 25.65 + (index % 100) * 0.002;
  const y = 12.65 + Math.floor(index / 100) * 0.002;
  return {id: String(index), label: "Building " + index,
    polygons: [[[[x, y], [x + .001, y], [x + .001, y + .001], [x, y]]]]};
});
openPreview({...preview, objects: [...preview.objects, ...many], basemap: null});
assert.match(get("basemap-status").textContent, /Orthophoto unavailable.*--basemap/);
assert.equal(get("show-basemap").disabled, true);
assert.equal(get("objects").children.length, 6002);
get("objects").children.find((shape) => shape.attributes["aria-label"] === "B-2").fire("click");
get("fit-building").fire("click");
assert.equal(get("objects").children.length, 2);

const levels = [128, 256, 512, 1024, 2048, 4096, 8192, 16384].map((size) => ({width: size, height: size}));
openPreview({...preview, basemap: {bounds, levels, tile_size: 256, source_crs: "EPSG:32634"}});
const overview = get("basemap").children;
assert.ok(overview.length > 0 && overview.length <= 16);
assert.match(overview[0].attributes.href, /^\/basemap\/[0-6]\//);
get("objects").children[0].fire("click");
get("fit-building").fire("click");
const detail = get("basemap").children;
assert.ok(detail.length > 0 && detail.length <= 36);
assert.match(detail[0].attributes.href, /^\/basemap\/7\//);
get("show-basemap").checked = false;
get("show-basemap").fire("change");
assert.equal(get("basemap").children.length, 0);

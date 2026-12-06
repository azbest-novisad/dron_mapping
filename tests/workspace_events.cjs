const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  events = {};
  clientWidth = 400;
  clientHeight = 200;
  addEventListener(name, handler) { this.events[name] = handler; }
  fire(name, data = {}) {
    if (name === "click" && this.disabled) return;
    return this.events[name](data);
  }
  setAttribute() {}
  replaceChildren() {}
  add() {}
  setPointerCapture() {}
  getBoundingClientRect() { return {left: 10, top: 20}; }
  getContext() { return new Proxy({}, {get: () => () => {}}); }
}

const elements = new Map();
function get(name) {
  if (!elements.has(name)) elements.set(name, new Element());
  return elements.get(name);
}
const click = (name) => get(name).fire("click");
const canvas = get("annotation-canvas");
const pointer = (name, x, y) => canvas.fire(name, {
  clientX: x + 10, clientY: y + 20, button: 0, pointerId: 1, preventDefault() {},
});
let database = {revision: 0, annotations: []};
let frameNeeded = false;
let failSave = false;
const context = vm.createContext({
  document: {getElementById: get}, window: new Element(),
  ResizeObserver: class { observe() {} }, Option: class {},
  crypto: require("node:crypto").webcrypto,
  AbortController, setTimeout, clearTimeout,
  fetch: async (url, options) => {
    if (url === "/frames/0.jpg") {
      frameNeeded = false;
      return {ok: true, blob: async () => {}};
    }
    assert.equal(url, "/annotations/0");
    if (options?.method === "POST") {
      assert.equal(options.headers["X-Workspace-Frame"], "recording/1000");
      if (frameNeeded) return {status: 400, json: async () => ({error: "Load the frame before saving"})};
      if (failSave) return {status: 500, json: async () => ({error: "Local annotation storage is unavailable."})};
      const {revision, annotations} = JSON.parse(options.body);
      assert.equal(revision, database.revision);
      database = {revision: revision + 1, annotations};
    }
    return {ok: true, json: async () => database};
  },
});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), context);
const editor = context.createAnnotationEditor([{id: "building", label: "Building"}], "recording", [1000]);
const tick = () => new Promise(setImmediate);

async function test() {
  const view = {x: -8, y: 33, scale: 0.5};
  const anchor = [100, 50];
  assert.equal(JSON.stringify(context.photoPixel(view, anchor)),
    JSON.stringify(context.photoPixel(context.photoZoom(view, anchor, 3), anchor)));
  const expected = [[33, 20], [180, 33], [367, 180], [20, 367]];
  for (let turn = 0; turn < 4; turn++) {
    const matrix = context.photoRotation(turn, 400, 200);
    const original = [33, 20];
    const pixel = context.photoScreen({x: 0, y: 0, scale: 1}, matrix, original);
    assert.deepEqual(Array.from(pixel), expected[turn]);
    const screen = context.photoScreen(view, matrix, original);
    assert.deepEqual(Array.from(context.photoOriginal(view, matrix, screen)), original);
    assert.deepEqual(Array.from(context.photoOriginal(context.photoZoom(view, screen, 3), matrix, screen)), original);
  }
  editor.open(0, {naturalWidth: 400, naturalHeight: 200});
  await tick();
  click("photo-rotate-right");
  click("photo-pan");
  pointer("pointerdown", 0, 0);
  pointer("pointermove", 20, 20);
  pointer("pointerup", 20, 20);
  click("photo-reset");
  click("roof-new");
  pointer("pointerdown", 10, 10);
  canvas.fire("wheel", {clientX: 20, clientY: 30, deltaY: -1, preventDefault() {}});
  pointer("pointerdown", 34, 10);
  pointer("pointerdown", 34, 34);
  click("roof-undo");
  assert.equal(get("roof-save").disabled, true);
  assert.equal(editor.leave(), false);
  click("roof-redo");
  click("roof-save");
  click("roof-save");
  await tick();
  assert.equal(database.revision, 1);
  assert.deepEqual(database.annotations[0].polygon, [[10, 10], [30, 10], [30, 30]]);
  assert.equal(database.annotations[0].material, "visually_suspected_fibre_cement");
  assert.equal(get("roof-link").textContent, "No GIS link");
  click("photo-actual");
  click("photo-rotate-right");
  click("photo-pan");
  pointer("pointerdown", 0, 0);
  pointer("pointermove", 0, 130);
  pointer("pointerup", 0, 130);
  click("photo-pan");
  canvas.fire("wheel", {clientX: 300, clientY: 60, deltaY: -1, preventDefault() {}});
  click("roof-edit");
  pointer("pointerdown", 290, 40);
  pointer("pointermove", 296, 34);
  pointer("pointerup", 296, 34);
  click("roof-undo");
  click("roof-redo");
  editor.chooseObject({id: "building", label: "Building"});
  assert.match(get("roof-link").textContent, /Selected GIS object \(not yet linked\).*Building/);
  click("roof-propose");
  frameNeeded = true;
  click("roof-save");
  await tick();
  assert.ok(database.annotations[0].polygon[0].every((value) => Math.abs(value - 5) < 1e-9));
  assert.equal(database.annotations[0].link_status, "proposed");
  assert.equal(editor.leave(), true);
  editor.open(0, {naturalWidth: 400, naturalHeight: 200});
  await tick();
  assert.equal(get("roof-link").textContent, "Suggested candidate (not confirmed) · Building · building");
  click("roof-delete");
  failSave = true;
  assert.equal(await editor.leave(), false);
  assert.match(get("annotation-status").textContent, /Save failed/);
  assert.equal(database.annotations.length, 1);
  failSave = false;
  assert.equal(await editor.leave(), true);
  assert.deepEqual(database.annotations, []);
}

test().catch((error) => { console.error(error); process.exitCode = 1; });

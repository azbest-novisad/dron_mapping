const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const fs = require("node:fs/promises");
const path = require("node:path");

const [chrome, profile, url, withoutObjects] = process.argv.slice(2);
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function until(check) {
  for (let attempt = 0; attempt < 100; attempt++) {
    const result = await check();
    if (result) return result;
    await delay(50);
  }
  throw new Error("Timed out: " + check);
}

async function test() {
  const browser = spawn(chrome, ["--headless=new", "--remote-debugging-port=0",
    "--disable-background-networking", "--no-first-run", "--no-default-browser-check",
    "--user-data-dir=" + profile, "about:blank"], {stdio: "ignore", windowsHide: true});
  let socket;
  try {
    const port = await until(async () => {
      try {
        const value = (await fs.readFile(path.join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0];
        return /^\d+$/.test(value) ? value : null;
      } catch (error) {
        if (!["ENOENT", "EBUSY"].includes(error.code)) throw error;
      }
    });
    const tabs = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json();
    socket = new WebSocket(tabs.find(({type}) => type === "page").webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      socket.addEventListener("open", resolve, {once: true});
      socket.addEventListener("error", reject, {once: true});
    });
    let identifier = 0;
    const requests = new Map();
    socket.addEventListener("message", ({data}) => {
      const response = JSON.parse(data);
      requests.get(response.id)?.(response);
      requests.delete(response.id);
    });
    function send(method, params = {}) {
      const id = ++identifier;
      return new Promise((resolve, reject) => {
        requests.set(id, ({result, error}) => error ? reject(new Error(error.message)) : resolve(result));
        socket.send(JSON.stringify({id, method, params}));
      });
    }
    async function evaluate(expression) {
      const {result, exceptionDetails} = await send("Runtime.evaluate", {
        expression, returnByValue: true, awaitPromise: true,
      });
      if (exceptionDetails) throw new Error(result.description);
      return result.value;
    }
    const get = (id) => "document.getElementById(" + JSON.stringify(id) + ")";
    const click = (id) => evaluate(get(id) + ".click()");
    const mouse = (type, [x, y], options = {}) => send("Input.dispatchMouseEvent", {type, x, y, ...options});
    async function mouseClick(position) {
      await mouse("mousePressed", position, {button: "left", buttons: 1, clickCount: 1});
      await mouse("mouseReleased", position, {button: "left", buttons: 0, clickCount: 1});
    }
    async function clickControl(id) {
      const position = await evaluate(`(() => {
        const target = ${get(id)};
        target.scrollIntoView({block: 'nearest'});
        const rect = target.getBoundingClientRect();
        return [rect.x + rect.width / 2, rect.y + rect.height / 2];
      })()`);
      await mouseClick(position);
    }
    const status = (message) => until(() => evaluate(
      get("annotation-status") + "?.textContent === " + JSON.stringify(message)));
    const viewport = (width, height) => send("Emulation.setDeviceMetricsOverride", {
      width, height, deviceScaleFactor: 1, mobile: false,
    });
    const readRecord = () => evaluate("fetch('/annotations/0').then(r => r.json()).then(r => r.annotations[0])");
    const layout = () => evaluate(`(() => {
      const rect = (selector) => document.querySelector(selector).getBoundingClientRect().toJSON();
      return {photo: rect('.video-frame'), map: rect('.map-panel'), timeline: rect('.timeline'),
        list: rect('#annotation-list'), canvas: rect('#annotation-canvas'), viewport: innerHeight,
        technicalOpen: document.querySelector('details').open, overflow: document.documentElement.scrollWidth > innerWidth};
    })()`);
    await viewport(1920, 1080);
    await send("Page.navigate", {url});
    await status("Saved annotations loaded.");
    await until(() => evaluate(get("basemap-status") + ".textContent.includes('OGC:CRS84')"));
    assert.equal(await evaluate(get("photo-rotation") + ".textContent"), "270°");
    assert.deepEqual(await evaluate(`Array.from(document.querySelectorAll('button'), b => b.textContent.trim())
      .filter(label => /^(save(?: annotations)?|close polygon)$/i.test(label))`), ["Save"]);
    for (const [width, height] of [[1920, 1080], [2560, 1440]]) {
      await viewport(width, height);
      const {photo, map, timeline, list, canvas, viewport: actual, technicalOpen, overflow} = await layout();
      assert.equal(actual, height);
      assert.equal(photo.top, map.top);
      assert.ok(Math.abs(photo.width / (photo.width + map.width) - 0.6) < 0.02);
      assert.ok(timeline.top >= photo.bottom && list.top >= map.bottom);
      assert.ok(canvas.height > 0 && canvas.height <= height * 0.5);
      assert.equal(technicalOpen, false);
      assert.equal(overflow, false);
    }
    const mapView = () => evaluate(`(() => {
      const {x, y, width, height} = document.querySelector("#map").viewBox.baseVal;
      return [x, y, width, height];
    })()`);
    const buildingPosition = () => evaluate(`(() => {
      const building = document.querySelector(".object");
      const box = building.getBBox();
      const point = new DOMPoint(box.x + box.width * 0.75, box.y + box.height * 0.75)
        .matrixTransform(building.getScreenCTM());
      return [point.x, point.y];
    })()`);
    await until(() => evaluate(`performance.getEntriesByType("resource")
      .some(entry => entry.name.includes("/basemap/") && entry.decodedBodySize > 0)`));
    assert.equal(await evaluate(`document.querySelector("#basemap").nextElementSibling.id`), "objects");
    const alignment = await evaluate(`(() => {
      const raster = document.querySelector("#basemap").getBBox();
      const building = document.querySelector(".object").getBBox();
      return [(building.x - raster.x) / raster.width, (building.y - raster.y) / raster.height,
        building.width / raster.width, building.height / raster.height];
    })()`);
    assert.ok(alignment.every((value, index) => Math.abs(value - [1/12, 1/12, 5/6, 5/6][index]) < 0.001));
    await click("show-basemap");
    assert.equal(await evaluate(get("basemap") + ".childElementCount"), 0);
    await click("show-basemap");
    assert.ok(await evaluate(get("basemap") + ".childElementCount > 0"));
    const mapAnchor = (await buildingPosition()).map(Math.round);
    const anchorInMap = await evaluate(`(() => {
      const point = new DOMPoint(...${JSON.stringify(mapAnchor)})
        .matrixTransform(document.querySelector("#map").getScreenCTM().inverse());
      return [point.x, point.y];
    })()`);
    for (let i = 0; i < 8; i++) {
      await mouse("mouseWheel", mapAnchor, {deltaX: 0, deltaY: -80});
    }
    assert.ok((await mapView())[2] < 200);
    const anchorAfterZoom = await evaluate(`(() => {
      const point = new DOMPoint(...${JSON.stringify(anchorInMap)})
        .matrixTransform(document.querySelector("#map").getScreenCTM());
      return [point.x, point.y];
    })()`);
    assert.ok(Math.hypot(anchorAfterZoom[0] - mapAnchor[0], anchorAfterZoom[1] - mapAnchor[1]) < 1);
    const afterZoom = (await buildingPosition()).map(Math.round);
    const afterPan = [afterZoom[0] + 24, afterZoom[1] + 18];
    await mouse("mousePressed", afterZoom, {button: "left", buttons: 1, clickCount: 1});
    await mouse("mouseMoved", afterPan, {button: "left", buttons: 1});
    await mouse("mouseReleased", afterPan, {button: "left", buttons: 0, clickCount: 1});
    assert.equal(await evaluate(get("fit-building") + ".disabled"), true);
    const pannedBuilding = await buildingPosition();
    assert.ok(Math.hypot(pannedBuilding[0] - afterPan[0], pannedBuilding[1] - afterPan[1]) < 2);
    await mouseClick(pannedBuilding);
    assert.equal(await evaluate(get("object-source-id") + ".textContent"), "Feature.id building");
    assert.equal(await evaluate(`document.querySelector(".object").getAttribute("aria-pressed")`), "true");
    await click("fit-building");
    await click("fit-flight");
    assert.ok((await mapView())[2] < 900);
    await click("show-buildings");
    assert.equal(await evaluate(get("objects") + ".hasAttribute('hidden')"), true);
    await click("map-reset");
    assert.deepEqual(await mapView(), [0, 0, 1000, 650]);
    assert.equal(await evaluate(get("objects") + ".hasAttribute('hidden')"), false);
    await click("photo-actual");
    await clickControl("photo-pan");
    await clickControl("roof-new");
    const photoPosition = (x, y, turn, fitPhoto) => evaluate(`(() => {
        const canvas = ${get("annotation-canvas")};
        const rect = canvas.getBoundingClientRect();
        const [width, height] = ${turn} % 2 ? [64, 1440] : [1440, 64];
        const [x, y] = [[${x}, ${y}], [64 - ${y}, ${x}], [1440 - ${x}, 64 - ${y}], [${y}, 1440 - ${x}]][${turn}];
        const scale = ${fitPhoto} ? Math.min(canvas.clientWidth / width, canvas.clientHeight / height) : 1;
        return [rect.left + (canvas.clientWidth - width * scale) / 2 + x * scale,
          rect.top + (canvas.clientHeight - height * scale) / 2 + y * scale];
      })()`);
    const plot = async (...args) => mouseClick(await photoPosition(...args));
    for (const [x, y] of [[500, 10], [550, 10], [550, 40], [500, 10]]) await plot(x, y, 3, false);
    assert.equal(await evaluate(get("roof-save") + ".disabled"), false,
      "New outline must accept vertices even if the operator was using Pan");
    await clickControl("roof-save");
    await status("Save failed. Vertices must be distinct");
    assert.equal(await readRecord(), undefined);
    await click("roof-undo");
    await clickControl("roof-save");
    await status("Annotations saved.");
    const before = await readRecord();
    const revision = () => evaluate("fetch('/annotations/0').then(r => r.json()).then(r => r.revision)");
    assert.equal(await revision(), 1);
    assert.deepEqual(before.polygon, [[500, 10], [550, 10], [550, 40]]);
    await evaluate(`(() => {
      const control = ${get("panel-width")};
      control.value = 70;
      control.dispatchEvent(new Event('input'));
    })()`);
    const resized = await layout();
    assert.ok(resized.photo.width / (resized.photo.width + resized.map.width) > 0.68);
    await viewport(1920, 1080);
    await until(() => evaluate(`(() => {
      const canvas = ${get("annotation-canvas")};
      const x = (canvas.clientWidth - 64) / 2 + 10;
      const y = (canvas.clientHeight - 1440) / 2 + 890;
      if (x < 0) return false;
      const [red, green, blue] = canvas.getContext('2d').getImageData(x, y, 1, 1).data;
      return red === 255 && green === 221 && blue === 115;
    })()`));
    assert.deepEqual((await readRecord()).polygon, before.polygon);
    await click("photo-fit");
    for (const turn of [3, 0, 1, 2]) {
      assert.equal(await evaluate(get("photo-rotation") + ".textContent"), turn * 90 + "°");
      await evaluate(get("roof-select") + ".value = ''; " +
        get("roof-select") + ".dispatchEvent(new Event('change'))");
      await plot(535, 18, turn, true);
      assert.equal(await evaluate(get("roof-select") + ".value"), before.id);
      await click("photo-rotate-right");
    }
    await evaluate("document.querySelector('.object').dispatchEvent(new MouseEvent('click'))");
    assert.match(await evaluate(get("object-id") + ".textContent"), /^GIS ID [a-f0-9]{64}$/);
    assert.equal(await evaluate("document.querySelector('.object').getAttribute('aria-pressed')"), "true");
    await click("roof-confirm");
    assert.equal(await evaluate("document.querySelector('.object').classList.contains('linked')"), true);
    await click("roof-save");
    await status("Annotations saved.");
    const linked = await readRecord();
    assert.equal(linked.link_status, "confirmed");
    const edit = (field, value) => evaluate(`(() => {
      const element = ${get("roof-" + field)};
      element.value = ${JSON.stringify(value)};
      element.dispatchEvent(new Event('change'));
    })()`);
    await edit("material", "other");
    await click("next");
    await status("Save failed. Local annotation storage is unavailable.");
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:01.000");
    assert.deepEqual(await readRecord(), linked);
    await edit("material", "visually_suspected_fibre_cement");
    await click("photo-rotate-reset");
    await evaluate(`(() => {
      const fetchFromServer = window.fetch;
      window.fetch = async (url, options) => {
        if (url === '/annotations/0' && options?.method === 'POST') {
          window.fetch = fetchFromServer;
          await new Promise(resolve => { window.releaseSave = resolve; });
        }
        return fetchFromServer(url, options);
      };
    })()`);
    await evaluate(get("next") + ".click(); " + get("next") + ".click()");
    await status("Saving annotations…");
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:01.000");
    assert.equal(await revision(), 2);
    await evaluate("window.releaseSave()");
    await status("Saved annotations loaded.");
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:02.000");
    assert.equal(await revision(), 3);
    assert.equal(await evaluate(get("photo-rotation") + ".textContent"), "270°");
    assert.equal((await readRecord()).material, "visually_suspected_fibre_cement");
    await click("roof-new");
    await click("previous");
    assert.match(await evaluate(get("annotation-status") + ".textContent"), /Add at least three vertices/);
    const anchor = await photoPosition(720, 32, 3, true);
    await mouse("mouseWheel", anchor, {deltaX: 0, deltaY: -80});
    const shifted = [anchor[0] + 24, anchor[1] + 16];
    await mouse("mousePressed", anchor, {button: "left", buttons: 1, modifiers: 8, clickCount: 1});
    await mouse("mouseMoved", shifted, {button: "left", buttons: 1, modifiers: 8});
    await mouse("mouseReleased", shifted, {button: "left", buttons: 0, modifiers: 8, clickCount: 1});
    for (const [x, y] of [[500, 10], [600, 10], [600, 50]]) {
      const position = await photoPosition(x, y, 3, true);
      await mouseClick(position.map((value, i) => shifted[i] + 1.2 * (value - anchor[i])));
    }
    assert.equal(await evaluate(get("roof-save") + ".disabled"), false);
    await evaluate("window.confirm = () => false");
    await click("previous");
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:02.000");
    await evaluate("window.confirm = () => true");
    await click("previous");
    await status("Saved annotations loaded.");
    assert.equal(await evaluate("fetch('/annotations/1').then(r => r.json()).then(r => r.revision)"), 1);
    assert.equal(await evaluate(get("roof-select") + ".value"), before.id);
    await edit("review", "submitted");
    await evaluate(`(() => {
      const timeline = ${get("timeline")};
      timeline.value = 1;
      timeline.dispatchEvent(new Event('input'));
    })()`);
    await status("Saved annotations loaded.");
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:02.000");
    assert.equal((await readRecord()).review_status, "submitted");
    await edit("review", "needs_changes");
    await evaluate("document.querySelector('.marker').dispatchEvent(new MouseEvent('click'))");
    await status("Saved annotations loaded.");
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:01.000");
    assert.equal(await evaluate("fetch('/annotations/1').then(r => r.json()).then(r => r.annotations[0].review_status)"),
      "needs_changes");
    const saved = await readRecord();
    await click("roof-reload");
    await status("Saved annotations loaded.");
    assert.deepEqual(await readRecord(), saved);
    assert.deepEqual(saved.polygon, before.polygon);
    const originalPage = await evaluate("performance.timeOrigin");
    await send("Page.reload");
    await until(() => evaluate("performance.timeOrigin !== " + originalPage));
    await status("Saved annotations loaded.");
    assert.equal(await evaluate(get("photo-rotation") + ".textContent"), "270°");
    assert.equal(await evaluate(get("roof-select") + ".value"), before.id);
    assert.deepEqual(await readRecord(), saved);
    const [screenX, screenY] = await photoPosition(...saved.polygon[0], 3, true);
    assert.deepEqual(await evaluate(`(() => {
      const canvas = ${get("annotation-canvas")};
      const rect = canvas.getBoundingClientRect();
      return Array.from(canvas.getContext('2d').getImageData(${screenX} - rect.left, ${screenY} - rect.top, 1, 1).data);
    })()`), [255, 221, 115, 255]);
    await viewport(390, 844);
    const mobile = await layout();
    assert.ok(mobile.map.top >= mobile.photo.bottom && mobile.timeline.top >= mobile.map.bottom);
    assert.equal(mobile.overflow, false);
    await send("Page.navigate", {url: withoutObjects});
    await until(() => evaluate(get("object-status") + "?.textContent.includes('GIS linking is unavailable')"));
    await status("Saved annotations loaded.");
    assert.match(await evaluate(get("basemap-status") + ".textContent"), /No local basemap/);
    assert.equal(await evaluate(get("roof-confirm") + ".disabled"), true);
    assert.equal(await evaluate(get("roof-new") + ".disabled"), false);
  } finally {
    socket?.close();
    browser.kill();
  }
}

test().catch((error) => { console.error(error); process.exitCode = 1; });

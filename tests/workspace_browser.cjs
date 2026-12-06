const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const fs = require("node:fs/promises");
const path = require("node:path");

const [chrome, profile, url, withoutObjects, kml, kmz] = process.argv.slice(2);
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
    "--disable-background-networking", "--disable-gpu", "--disable-software-rasterizer", "--renderer-process-limit=2",
    "--no-first-run", "--no-default-browser-check",
    "--enable-logging=stderr", "--user-data-dir=" + profile, "about:blank"],
  {stdio: ["ignore", "ignore", "pipe"], windowsHide: true});
  let browserLog = "";
  browser.stderr.on("data", (chunk) => { browserLog = (browserLog + chunk).slice(-4000); });
  let socket;
  let lastCommand = "Launch Chromium";
  const watchdog = setTimeout(() => {
    browser.kill();
    throw new Error("Browser test timed out during " + lastCommand);
  }, 55000);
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
    socket.addEventListener("close", () => {
      for (const request of requests.values()) request({error: {message: "DevTools connection closed"}});
      requests.clear();
    });
    function send(method, params = {}) {
      lastCommand = params.expression?.slice(0, 160) ?? method;
      const id = ++identifier;
      return new Promise((resolve, reject) => {
        requests.set(id, ({result, error}) => error ? reject(new Error(method + ": " + error.message)) : resolve(result));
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
    async function verifyRestart() {
      await viewport(1440, 900);
      await send("Page.navigate", {url});
      await until(() => evaluate(get("mapped-object") + "?.options.length > 1"));
      const sections = await evaluate(`fetch('/mapped-roofs').then(response => response.json()).then(objects =>
        objects.find(object => object.sections.some(roof => roof.label === 'Synthetic roof')).sections)`);
      assert.deepEqual(sections.map(roof => [roof.label, roof.frame_count]), [
        ["Separate roof", 1], ["Synthetic roof", 2],
      ]);
      assert.equal(sections[0].frames[0].time_ms, 2000);
      assert.deepEqual(sections[1].frames.map(frame => frame.time_ms), [1000, 2000]);
      await evaluate(`(() => {
        const object = ${get("mapped-object")};
        object.value = [...object.options].find(option => option.textContent.includes('2 sections')).value;
        object.dispatchEvent(new Event('change'));
        const roof = ${get("mapped-section")};
        roof.value = ${JSON.stringify(sections[1].id)};
        roof.dispatchEvent(new Event('change'));
      })()`);
      assert.match(await evaluate(get("mapped-section-summary") + ".textContent"), /2 distinct frames/);
      assert.equal(await evaluate("document.querySelectorAll('#mapped-frames li').length"), 2);
      await status("Saved annotations loaded.");
      const readState = () => evaluate("fetch('/gis-state').then(response => response.json())");
      const original = await readState();
      const northAngle = () => evaluate(get("camera-north-arrow") + ".transform.baseVal.getItem(0).angle");
      const turn = () => evaluate(get("map-world") + ".transform.baseVal.getItem(0).angle");
      assert.equal(await turn(), 0);
      assert.equal(await northAngle(), 315);
      for (const expected of [45, 135, 225, 315]) {
        await click("photo-rotate-right");
        assert.ok(Math.abs(await northAngle() - expected) < 0.001);
      }
      const selectTime = async (index) => {
        await evaluate(`(() => {
          const timeline = ${get("timeline")};
          timeline.value = ${index};
          timeline.dispatchEvent(new Event("input"));
        })()`);
        await status("Saved annotations loaded.");
      };
      await evaluate("window.confirm = () => false");
      await click("align-camera");
      assert.equal(await turn(), 0);
      await evaluate("window.confirm = () => true");
      const insideBuilding = () => evaluate(`(() => {
        const shape = document.querySelector('.object:not(.local-object):not(.imported-object)');
        const box = shape.getBBox();
        const pixel = new DOMPoint(box.x + box.width * .75, box.y + box.height * .75)
          .matrixTransform(shape.getScreenCTM());
        return [pixel.x, pixel.y];
      })()`);
      for (const [index, expected] of [[0, 45], [1, 90], [2, 180], [3, 270]]) {
        await selectTime(index);
        await click("north-up");
        await click("fit");
        await mouseClick(await insideBuilding());
        const source = await evaluate(get("object-id") + ".textContent");
        assert.notEqual(source, "");
        await click("align-camera");
        assert.equal(((await turn() % 360) + 360) % 360, expected);
        assert.equal(await evaluate(get("object-id") + ".textContent"), source);
        await click("fit-building");
        await click("gis-select");
        assert.equal(await evaluate(get("object-id") + ".textContent"), "");
        await mouseClick(await insideBuilding());
        assert.equal(await evaluate(get("object-id") + ".textContent"), source);
        await click("fit");
        assert.deepEqual(await evaluate(`(() => {
          const world = ${get("map-world")};
          const badge = document.querySelector(".gis-map-badge");
          const matrix = badge.getScreenCTM();
          return ['#basemap image', '#route path', '#markers .marker', '#objects .local-object',
            '#objects .imported-object', '#objects .object:not(.local-object):not(.imported-object)']
            .filter(selector => !world.querySelector(selector))
            .concat(Math.abs(matrix.b) < 1e-5 && matrix.a > 0 ? [] : ['upright badge']);
        })()`), []);
      }
      const anchor = await insideBuilding();
      await mouse("mouseWheel", anchor, {deltaX: 0, deltaY: -100});
      const afterZoom = await insideBuilding();
      assert.ok(Math.hypot(anchor[0] - afterZoom[0], anchor[1] - afterZoom[1]) < 2);
      await mouse("mousePressed", afterZoom, {button: "left", buttons: 1, clickCount: 1});
      await mouse("mouseMoved", [afterZoom[0] + 20, afterZoom[1] - 15], {button: "left", buttons: 1});
      await mouse("mouseReleased", [afterZoom[0] + 20, afterZoom[1] - 15], {button: "left", clickCount: 1});
      const afterPan = await insideBuilding();
      assert.ok(Math.hypot(afterPan[0] - afterZoom[0] - 20, afterPan[1] - afterZoom[1] + 15) < 2);
      await click("gis-add");
      const [gx, gy] = await evaluate(`(() => {
        const matrix = ${get("map-world")}.getScreenCTM().inverse();
        const point = new DOMPoint(${afterPan[0]}, ${afterPan[1]}).matrixTransform(matrix);
        return [point.x, point.y];
      })()`);
      await mouseClick(afterPan);
      const vertex = await evaluate("document.querySelector('#gis-draft circle')?.getAttribute('cx')");
      const vertexY = await evaluate("document.querySelector('#gis-draft circle')?.getAttribute('cy')");
      assert.ok(Math.hypot(Number(vertex) - gx, Number(vertexY) - gy) < 3);
      assert.notEqual(vertex, null);
      const vertexPixel = await evaluate(`(() => {
        const circle = document.querySelector("#gis-draft circle");
        const point = new DOMPoint(circle.cx.baseVal.value, circle.cy.baseVal.value)
          .matrixTransform(circle.getScreenCTM());
        return [point.x, point.y];
      })()`);
      const moved = [vertexPixel[0] + 17, vertexPixel[1] + 12];
      await mouse("mousePressed", vertexPixel, {button: "left", buttons: 1, clickCount: 1});
      await mouse("mouseMoved", moved, {button: "left", buttons: 1});
      await mouse("mouseReleased", moved, {button: "left", clickCount: 1});
      const movedPixel = await evaluate(`(() => {
        const circle = document.querySelector("#gis-draft circle");
        const point = new DOMPoint(circle.cx.baseVal.value, circle.cy.baseVal.value)
          .matrixTransform(circle.getScreenCTM());
        return [point.x, point.y];
      })()`);
      assert.ok(Math.hypot(moved[0] - movedPixel[0], moved[1] - movedPixel[1]) < 2);
      await click("gis-cancel");
      await selectTime(4);
      assert.equal(await northAngle(), 271);
      await selectTime(5);
      assert.equal(await northAngle(), 270);
      await viewport(390, 844);
      assert.equal((await layout()).overflow, false);
      assert.equal(await evaluate(`['camera-compass', 'align-camera', 'north-up'].every(id => {
        const rect = document.getElementById(id).getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth && rect.width > 0;
      })`), true);
      await selectTime(6);
      assert.equal(await evaluate(get("align-camera") + ".disabled"), true);
      assert.equal(await evaluate(get("camera-compass-status") + ".textContent"), "North unavailable");
      await click("north-up");
      assert.equal(await turn(), 0);
      assert.deepEqual(await readState(), original);
    }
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
    function choose(id, value) {
      return evaluate(`(() => {
        const control = ${get(id)};
        control.value = ${JSON.stringify(value)};
        control.dispatchEvent(new Event("change"));
      })()`);
    }
    const layout = () => evaluate(`(() => {
      const rect = (selector) => document.querySelector(selector).getBoundingClientRect().toJSON();
      return {photo: rect('.video-frame'), map: rect('.map-panel'), timeline: rect('.timeline'),
        steps: rect('#frame-steps'), legend: rect('#roof-legend'), outline: rect('[aria-label="Outline editing"]'),
        list: rect('#annotation-list'), canvas: rect('#annotation-canvas'), viewport: innerHeight,
        technicalOpen: document.querySelector('details').open, overflow: document.documentElement.scrollWidth > innerWidth};
    })()`);
    if (withoutObjects === "--verify-restart") return await verifyRestart();
    await viewport(1920, 1080);
    await send("Page.navigate", {url});
    await status("Saved annotations loaded.");
    await until(() => evaluate(get("frame-audit-status") + ".textContent === 'No saved annotations at this point.'"));
    assert.equal(await evaluate(get("frame-audit-point") + ".textContent.trim()"), "· Point 1 of 2");
    await until(() => evaluate(get("basemap-status") + ".textContent.includes('OGC:CRS84')"));
    assert.equal(await evaluate(get("photo-rotation") + ".textContent"), "270°");
    assert.deepEqual(await evaluate(`Array.from(document.querySelectorAll('button:not(#gis-save)'), b => b.textContent.trim())
      .filter(label => /^(save(?: annotations)?|close polygon)$/i.test(label))`), ["Save"]);
    for (const [width, height] of [[1920, 1080], [2560, 1440]]) {
      await viewport(width, height);
      const {photo, map, timeline, steps, legend, outline, list, canvas,
        viewport: actual, technicalOpen, overflow} = await layout();
      assert.equal(actual, height);
      assert.equal(photo.top, map.top);
      assert.ok(Math.abs(photo.width / (photo.width + map.width) - 0.6) < 0.02);
      assert.ok(timeline.top >= photo.top && timeline.bottom <= canvas.top && list.top >= map.bottom);
      assert.ok(steps.right <= timeline.left && steps.top < timeline.bottom && steps.bottom > timeline.top);
      assert.ok(outline.top >= canvas.bottom && outline.top - canvas.bottom < 12);
      assert.ok(outline.bottom <= legend.top && legend.right <= map.left);
      assert.ok(canvas.height > 0 && canvas.height <= height * 0.5);
      assert.equal(await evaluate(`(() => {
        const buttons = [...document.querySelectorAll('.photo-toolbar button')].map(button => button.getBoundingClientRect());
        const canvas = ${get("annotation-canvas")}.getBoundingClientRect();
        return buttons.length === 7 && buttons[0].top === canvas.top &&
          buttons.every((box, index) => box.right < canvas.left && box.width === buttons[0].width &&
            (!index || box.top >= buttons[index - 1].bottom));
      })()`), true);
      assert.equal(technicalOpen, false);
      assert.equal(overflow, false);
    }
    await viewport(1366, 768);
    const gisActionsVisible = () => evaluate(`(() => {
      const ids = ['roof-propose', 'roof-confirm', 'roof-unlink', 'roof-reload'];
      return ids.every(id => {
        const button = document.getElementById(id);
        const box = button.getBoundingClientRect();
        return box.top >= 0 && box.bottom <= innerHeight &&
          document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === button;
      });
    })()`);
    await evaluate(`window.scrollTo(0, window.scrollY + ${get("roof-legend")}.getBoundingClientRect().top + 30)`);
    const desktopScroll = await layout();
    assert.ok(desktopScroll.outline.top >= -1 && desktopScroll.outline.top <= 1);
    assert.ok(desktopScroll.canvas.bottom < desktopScroll.outline.top);
    assert.ok(desktopScroll.outline.bottom <= desktopScroll.legend.top && desktopScroll.legend.right <= desktopScroll.map.left);
    assert.equal(await gisActionsVisible(), true);
    await evaluate("window.scrollTo(0, 0)");
    await viewport(1920, 1080);
    assert.equal(await evaluate(`document.querySelectorAll('.timeline.panel').length === 1 &&
      ${get("frame-steps")}.nextElementSibling.matches('.timeline.panel') &&
      document.querySelector('.timeline.panel').nextElementSibling.querySelector('#annotation-canvas') !== null &&
      document.querySelectorAll('#roof-legend').length === 1 &&
      document.querySelector('#annotation-editor > .annotation-view + .annotation-actions > [aria-label="Outline editing"]')
        .nextElementSibling === ${get("roof-legend")}`), true);
    assert.deepEqual(await evaluate(`[
      ${get("frame-title")}, ${get("map-title")}, document.querySelector('#roof-link-workflow h3'),
      ${get("mapped-roofs-title")}, document.querySelector('#annotation-audit > summary'),
    ].map(node => node.textContent.trim())`), [
      "Step 1: Video frame and annotation", "Step 2: GIS identification and link confirmation",
      "Step 3: Canonical inventory building", "Step 4: Roof section assignment", "Step 5: Recording audit",
    ]);
    assert.equal(await evaluate(`${get("gis-add")}.closest('.stage-gis') !== null
      && ${get("mapped-building")}.closest('.stage-inventory') !== null`), true);
    assert.equal(await evaluate(`['gis-add', 'roof-confirm', 'roof-link-operator', 'mapped-building',
      'mapped-object', 'mapped-section', 'mapped-create', 'mapped-link', 'open-annotation-audit'].every(id => {
      const tooltip = document.getElementById(document.getElementById(id).getAttribute('aria-describedby'));
      return tooltip?.matches('[role="tooltip"][lang="sr-Latn"]') && tooltip.textContent.trim();
    })`), true);
    const confirmHelp = await evaluate(`(() => {
      const target = ${get("roof-confirm")}.parentElement;
      target.focus();
      const shownOnFocus = getComputedStyle(document.getElementById('help-confirm')).visibility === 'visible';
      const box = target.getBoundingClientRect();
      target.blur();
      return {shownOnFocus, point: [box.x + box.width / 2, box.y + box.height / 2]};
    })()`);
    assert.equal(confirmHelp.shownOnFocus, true);
    await mouse("mouseMoved", confirmHelp.point);
    assert.equal(await evaluate("getComputedStyle(document.getElementById('help-confirm')).visibility"), "visible");
    await mouse("mouseMoved", [0, 0]);
    await evaluate("window.scrollTo(0, 0)");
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
    assert.match(await evaluate(get("object-source-id") + ".textContent"), /buildings.geojson.*Feature.id building/);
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
    assert.equal(await evaluate(get("frame-audit-unsaved") + ".hidden"), false);
    assert.equal(await evaluate(get("frame-audit-table") + ".hidden"), true);
    assert.equal(await evaluate(get("roof-material") + ".value"), "visually_suspected_fibre_cement");
    assert.equal(await evaluate(get("roof-material") + ".disabled"), false);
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
    assert.equal(before.material, "visually_suspected_fibre_cement");
    assert.equal(before.review_status, "draft");
    assert.equal(before.link_status, "unlinked");
    assert.match(await evaluate(get("roof-link") + ".textContent"), /^No GIS link/);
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
    assert.match(await evaluate(get("roof-link") + ".textContent"), /Selected GIS object \(not yet linked\)/);
    assert.equal((await readRecord()).gis_object_id, null);
    await choose("roof-select", "");
    assert.equal(await evaluate(get("roof-link") + ".textContent"), "No GIS link");
    assert.equal(await evaluate(get("roof-confirm") + ".disabled"), true);
    await choose("roof-select", before.id);
    await evaluate("document.querySelector('.object').dispatchEvent(new MouseEvent('click'))");
    await click("roof-propose");
    assert.match(await evaluate(get("roof-state-suggestion") + ".textContent"), /suggested.*pending save/);
    assert.equal(await evaluate(get("roof-state-confirmed") + ".textContent"), "GIS link unconfirmed");
    assert.match(await evaluate(get("roof-link") + ".textContent"), /^Suggested candidate \(not confirmed\)/);
    assert.match(await evaluate(get("roof-link") + ".textContent"), /pending save/);
    await click("roof-confirm");
    assert.equal(await evaluate(get("roof-state-confirmed") + ".textContent"), "GIS confirmation pending save");
    assert.equal(await evaluate("document.querySelector('.object').classList.contains('linked')"), false);
    await click("roof-save");
    await status("Annotations saved.");
    const linked = await readRecord();
    assert.equal(linked.link_status, "confirmed");
    assert.equal(await evaluate("document.querySelector('.object').classList.contains('linked')"), true);
    assert.match(await evaluate(get("roof-link") + ".textContent"), /^Linked GIS object/);
    assert.doesNotMatch(await evaluate(get("roof-link") + ".textContent"), /pending save|not yet linked/);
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
    await edit("material", "unknown");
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
    assert.equal((await readRecord()).material, "unknown");
    await click("roof-new");
    assert.equal(await evaluate(get("roof-material") + ".value"), "visually_suspected_fibre_cement");
    await edit("material", "unknown");
    assert.equal(await evaluate(get("roof-material") + ".value"), "unknown");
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
    assert.equal(await evaluate("fetch('/annotations/1').then(r => r.json()).then(r => r.annotations[0].material)"),
      "unknown");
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
    const drawStatus = (message) => until(() => evaluate(
      get("gis-message") + ".textContent === " + JSON.stringify(message)));
    const local = () => evaluate("fetch('/gis-objects').then(r => r.json()).then(r => r[0])");
    const screenPosition = (x, y) => evaluate(`(() => {
      const {x, y} = new DOMPoint(${x}, ${y}).matrixTransform(document.querySelector("#map").getScreenCTM());
      return [x, y];
    })()`);
    await evaluate(get("map") + ".scrollIntoView({block: 'nearest'})");
    await click("map-reset");
    await click("gis-add");
    await evaluate(get("gis-operator") + ".value = 'Test operator'");
    await evaluate(get("gis-quality") + ".value = 'orthophoto_traced'");
    const draftPoints = [[450, 300], [490, 300], [490, 345]];
    await mouseClick(await screenPosition(...draftPoints[0]));
    const draftAnchor = await screenPosition(470, 320);
    await mouse("mouseWheel", draftAnchor, {deltaX: 0, deltaY: -80});
    await mouse("mousePressed", draftAnchor, {button: "left", buttons: 1, clickCount: 1});
    const shiftedMap = [draftAnchor[0] + 25, draftAnchor[1] + 30];
    await mouse("mouseMoved", shiftedMap, {button: "left", buttons: 1});
    await mouse("mouseReleased", shiftedMap, {button: "left", buttons: 0, clickCount: 1});
    for (const point of draftPoints.slice(1)) await mouseClick(await screenPosition(...point));
    const vertexStart = await screenPosition(...draftPoints[0]);
    const vertexEnd = await screenPosition(440, 305);
    await mouse("mousePressed", vertexStart, {button: "left", buttons: 1, clickCount: 1});
    await mouse("mouseMoved", vertexEnd, {button: "left", buttons: 1});
    await mouse("mouseReleased", vertexEnd, {button: "left", buttons: 0, clickCount: 1});
    const vertices = () => evaluate(`Array.from(document.querySelectorAll("#gis-draft circle"),
       c => [Number(c.getAttribute("cx")), Number(c.getAttribute("cy"))])`);
    const checkVertices = async (first) => {
      const values = await vertices();
      assert.equal(values.length, 3);
      [first, ...draftPoints.slice(1)].forEach(([x, y], i) =>
        assert.ok(Math.hypot(values[i][0] - x, values[i][1] - y) < 2, JSON.stringify(values)));
    };
    await checkVertices([440, 305]);
    await click("gis-undo");
    await checkVertices(draftPoints[0]);
    await click("gis-redo");
    await checkVertices([440, 305]);
    await click("gis-save");
    await drawStatus("Local GIS object saved.");
    const firstLocal = await local();
    assert.match(firstLocal.id, /^local:[a-f0-9-]{36}$/);
    assert.match(await evaluate(get("object-id") + ".title"), /^GIS ID local:/);
    assert.equal(await evaluate(get("object-id") + ".textContent"), "GIS ID " + firstLocal.id);
    assert.equal(await evaluate(get("object-id") + ".scrollWidth > " + get("object-id") + ".clientWidth"), false);
    await click("gis-edit");
    await evaluate(get("gis-type") + ".value = 'garage'");
    await click("gis-cancel");
    assert.deepEqual(await local(), firstLocal);
    await click("gis-edit");
    await evaluate(get("gis-type") + ".value = 'garage'");
    await click("gis-save");
    await drawStatus("Local GIS object saved.");
    const edited = await local();
    assert.equal(edited.id, firstLocal.id);
    assert.equal(edited.revision, 2);
    assert.equal(edited.object_type, "garage");
    await evaluate("window.confirm = () => true");
    await click("roof-confirm");
    await click("roof-save");
    await status("Annotations saved.");
    assert.equal((await readRecord()).gis_object_id, edited.id);
    const gisPage = await evaluate("performance.timeOrigin");
    await send("Page.reload");
    await until(() => evaluate("performance.timeOrigin !== " + gisPage));
    await status("Saved annotations loaded.");
    assert.ok(await evaluate(get("gis-local") + ".options.length === 2"));
    assert.deepEqual(await local(), edited);
    assert.equal(await evaluate("document.querySelectorAll('.imported-point').length"), 1);
    await click("inventory-imported");
    assert.equal(await evaluate("document.querySelectorAll('.imported-point').length"), 0);
    await click("inventory-imported");
    await click("inventory-osm");
    assert.equal(await evaluate("document.querySelectorAll('#objects > path:not(.local-object)').length"), 0);
    await click("inventory-osm");
    await click("inventory-manual");
    assert.equal(await evaluate("document.querySelectorAll('.local-object').length"), 0);
    await click("inventory-manual");
    const earthId = await evaluate(get("inventory-record") + ".options[1].value");
    await evaluate(`(() => {
      const record = ${get("inventory-record")};
      record.value = ${JSON.stringify(earthId)};
      record.dispatchEvent(new Event("change"));
    })()`);
    await until(() => evaluate(get("inventory-candidates") + ".textContent.includes('Duplicate candidates')"));
    assert.match(await evaluate(get("inventory-provenance") + ".textContent"), /IMPORTED.*Point.*unreviewed/);
    await evaluate(get("inventory-details") + ".open = true");
    await evaluate(`Array.from(document.querySelectorAll('#inventory-candidates button'))
      .find(button => button.textContent.startsWith('OSM')).click()`);
    await until(() => evaluate("!" + get("inventory-save") + ".disabled"));
    await evaluate(get("inventory-operator") + ".value = 'Browser reviewer'");
    await click("inventory-save");
    await until(() => evaluate(get("inventory-related") + ".textContent.includes('Linked source geometries')"));
    await evaluate("document.querySelector('#inventory-related button').click()");
    assert.equal((await readRecord()).gis_object_id, edited.id);
    assert.match(await evaluate(get("roof-link") + ".textContent"), /^Linked GIS object.*Selected GIS object/);
    await evaluate("window.confirm = () => false");
    await click("roof-confirm");
    assert.equal(await evaluate(get("roof-save") + ".disabled"), true);
    await evaluate("window.confirm = () => true");
    await click("roof-confirm");
    await click("roof-save");
    await status("Annotations saved.");
    assert.equal((await readRecord()).gis_object_id, earthId);
    await until(() => evaluate("document.querySelector('.has-video.has-evidence')"));
    assert.match(await evaluate("Array.from(document.querySelectorAll('.gis-map-badge'), e => e.textContent).join(' ')"),
      /\b1 E\b/);
    assert.match(await evaluate(get("roof-legend-summary") + ".textContent"), /#01.*Annotation/);
    assert.equal(await evaluate(get("roof-state-saved") + ".textContent"), "Video annotation saved");
    assert.equal(await evaluate(get("roof-state-confirmed") + ".textContent"), "GIS link confirmed");
    assert.equal(await evaluate(get("roof-state-inventory") + ".textContent"), "Inventory assigned");
    assert.equal(await evaluate(get("roof-state-section") + ".textContent"), "Roof section unassigned");
    assert.equal(await evaluate("document.querySelectorAll('.imported-point').length"), 0);
    await click("inventory-osm");
    assert.equal(await evaluate("document.querySelectorAll('.imported-point').length"), 1);
    await click("inventory-video");
    assert.equal(await evaluate("document.querySelectorAll('.has-video').length"), 0);
    await click("inventory-video");
    await click("inventory-verified");
    assert.equal(await evaluate("document.querySelectorAll('.has-evidence').length"), 0);
    await click("inventory-verified");
    await click("inventory-osm");
    assert.match((await readRecord()).gis_geometry_id, /^[0-9a-f]{64}$/);
    assert.match((await readRecord()).gis_reference.inventory_id, /^inventory:/);
    await evaluate("window.confirm = () => true");
    await choose("gis-local", edited.id);
    await until(() => evaluate(get("roof-link-object") + ".textContent.includes('Create inventory object')"));
    await evaluate(get("session-operator") + ".value = 'Browser reviewer'; " +
      get("session-operator") + ".dispatchEvent(new Event('input', {bubbles: true}))");
    assert.equal(await evaluate(get("roof-link-operator") + ".value"), "Browser reviewer");
    await click("roof-link-object");
    await until(async () => (await readRecord()).gis_object_id === edited.id);
    await status("Annotations saved.");
    assert.match((await readRecord()).gis_reference.inventory_id, /^inventory:/);
    await click("roof-unlink-object");
    await until(async () => (await readRecord()).gis_object_id === null);
    await status("Annotations saved.");
    await choose("inventory-record", earthId);
    await until(() => evaluate(get("roof-link-canonical") + ".textContent.includes('Selected inventory ID')"));
    await click("roof-link-object");
    await until(async () => (await readRecord()).gis_object_id === earthId);
    await status("Annotations saved.");
    assert.equal((await readRecord()).material, "unknown");

    const mappedId = (await readRecord()).gis_reference.inventory_id;
    await evaluate(get("roof-guide") + ".open = true");
    assert.match(await evaluate(get("roof-guide-progress") + ".textContent"), /Current step 4/);
    await until(() => evaluate(`Array.from(${get("mapped-object")}.options).some(item => item.value === ${JSON.stringify(mappedId)})`));
    await choose("mapped-object", mappedId);
    assert.ok(await evaluate("document.querySelector('#map .selected')"));
    assert.equal(await evaluate(get("mapped-operator") + ".value"), "Browser reviewer");
    await evaluate(get("mapped-label") + ".value = 'Synthetic roof'; " +
      get("mapped-label") + ".dispatchEvent(new Event('input'))");
    await click("mapped-create");
    await until(() => evaluate(get("mapped-status") + ".textContent === 'Roof link saved.'"));
    await until(() => evaluate(get("mapped-frames") + ".textContent.includes('Primary frame')"));
    assert.equal(await evaluate(get("roof-state-section") + ".textContent"), "Roof section assigned");
    await until(() => evaluate("!" + get("mapped-unlink") + ".disabled"));
    await click("mapped-unlink");
    await until(() => evaluate(get("roof-state-section") + ".textContent === 'Roof section unassigned'"));
    const mappedShape = await evaluate("document.querySelector('#map .selected').getAttribute('aria-label')");
    await choose("mapped-object", "");
    await evaluate(`Array.from(document.querySelectorAll('#map .object')).find(shape =>
      shape.getAttribute('aria-label') === ${JSON.stringify(mappedShape)})
      .dispatchEvent(new MouseEvent('click', {bubbles:true}))`);
    assert.equal(await evaluate(get("mapped-object") + ".value"), mappedId);
    await until(() => evaluate(get("mapped-section") + ".options.length === 2"));
    const mappedSection = await evaluate(get("mapped-section") + ".options[1].value");
    await choose("mapped-section", mappedSection);
    await until(() => evaluate("!" + get("mapped-link") + ".disabled"));
    await click("mapped-link");
    await until(() => evaluate(get("roof-legend-ids") + ".textContent.includes(" + JSON.stringify(mappedSection) + ")"));
    assert.match(await evaluate(get("roof-guide-progress") + ".textContent"), /Current step 5/);
    await evaluate(get("roof-guide") + ".open = false");

    const player = get("video-player");
    await evaluate(get("playback-panel") + ".open = true");
    await until(() => evaluate(player + ".readyState >= 1 && " + player + ".seekable.length > 0"));
    assert.match(await evaluate(get("playback-status") + ".textContent"), /Compatible preview/);
    const seek = (time) => evaluate(`new Promise(resolve => {
      const video = ${player};
      video.addEventListener("seeked", () => resolve(video.currentTime), {once: true});
      video.currentTime = ${time};
    })`);
    await seek(1.123);
    await until(() => evaluate("!" + get("bookmark-mark") + ".disabled"));
    await evaluate(get("bookmark-creator") + ".value = 'Browser reviewer'; " +
      get("bookmark-reason") + ".value = 'Clear view'; " + get("bookmark-note") + ".value = 'North edge'");
    await click("bookmark-mark");
    await until(() => evaluate(get("bookmark-timeline") + ".textContent.includes('Clear view')"));
    assert.match(await evaluate(get("bookmark-timeline") + ".textContent"), /1\.123 s.*North edge/);
    await evaluate("document.querySelector('#bookmark-timeline li button:last-child').click()");
    await until(() => evaluate("!" + get("bookmark-undo") + ".disabled"));
    await click("bookmark-undo");
    await until(() => evaluate(get("bookmark-timeline") + ".textContent.includes('Clear view')"));
    await seek(1);
    await until(() => evaluate(player + ".currentTime >= 0.95 && !" + player + ".seeking"));
    await edit("material", "other");
    await seek(2);
    await status("Save failed. Local annotation storage is unavailable.");
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:01.000");
    await until(() => evaluate(player + ".currentTime < 1.05 && !" + player + ".seeking"));
    await edit("material", "visually_suspected_fibre_cement");
    assert.ok(Math.abs(await seek(2) - 2) < 0.05);
    await until(() => evaluate(get("seconds") + ".textContent === '00:00:02.000'"));
    await status("Saved annotations loaded.");
    await click("previous");
    await until(() => evaluate(player + ".currentTime < 1.05 && !" + player + ".seeking"));
    await status("Saved annotations loaded.");
    assert.equal((await readRecord()).gis_object_id, earthId);
    await click("roof-edit");
    await evaluate(get("annotation-canvas") + ".scrollIntoView({block: 'center'})");
    const moveRoof = async (x, y) => {
      const from = await photoPosition(500, 10, 3, true);
      const to = await photoPosition(x, y, 3, true);
      await mouse("mousePressed", from, {button: "left", buttons: 1, clickCount: 1});
      await mouse("mouseMoved", to, {button: "left", buttons: 1});
      await mouse("mouseReleased", to, {button: "left", buttons: 0, clickCount: 1});
    };
    await moveRoof(520, 14);
    await click("roof-cancel");
    assert.equal(await evaluate(get("roof-save") + ".disabled"), true);
    await click("roof-edit");
    await moveRoof(510, 12);
    await click("roof-undo");
    assert.equal(await evaluate(get("roof-save") + ".disabled"), true);
    await click("roof-redo");
    assert.equal(await evaluate(get("roof-save") + ".disabled"), false);
    await click("roof-save");
    await status("Annotations saved.");
    assert.ok(Math.abs((await readRecord()).polygon[0][0] - 510) < 3);
    await seek(2);
    await until(() => evaluate(get("seconds") + ".textContent === '00:00:02.000'"));
    await status("Saved annotations loaded.");
    await seek(1);
    await until(() => evaluate(get("seconds") + ".textContent === '00:00:01.000'"));
    await status("Saved annotations loaded.");
    await edit("review", "approved");
    await evaluate(`(() => {
      const original = window.fetch;
      window.fetch = (url, options) => {
        if (url === "/annotations/0" && options?.method === "POST") {
          window.fetch = original;
          return new Promise(() => {});
        }
        return original(url, options);
      };
    })()`);
    await seek(2);
    await evaluate(`new Promise((resolve, reject) => {
      const status = ${get("annotation-status")};
      const check = () => {
        if (!status.textContent.includes("timed out")) return;
        observer.disconnect();
        clearTimeout(timer);
        resolve();
      };
      const observer = new MutationObserver(check);
      const timer = setTimeout(() => reject(new Error("Hung autosave did not release navigation")), 10500);
      observer.observe(status, {childList: true});
      check();
    })`);
    assert.equal(await evaluate(get("seconds") + ".textContent"), "00:00:01.000");
    await click("roof-save");
    await status("Annotations saved.");
    await seek(2);
    await until(() => evaluate(get("seconds") + ".textContent === '00:00:02.000'"));
    await status("Saved annotations loaded.");
    await evaluate(get("playback-panel") + ".open = false");
    await viewport(390, 844);
    await evaluate(get("roof-legend") + ".scrollIntoView({block: 'center'})");
    const mobile = await layout();
    assert.ok(mobile.map.top >= mobile.photo.bottom && mobile.timeline.bottom <= mobile.canvas.top);
    assert.ok(mobile.steps.bottom <= mobile.timeline.top && mobile.outline.top >= mobile.canvas.bottom);
    assert.ok(mobile.outline.bottom <= mobile.legend.top && mobile.legend.bottom <= mobile.map.top);
    assert.equal(await gisActionsVisible(), true);
    assert.equal(mobile.overflow, false);
    await viewport(1920, 1080);
    await evaluate(get("map") + ".scrollIntoView({block: 'center'})");
    const mappedHit = await evaluate(`(() => {
      const shape = document.querySelector('#objects path.has-video');
      const badge = [...document.querySelectorAll('.gis-map-badge')].find(item => /^1\\b/.test(item.textContent));
      const box = shape.getBoundingClientRect();
      for (const horizontal of [.25, .5, .75]) {
        for (const vertical of [.25, .5, .75]) {
          const x = box.left + box.width * horizontal, y = box.top + box.height * vertical;
          if (document.elementFromPoint(x, y) !== shape) continue;
          // Put the glyph over the test point so that this click exercises hit testing through the text.
          badge.removeAttribute('transform');
          const rect = badge.getBoundingClientRect();
          const matrix = badge.getScreenCTM().inverse();
          const from = new DOMPoint(rect.x + rect.width / 2, rect.y + rect.height / 2).matrixTransform(matrix);
          const to = new DOMPoint(x, y).matrixTransform(matrix);
          badge.setAttribute('transform', 'translate(' + (to.x - from.x) + ' ' + (to.y - from.y) + ')');
          return {point: [x, y], passesThrough: document.elementFromPoint(x, y) === shape};
        }
      }
      throw new Error('No exposed hit point for the mapped footprint.');
    })()`);
    assert.equal(mappedHit.passesThrough, true);
    await mouseClick(mappedHit.point);
    assert.equal(await evaluate("document.querySelector('#objects path.has-video').getAttribute('aria-pressed')"), "true");
    await evaluate(get("gis-id-query") + ".value = " + JSON.stringify(earthId) +
      "; " + get("gis-id-search") + ".requestSubmit()");
    assert.equal(await evaluate(get("object-id") + ".textContent"), "GIS ID " + earthId);
    await until(() => evaluate("!" + get("roof-link-object") + ".disabled"));
    await click("roof-link-object");
    await status("Annotations saved.");
    await until(() => evaluate(get("mapped-section") + ".value === " + JSON.stringify(mappedSection)));
    assert.equal(await evaluate(get("mapped-link") + ".textContent"), "Add to existing roof");
    await evaluate("window.confirm = () => { throw new Error('Unexpected extra confirmation'); }");
    await click("mapped-link");
    await until(() => evaluate(get("mapped-section-summary") + ".textContent.includes('2 distinct frames')"));
    await evaluate("window.confirm = () => true");
    await clickControl("roof-new");
    await click("photo-actual");
    await evaluate(get("annotation-canvas") + ".scrollIntoView({block: 'center'})");
    for (const [x, y] of [[630, 10], [690, 10], [690, 40]]) await plot(x, y, 3, false);
    assert.equal(await evaluate(get("roof-save") + ".disabled"), false);
    await clickControl("roof-save");
    await status("Annotations saved.");
    await choose("inventory-record", earthId);
    await until(() => evaluate("!" + get("roof-link-object") + ".disabled"));
    await click("roof-link-object");
    await status("Annotations saved.");
    await choose("mapped-section", mappedSection);
    assert.equal(await evaluate(get("mapped-link") + ".disabled"), true);
    assert.match(await evaluate(get("mapped-hint") + ".textContent"), /already has evidence from this frame/);
    const auditFrame = await evaluate("fetch('/annotations/1').then(r => r.json())");
    const outstandingId = auditFrame.annotations[1].id;
    await click("previous");
    await status("Saved annotations loaded.");
    await click("open-annotation-audit");
    await until(() => evaluate(`document.querySelector('#audit-outstanding button')?.textContent
      .includes('Open Point 2 at 00:00:02.000 · outline #02')`));
    await choose("incomplete-filter", "assignment");
    await evaluate(get("next-incomplete-annotation") + ".click()");
    await until(() => evaluate(get("roof-select") + ".value === " + JSON.stringify(outstandingId)));
    await status("Saved annotations loaded.");
    assert.equal(await evaluate(get("roof-select") + ".value"), outstandingId);
    assert.equal(await evaluate("fetch('/annotations/1').then(r => r.json()).then(r => r.revision)"), auditFrame.revision);
    assert.equal(await evaluate(get("roof-state-confirmed") + ".textContent"), "GIS link confirmed");
    assert.equal(await evaluate(get("roof-state-inventory") + ".textContent"), "Inventory assigned");
    assert.equal(await evaluate(get("roof-state-section") + ".textContent"), "Roof section unassigned");
    assert.match(await evaluate(get("incomplete-status") + ".textContent"), /Point 2 · #02 · Material review pending/);
    await evaluate(get("open-inventory-reconciliation") + ".click()");
    await until(() => evaluate(`Array.from(${get("reconciliation-groups")}.children).some(group =>
      group.open && group.querySelector('summary').textContent.includes('Classification required'))`));
    assert.match(await evaluate(get("roof-next-action") + ".textContent"), /Step 4.*physical roof/);
    await choose("mapped-object", mappedId);
    await evaluate(get("mapped-label") + ".value = 'Separate roof'; " +
      get("mapped-label") + ".dispatchEvent(new Event('input'))");
    await click("mapped-create");
    await until(() => evaluate(get("mapped-section") + ".selectedOptions[0].textContent.startsWith('Separate roof')"));
    assert.match(await evaluate(get("mapped-section-summary") + ".textContent"), /1 distinct frames/);
    await until(() => evaluate("!" + get("mapped-unlink") + ".disabled"));
    await clickControl("roof-new");
    await click("photo-actual");
    await evaluate(get("annotation-canvas") + ".scrollIntoView({block: 'center'})");
    for (const [x, y] of [[710, 10], [760, 10], [760, 40]]) await plot(x, y, 3, false);
    await clickControl("roof-save");
    await status("Annotations saved.");
    await choose("gis-local", edited.id);
    await click("roof-confirm");
    await click("roof-save");
    await status("Annotations saved.");
    const point = await evaluate("fetch('/annotations/1').then(r => r.json())");
    assert.deepEqual(point.annotations.map(({gis_object_id}) => gis_object_id), [earthId, earthId, edited.id]);
    const [first, second, third] = point.annotations;
    assert.equal(point.roof_links[first.id].section, mappedSection);
    assert.notEqual(point.roof_links[second.id].section, mappedSection);
    assert.equal(point.roof_links[third.id], undefined);
    await evaluate(get("annotation-audit") + ".open = true; " +
      get("inventory-reconciliation") + ".open = true");
    await until(() => evaluate(get("reconciliation-groups") + ".querySelector('summary') !== null"));
    assert.match(await evaluate(get("reconciliation-groups") + ".textContent"), /maximum polygons per frame/);
    assert.match(await evaluate(get("reconciliation-groups") + ".textContent"), /Open polygon/);
    const simpleReconciliation = `Array.from(${get("reconciliation-groups")}.children)
      .find(group => group.querySelector('summary').textContent.startsWith(${JSON.stringify(edited.id + " ·")}))`;
    await until(() => evaluate(`Boolean(${simpleReconciliation})`));
    await evaluate(`${simpleReconciliation}.open = true`);
    assert.match(await evaluate(`${simpleReconciliation}.querySelector('summary').textContent`), /Proposal for review/);
    assert.equal(await evaluate(`${simpleReconciliation}.querySelector('input[type=checkbox]').checked`), true);
    assert.equal(await evaluate(`${simpleReconciliation}.querySelector('input[autocomplete=off]').value`), "Browser reviewer");
    const reconciliationButton = (name) => `Array.from(${simpleReconciliation}.querySelectorAll('button'))
      .find(button => button.textContent === ${JSON.stringify(name)})`;
    await evaluate(`${reconciliationButton("Preview assignment")}.click()`);
    await until(() => evaluate(`Boolean(${reconciliationButton("Confirm assignment")})`));
    assert.equal(await evaluate("fetch('/annotations/1').then(r => r.json()).then(r => r.revision)"), point.revision);
    await evaluate(`${reconciliationButton("Confirm assignment")}.click()`);
    await until(() => evaluate(get("reconciliation-status") + ".textContent.includes('Reviewed 1 observations')"));
    const reconciled = await evaluate("fetch('/annotations/1').then(r => r.json())");
    assert.deepEqual(reconciled.annotations, point.annotations);
    assert.ok(reconciled.roof_links[third.id].object.startsWith("inventory:"));
    assert.ok(reconciled.roof_links[third.id].section);
    await until(() => evaluate(get("frame-audit-status") + ".textContent === 'All saved polygons are assigned.'"));
    assert.equal(await evaluate(get("frame-audit-point") + ".textContent.trim()"), "· Point 2 of 2");
    const frameAuditRows = () => evaluate(`Array.from(${get("frame-audit-table")}.tBodies[0].rows,
      row => Array.from(row.cells, cell => cell.textContent))`);
    assert.deepEqual(await frameAuditRows(), [
      ["#01", "Confirmed", "Assigned", "Assigned"], ["#02", "Confirmed", "Assigned", "Assigned"],
      ["#03", "Confirmed", "Assigned", "Assigned"],
    ]);
    const auditScroll = await evaluate("scrollY");
    await evaluate(`${get("frame-audit-table")}.tBodies[0].rows[1].cells[2].click()`);
    assert.equal(await evaluate(get("roof-select") + ".value"), second.id);
    assert.equal(await evaluate("scrollY"), auditScroll);
    await evaluate(get("session-operator") + ".dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', altKey: true, shiftKey: true, bubbles: true}))");
    assert.match(await evaluate(get("frame-audit-point") + ".textContent"), /Point 2 of 2/);
    await evaluate("document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', altKey: true, shiftKey: true, bubbles: true}))");
    await until(() => evaluate(get("frame-audit-point") + ".textContent.includes('Point 1 of 2')"));
    await status("Saved annotations loaded.");
    await choose("incomplete-filter", "material");
    await evaluate(get("next-incomplete-frame") + ".click()");
    await until(() => evaluate(get("incomplete-status") + ".textContent.includes('Point 2')"));
    assert.match(await evaluate(get("incomplete-status") + ".textContent"), /Material review pending/);
    await send("Page.navigate", {url: withoutObjects});
    await until(() => evaluate(get("object-status") + "?.textContent.includes('Select a building')"));
    await status("Saved annotations loaded.");
    assert.match(await evaluate(get("basemap-status") + ".textContent"), /Orthophoto unavailable.*--basemap/);
    assert.equal(await evaluate(get("show-basemap") + ".disabled"), true);
    assert.equal(await evaluate(get("roof-confirm") + ".disabled"), true);
    assert.equal(await evaluate(get("roof-new") + ".disabled"), false);
    await click("gis-add");
    assert.equal(await evaluate(get("gis-quality") + ".disabled"), true);
    await evaluate(get("gis-operator") + ".value = 'Test operator'");
    await click("gis-pending");
    await drawStatus("Local GIS object saved.");
    const pending = await local();
    assert.deepEqual(pending.polygons, []);
    assert.equal(pending.geometry_source, "location_pending");
    assert.match(await evaluate(get("layer-counts") + ".textContent"), /OSM 0.*MANUAL 1.*GOOGLE_EARTH 0/);
    await evaluate(get("earth-import") + ".open = true");
    const {root} = await send("DOM.getDocument");
    const {nodeId} = await send("DOM.querySelector", {nodeId: root.nodeId, selector: "#earth-file"});
    await evaluate(get("earth-operator") + ".value = 'Import reviewer'");
    const importFile = async (file, previewPattern, outcome) => {
      await send("DOM.setFileInputFiles", {nodeId, files: [file]});
      await click("earth-preview");
      await until(() => evaluate(get("earth-status") + ".textContent.match(" + previewPattern + ") !== null"));
      assert.equal(await evaluate(get("earth-confirm") + ".disabled"), false);
      await click("earth-confirm");
      await until(() => evaluate(get("earth-status") + ".textContent.includes(" + JSON.stringify(outcome) + ")"));
    };
    await importFile(kml, "/1 points.*0 lines.*1 polygons.*0 invalid.*possible duplicates/", "2 added");
    assert.ok(await evaluate("document.querySelector('.imported-point')"));
    assert.ok(await evaluate(`Boolean(document.querySelector('.imported-object path[d$="Z"]'))`));
    await importFile(kmz, "/0 points.*1 lines.*0 polygons/", "1 added");
    assert.ok(await evaluate("document.querySelector('.imported-line')"));
    await click("earth-preview");
    await until(() => evaluate(get("earth-status") + ".textContent.includes('1 lines')"));
    await click("earth-confirm");
    await until(() => evaluate(get("earth-status") + ".textContent.includes('1 unchanged')"));
    assert.match(await evaluate(get("layer-counts") + ".textContent"), /GOOGLE_EARTH 3/);
    await click("fit-gis");
    assert.equal(await evaluate("document.querySelectorAll('.imported-object').length"), 3);
    await evaluate(get("gis-recovery") + ".open = true");
    await until(() => evaluate(get("recovery-batch") + ".options.length === 3"));
    const pickedBatch = await evaluate(`Array.from(${get("recovery-batch")}.options)
      .find(option => option.textContent.includes("picked.kml")).value`);
    await choose("recovery-batch", pickedBatch);
    await click("recovery-batch-review");
    await until(() => evaluate(get("recovery-status") + ".textContent.includes('Archive · 2')"));
    await evaluate(get("recovery-operator") + ".value = 'Recovery tester'; " +
      get("recovery-operator") + ".dispatchEvent(new Event('input'))");
    await click("recovery-confirm");
    await until(() => evaluate(get("recovery-status") + ".textContent.includes('archived')"));
    assert.match(await evaluate(get("layer-counts") + ".textContent"), /GOOGLE_EARTH 1/);
    await until(() => evaluate(get("recovery-batch-review") + ".textContent.includes('restore')"));
    await click("recovery-batch-review");
    await until(() => evaluate(get("recovery-status") + ".textContent.includes('Restore · 2')"));
    await click("recovery-confirm");
    await until(() => evaluate(get("recovery-status") + ".textContent.includes('restored')"));
    assert.match(await evaluate(get("layer-counts") + ".textContent"), /GOOGLE_EARTH 3/);
    const selectedEarth = await evaluate(get("inventory-record") + ".options[1].value");
    await evaluate(`(() => {
      const lookup = ${get("inventory-find-id")};
      lookup.value = ${JSON.stringify(selectedEarth.slice(0, 28))};
      lookup.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter"}));
    })()`);
    assert.equal(await evaluate(get("object-id") + ".textContent"), "GIS ID " + selectedEarth);
    await evaluate(get("earth-edit") + ".open = true");
    await evaluate(get("earth-edit-name") + ".value = 'Working label'; " +
      get("earth-edit-operator") + ".value = 'Browser reviewer'");
    await click("earth-edit-save");
    await until(() => evaluate(get("object-status") + ".textContent === 'Working label'"));
  } catch (error) {
    if (browserLog) console.error(browserLog);
    throw error;
  } finally {
    clearTimeout(watchdog);
    socket?.close();
    browser.kill();
  }
}

test().catch((error) => { console.error(error); process.exitCode = 1; });

const byId = (id) => document.getElementById(id);
const {points, objects, warnings, report_available, reversal_summary, video_available,
  workspace_enabled, recording_id, frame_times_ms, basemap} =
  JSON.parse(byId("preview-data").textContent);
const map = byId("map");
const markers = byId("markers");
const heading = byId("heading");
const cameraDirection = byId("camera-direction");
const slider = byId("timeline");
const previous = byId("previous");
const next = byId("next");
const zoomIn = byId("zoom-in");
const zoomOut = byId("zoom-out");
const fit = byId("fit");
const fitFlight = byId("fit-flight");
const fitBuilding = byId("fit-building");
const showBasemap = byId("show-basemap");
const showBuildings = byId("show-buildings");
const showFlight = byId("show-flight");
const showCamera = byId("show-camera");
const workspace = workspace_enabled ? window.createAnnotationEditor(objects, recording_id, frame_times_ms) : null;
if (workspace) {
  byId("panel-width-control").hidden = false;
  byId("panel-width").addEventListener("input", (event) => {
    const width = event.target.valueAsNumber;
    document.documentElement.style.setProperty("--photo-share", width + "%");
  });
}

function svg(tag, attributes) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}

function videoTime(seconds) {
  if (seconds > Number.MAX_SAFE_INTEGER / 1000) return seconds.toPrecision(6) + " s";
  const ms = Math.round(seconds * 1000);
  const hours = Math.floor(ms / 3600000);
  const minutes = Math.floor(ms / 60000) % 60;
  const remainder = ((ms % 60000) / 1000).toFixed(3).padStart(6, "0");
  return [String(hours).padStart(2, "0"), String(minutes).padStart(2, "0"), remainder].join(":");
}

const firstPoint = points.find((point) => point.latitude !== null);
const bounds = basemap?.bounds;
const origin = bounds ? [(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2]
  : firstPoint ? [firstPoint.longitude, firstPoint.latitude] : objects[0]?.polygons[0][0][0];
const longitudeScale = origin && Math.max(0.000001, Math.cos(origin[1] * Math.PI / 180));

function project([lon, lat]) {
  const delta = ((lon - origin[0] + 540) % 360) - 180;
  return [delta * longitudeScale * 111195, (origin[1] - lat) * 111195];
}

const positions = points.map((point) => point.latitude === null ? null : project([point.longitude, point.latitude]));
function extentOf(positions) {
  const extent = [Infinity, Infinity, -Infinity, -Infinity];
  for (const [x, y] of positions) {
    extent[0] = Math.min(extent[0], x);
    extent[1] = Math.min(extent[1], y);
    extent[2] = Math.max(extent[2], x);
    extent[3] = Math.max(extent[3], y);
  }
  return extent;
}

function* corners(extents) {
  for (const [left, top, right, bottom] of extents) {
    yield [left, top];
    yield [right, bottom];
  }
}

const flightBounds = extentOf(positions.filter(Boolean));
function* projectedVertices(polygons) {
  for (const polygon of polygons) {
    for (const ring of polygon) {
      for (const vertex of ring) yield project(vertex);
    }
  }
}
const objectBounds = objects.map(({polygons}) =>
  extentOf(projectedVertices(polygons)));
const rasterCorners = bounds && [project([bounds[0], bounds[3]]), project([bounds[2], bounds[1]])];
const [minX, minY, maxX, maxY] = extentOf(corners([
  ...objectBounds, ...[flightBounds, rasterCorners?.flat()].filter((extent) => extent?.every(Number.isFinite)),
]));
const scale = origin ? Math.max((maxX - minX) / 830, (maxY - minY) / 485, 0.005) : 1;
const minViewWidth = 0.5 / scale;
const maxViewWidth = 4000;
function mapPosition([x, y]) {
  return [500 + (x - (minX + maxX) / 2) / scale, 325 + (y - (minY + maxY) / 2) / scale];
}
const basemapGroup = byId("basemap");
const basemapStatus = byId("basemap-status");
const rasterBounds = rasterCorners?.map(mapPosition);
const rasterTiles = new Map();
showBasemap.disabled = !basemap;
showBasemap.checked = Boolean(basemap);
basemapStatus.textContent = "No local basemap. Supply a georeferenced GeoTIFF, PNG or JPEG.";
if (basemap) {
  basemapStatus.textContent = "Local orthophoto · " + basemap.source_crs;
}

function drawTiles([left, top, right, bottom], pixelsPerUnit) {
  if (!basemap) return;
  const [[x, y], [endX, endY]] = rasterBounds;
  const next = new Set();
  if (showBasemap.checked && right > x && bottom > y && left < endX && top < endY) {
    const size = basemap.tile_size;
    const final = basemap.levels.length - 1;
    const resolution = Math.max(basemap.levels[final].width / (endX - x),
      basemap.levels[final].height / (endY - y));
    const offset = Math.max(0, Math.floor(Math.log2(resolution / pixelsPerUnit)));
    const level = Math.max(0, final - offset);
    const {width, height} = basemap.levels[level];
    const dx = (endX - x) / width;
    const dy = (endY - y) / height;
    const firstCol = Math.max(0, Math.floor((left - x) / (dx * size)));
    const lastCol = Math.min(Math.ceil(width / size) - 1, Math.ceil((right - x) / (dx * size)) - 1);
    const firstRow = Math.max(0, Math.floor((top - y) / (dy * size)));
    const lastRow = Math.min(Math.ceil(height / size) - 1, Math.ceil((bottom - y) / (dy * size)) - 1);
    for (let row = firstRow; row <= lastRow; row++) {
      for (let col = firstCol; col <= lastCol; col++) {
        const key = level + "/" + col + "/" + row;
        next.add(key);
        if (rasterTiles.has(key)) continue;
        const tile = svg("image", {x: x + col * size * dx, y: y + row * size * dy,
          width: Math.min(size, width - col * size) * dx, height: Math.min(size, height - row * size) * dy,
          preserveAspectRatio: "none", "pointer-events": "none"});
        tile.addEventListener("error", () => {
          if (tile.isConnected) basemapStatus.textContent = "A local orthophoto tile could not be displayed.";
        });
        tile.setAttribute("href", "/basemap/" + key + ".png");
        rasterTiles.set(key, tile);
        basemapGroup.append(tile);
      }
    }
  }
  for (const [key, tile] of rasterTiles) {
    if (!next.has(key)) {
      tile.remove();
      rasterTiles.delete(key);
    }
  }
}
const coordinates = positions.map((position) => position && mapPosition(position));
let connected = false;
const path = [];
for (const position of coordinates) {
  if (position) path.push((connected ? "L" : "M") + position.join(" "));
  connected = position !== null;
}
byId("route").append(svg("path", {d: path.join(" ")}));

let selected = -1;
const initialView = [0, 0, 1000, 650];
let view = initialView;
const mapped = coordinates.filter(Boolean).length;
byId("map-status").textContent = mapped + " of " + points.length + " time points mapped";
byId("map-empty").hidden = Boolean(origin);
fit.disabled = !origin;
fitFlight.disabled = !mapped;
showBuildings.disabled = !objects.length;
showFlight.disabled = !mapped;
showCamera.disabled = !points.some((point, i) => coordinates[i] && point.gimbal_yaw !== null);

function onSelect(element, action) {
  element.addEventListener("click", (event) => {
    if (!event?.detail || !suppressPointerClick) action();
  });
  element.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      action();
    }
  });
}

let selectedBuilding = null;
let linkedId = null;
const objectGroup = byId("objects");
const objectElements = new Map();
const buildings = objects.map((object, index) => ({
  object, extent: [...mapPosition(objectBounds[index].slice(0, 2)), ...mapPosition(objectBounds[index].slice(2))],
}));

function buildingTree(items) {
  const extent = extentOf(corners(items.map((item) => item.extent)));
  if (items.length <= 32) return {extent, items};
  const axis = extent[2] - extent[0] >= extent[3] - extent[1] ? 0 : 1;
  items.sort((a, b) => a.extent[axis] + a.extent[axis + 2] - b.extent[axis] - b.extent[axis + 2]);
  const middle = Math.floor(items.length / 2);
  return {extent, branches: [buildingTree(items.slice(0, middle)), buildingTree(items.slice(middle))]};
}

const tree = buildingTree(buildings.slice());
function intersects([x0, y0, x1, y1], [left, top, right, bottom]) {
  return x1 >= left && x0 <= right && y1 >= top && y0 <= bottom;
}

function* visibleBuildings(node, viewport) {
  if (!intersects(node.extent, viewport)) return;
  if (node.items) {
    for (const item of node.items) {
      if (intersects(item.extent, viewport)) yield item;
    }
  } else {
    for (const branch of node.branches) yield* visibleBuildings(branch, viewport);
  }
}

const objectPrompt = objects.length ? "Select a building on the map."
  : "GIS linking is unavailable. Load a GeoJSON layer with building polygons.";
function selectObject(building) {
  const oldShape = objectElements.get(selectedBuilding);
  oldShape?.classList.toggle("selected", false);
  oldShape?.setAttribute("aria-pressed", "false");
  selectedBuilding = building;
  const shape = objectElements.get(building);
  shape?.classList.toggle("selected", true);
  shape?.setAttribute("aria-pressed", "true");
  const object = building?.object;
  byId("object-status").textContent = object?.label ?? objectPrompt;
  byId("object-id").textContent = object ? "GIS ID " + object.id : "";
  const source = byId("object-source-id");
  source.hidden = object?.feature_id == null;
  source.textContent = source.hidden ? "" : "Feature.id " + object.feature_id;
  fitBuilding.disabled = !building || !showBuildings.checked;
  workspace?.chooseObject(object ?? null);
}
function makeBuilding(building) {
  const {label, polygons, id} = building.object;
  const lines = polygons.flatMap((polygon) => polygon.map((ring) =>
    "M" + ring.map((position) => mapPosition(project(position)).join(" ")).join(" L") + " Z"
  ));
  const shape = svg("path", {
    class: "object", d: lines.join(" "), "fill-rule": "evenodd",
    role: "button", tabindex: "0", "aria-label": label, "aria-pressed": String(building === selectedBuilding),
  });
  shape.classList.toggle("selected", building === selectedBuilding);
  shape.classList.toggle("linked", id === linkedId);
  const title = svg("title", {});
  title.textContent = label;
  shape.append(title);
  onSelect(shape, () => selectObject(building));
  return shape;
}

function drawBuildings(viewport) {
  if (!showBuildings.checked) return;
  const visible = new Set(visibleBuildings(tree, viewport));
  for (const [building, shape] of objectElements) {
    if (!visible.has(building)) {
      shape.remove();
      objectElements.delete(building);
    }
  }
  for (const building of visible) {
    if (!objectElements.has(building)) {
      const shape = makeBuilding(building);
      objectElements.set(building, shape);
      objectGroup.append(shape);
    }
  }
}

workspace?.onLink((id) => {
  linkedId = id;
  objectElements.forEach((shape, building) => shape.classList.toggle("linked", building.object.id === id));
});
selectObject(null);

const markerElements = coordinates.map((position, index) => {
  if (!position) return null;
  const label = "Point " + (index + 1) + " · " + videoTime(points[index].seconds);
  const marker = svg("g", {class: "marker", role: "button", tabindex: "0", "aria-label": label});
  const title = svg("title", {});
  title.textContent = label;
  marker.append(title, svg("circle", {r: 6}));
  onSelect(marker, () => select(index));
  markers.append(marker);
  return marker;
});

let layerView;
function drawMap() {
  const [left, top, width, height] = view;
  map.setAttribute("viewBox", view.join(" "));
  const pixelsPerUnit = map.getScreenCTM?.()?.a || 1000 / width;
  const rect = map.getBoundingClientRect?.();
  const paddingX = Math.max(0, ((rect?.width ?? 0) / pixelsPerUnit - width) / 2);
  const paddingY = Math.max(0, ((rect?.height ?? 0) / pixelsPerUnit - height) / 2);
  const viewport = [left - paddingX, top - paddingY, left + width + paddingX, top + height + paddingY];
  const layerKey = [...viewport, pixelsPerUnit, showBasemap.checked, showBuildings.checked].join(" ");
  if (layerKey !== layerView) {
    drawTiles(viewport, pixelsPerUnit);
    drawBuildings(viewport);
    layerView = layerKey;
  }
  zoomIn.disabled = !origin || width <= minViewWidth;
  zoomOut.disabled = !origin || width >= maxViewWidth;
  const markerScale = width / 1000;
  markerElements.forEach((marker, index) => {
    if (marker) marker.setAttribute("transform", "translate(" + coordinates[index].join(" ") + ") scale(" + markerScale + ")");
  });
  const position = coordinates[selected];
  const yaw = points[selected].aircraft_yaw;
  heading.toggleAttribute("hidden", !position || yaw === null);
  if (position && yaw !== null) {
    heading.setAttribute("transform", "translate(" + position.join(" ") + ") scale(" + markerScale + ") rotate(" + (yaw % 360) + ")");
  }
  const cameraYaw = points[selected].gimbal_yaw;
  cameraDirection.toggleAttribute("hidden", !showCamera.checked || !position || cameraYaw === null);
  if (position && cameraYaw !== null) {
    cameraDirection.setAttribute("transform", "translate(" + position.join(" ") + ") scale(" + markerScale + ") rotate(" + (cameraYaw % 360) + ")");
  }
}

let loadingFrame = false;
function loadFrame() {
  if (loadingFrame) return;
  loadingFrame = true;
  const index = selected;
  const time = videoTime(points[index].seconds);
  const image = document.createElement("img");
  image.alt = "Video frame at requested time " + time;
  function finish(loaded) {
    loadingFrame = false;
    if (index !== selected) {
      loadFrame();
    } else if (loaded) {
      if (workspace) workspace.open(index, image);
      else byId("frame-image").replaceChildren(image);
      byId("frame-status").textContent = workspace ? "" : "Requested video time " + time;
    } else {
      byId("frame-status").textContent = "Frame unavailable at " + time + ".";
    }
  }
  image.addEventListener("load", () => finish(true));
  image.addEventListener("error", () => finish(false));
  image.src = "/frames/" + index + ".jpg";
}

let switchingFrame = false;
function select(index) {
  if (switchingFrame || index < 0 || index >= points.length || index === selected) {
    slider.value = String(Math.max(0, selected));
    return;
  }
  const consent = workspace ? workspace.leave() : true;
  if (consent === true) showFrame(index);
  else {
    slider.value = String(selected);
    if (consent === false) return;
    switchingFrame = true;
    consent.then((allowed) => {
      if (allowed) showFrame(index);
    }).finally(() => { switchingFrame = false; });
  }
}

function showFrame(index) {
  selected = index;
  if (workspace) selectObject(null);
  const point = points[index];
  slider.value = String(index);
  slider.setAttribute("aria-valuetext", videoTime(point.seconds));
  byId("position").textContent = "Point " + (index + 1) + " of " + points.length;
  byId("seconds").textContent = videoTime(point.seconds);
  for (const field of ["latitude", "longitude", "relative_height", "aircraft_yaw", "gimbal_yaw", "gimbal_pitch", "gimbal_roll"]) {
    const unit = field === "relative_height" ? " m" : "°";
    byId(field).textContent = point[field] === null ? "Unavailable" : point[field] + unit;
  }
  const yaw = point.gimbal_yaw;
  byId("camera-heading").textContent = yaw === null ? "Unavailable"
    : new Intl.NumberFormat("en", {maximumFractionDigits: 3}).format((yaw % 360 + 360) % 360) + "°";
  if (video_available) {
    byId("frame-image").replaceChildren();
    byId("frame-status").textContent = "Loading frame for " + videoTime(point.seconds) + "…";
    loadFrame();
  }
  byId("selection-status").textContent = coordinates[index] ? "" : "GPS unavailable at this time point.";
  previous.disabled = index === 0;
  next.disabled = index === points.length - 1;
  markerElements.forEach((marker, markerIndex) => {
    if (!marker) return;
    marker.classList.toggle("selected", markerIndex === index);
    marker.setAttribute("aria-pressed", String(markerIndex === index));
  });
  const marker = markerElements[index];
  if (marker) {
    const [x, y] = coordinates[index];
    const [left, top, width, height] = view;
    if (x < left || x > left + width || y < top || y > top + height) {
      view = [x - width / 2, y - height / 2, width, height];
    }
  }
  drawMap();
}

function zoom(factor, anchor) {
  if (!origin) return;
  const [left, top, width, height] = view;
  const [x, y] = anchor ?? [left + width / 2, top + height / 2];
  const newWidth = Math.min(maxViewWidth, Math.max(minViewWidth, width * factor));
  const ratio = newWidth / width;
  view = [x + (left - x) * ratio, y + (top - y) * ratio, newWidth, height * ratio];
  drawMap();
}

let drag = null;
let suppressPointerClick = false;
map.addEventListener("wheel", (event) => {
  if (!origin || drag || event.ctrlKey || !event.deltaY) return;
  const matrix = map.getScreenCTM();
  if (!matrix) return;
  event.preventDefault();
  const point = map.createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  const anchor = point.matrixTransform(matrix.inverse());
  zoom(event.deltaY < 0 ? 0.8 : 1.25, [anchor.x, anchor.y]);
}, {passive: false});
map.addEventListener("pointerdown", (event) => {
  if (!origin || event.button !== 0 || drag) return;
  const matrix = map.getScreenCTM();
  if (!matrix) return;
  suppressPointerClick = false;
  drag = {id: event.pointerId, x: event.clientX, y: event.clientY, view, scale: matrix.a, active: false};
});
map.addEventListener("pointermove", (event) => {
  if (!drag || event.pointerId !== drag.id) return;
  const dx = event.clientX - drag.x;
  const dy = event.clientY - drag.y;
  if (!drag.active) {
    if (Math.hypot(dx, dy) < 4) return;
    drag.active = true;
    suppressPointerClick = true;
    map.setPointerCapture(event.pointerId);
    map.classList.add("dragging");
  }
  const [left, top, width, height] = drag.view;
  view = [left - dx / drag.scale, top - dy / drag.scale, width, height];
  drawMap();
});
function finishDrag(event) {
  if (!drag || event.pointerId !== drag.id) return;
  drag = null;
  map.classList.remove("dragging");
}
for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) map.addEventListener(event, finishDrag);
map.addEventListener("pointerleave", (event) => {
  if (!drag?.active) finishDrag(event);
});

function fitExtent([left, top, right, bottom]) {
  const width = Math.max(minViewWidth, (right - left) * 1.35, (bottom - top) * 1.35 / 0.65);
  const height = width * 0.65;
  view = [(left + right - width) / 2, (top + bottom - height) / 2, width, height];
  drawMap();
}

function updateLayers() {
  basemapGroup.setAttribute("visibility", showBasemap.checked ? "visible" : "hidden");
  objectGroup.toggleAttribute("hidden", !showBuildings.checked);
  byId("route").toggleAttribute("hidden", !showFlight.checked);
  fitBuilding.disabled = !selectedBuilding || !showBuildings.checked;
  drawMap();
}

for (const toggle of [showBasemap, showBuildings, showFlight, showCamera]) {
  toggle.addEventListener("change", updateLayers);
}
slider.max = String(points.length - 1);
slider.disabled = points.length === 1;
slider.addEventListener("input", () => select(Number(slider.value)));
previous.addEventListener("click", () => select(selected - 1));
next.addEventListener("click", () => select(selected + 1));
zoomIn.addEventListener("click", () => zoom(0.625));
zoomOut.addEventListener("click", () => zoom(1.6));
fit.addEventListener("click", () => {
  view = initialView;
  drawMap();
});
fitFlight.addEventListener("click", () => {
  if (mapped) fitExtent([...mapPosition(flightBounds.slice(0, 2)), ...mapPosition(flightBounds.slice(2))]);
});
fitBuilding.addEventListener("click", () => {
  if (selectedBuilding) fitExtent(selectedBuilding.extent);
});
const resetMap = byId("map-reset");
resetMap.disabled = !origin;
resetMap.addEventListener("click", () => {
  for (const toggle of [showBasemap, showBuildings, showFlight, showCamera]) {
    if (!toggle.disabled) toggle.checked = true;
  }
  view = initialView;
  updateLayers();
});
if (typeof ResizeObserver !== "undefined") new ResizeObserver(drawMap).observe(map);
byId("report-status").textContent = report_available
  ? (warnings.length ? "" : "The report contains no warnings.")
  : "Synchronization report unavailable.";
if (!report_available || warnings.length) {
  byId("operator-warning").textContent = report_available
    ? "Synchronization warnings may affect the match between the frame and GPS. Check Technical details and verify the building before confirming a link."
    : "Synchronization report unavailable. Verify the building independently before confirming a GIS link.";
  if (warnings.some((warning) => ["AMBIGUOUS_RECORDING_INTERVAL", "INCOMPLETE_RECORDING_INTERVAL",
    "DURATION_MISMATCH", "FLIGHT_TIMESTAMP_REVERSALS"].includes(warning))) {
    byId("operator-warning").textContent = "The video and flight records may be offset. Check Technical details and verify the building independently before confirming a GIS link.";
  }
}
for (const warning of warnings) {
  const item = document.createElement("li");
  item.textContent = warning;
  byId("warnings").append(item);
}
byId("reversal-summary").textContent = reversal_summary ?? "";
select(0);

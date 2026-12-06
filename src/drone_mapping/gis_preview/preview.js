const byId = (id) => document.getElementById(id);
const {points, objects, warnings, report_available, reversal_summary, video_available,
  workspace_enabled, recording_id, frame_times_ms, frame_rotation, basemap, playback, object_layers = [],
  local_objects = [], earth_objects = [], gis_flags = {}} =
  JSON.parse(byId("preview-data").textContent);
const map = byId("map");
const mapWorld = byId("map-world");
const alignCamera = byId("align-camera");
const northUp = byId("north-up");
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
const workspace = workspace_enabled ? window.createAnnotationEditor([...objects, ...local_objects, ...earth_objects],
  recording_id, frame_times_ms, frame_rotation, updateCompass) : null;
let gisEditor, inventory, player, mappedRoofs;
let flags = gis_flags;
let filterCache;
if (workspace) {
  byId("panel-width-control").hidden = false;
  byId("panel-width").addEventListener("input", (event) => {
    const width = event.target.valueAsNumber;
    document.documentElement.style.setProperty("--photo-share", width + "%");
  });
}
if (!workspace) byId("frame-image").after?.(byId("frame-steps"), slider.closest?.(".timeline"));
workspace?.onSelectionChange(() => selectObject(null));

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
function geometryParts(geometry) {
  if (!geometry) return [];
  if (geometry.type === "GeometryCollection") return geometry.geometries.flatMap(geometryParts);
  return [geometry];
}

function* vertices(geometry) {
  for (const {type, coordinates} of geometryParts(geometry)) {
    if (type === "Point") yield coordinates;
    else if (type === "LineString") yield* coordinates;
    else if (type === "Polygon") yield* coordinates.flat();
  }
}
const bounds = basemap?.bounds;
let origin = bounds ? [(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2]
  : firstPoint ? [firstPoint.longitude, firstPoint.latitude]
    : [...objects, ...local_objects].find((object) => object.polygons.length)?.polygons[0][0][0]
      ?? earth_objects.map((object) => vertices(object.geometry).next().value).find(Boolean);
const longitudeRatio = ([, latitude]) => Math.max(0.000001, Math.cos(latitude * Math.PI / 180));
let longitudeScale = origin && longitudeRatio(origin);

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
const localBounds = local_objects.filter(({polygons}) => polygons.length)
  .map(({polygons}) => extentOf(projectedVertices(polygons)));
const earthBounds = earth_objects.filter(({geometry}) => geometry)
  .map(({geometry}) => extentOf(Array.from(vertices(geometry), project)));
const rasterCorners = bounds && [project([bounds[0], bounds[3]]), project([bounds[2], bounds[1]])];
let [minX, minY, maxX, maxY] = extentOf(corners([
  ...objectBounds, ...localBounds, ...earthBounds,
  ...[flightBounds, rasterCorners?.flat()].filter((extent) => extent?.every(Number.isFinite)),
]));
const mapScale = () => origin ? Math.max((maxX - minX) / 830, (maxY - minY) / 485, 0.005) : 1;
let scale = mapScale();
const minViewWidth = () => 0.5 / scale;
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
basemapStatus.textContent = "Orthophoto unavailable. Restart with --basemap <path-to-georeferenced-GeoTIFF> to enable it.";
showBasemap.title = basemapStatus.textContent;
if (basemap) {
  basemapStatus.textContent = "Local orthophoto · " + basemap.source_crs;
  showBasemap.title = basemapStatus.textContent;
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
let mapRotation = 0;
const radians = Math.PI / 180;
const normalize = (angle) => ((angle % 360) + 360) % 360;
const degrees = (angle) => normalize(Math.round(angle)) + "°";

function updateCompass(index, imageRotation) {
  const compass = byId("camera-compass");
  compass.hidden = index === undefined;
  if (compass.hidden) return;
  const {gimbal_yaw: yaw, gimbal_pitch: pitch, gimbal_roll: roll} = points[index];
  const x = -Math.sin(yaw * radians);
  const y = Math.sin(pitch * radians) * Math.cos(yaw * radians);
  const available = [yaw, pitch, roll].every(Number.isFinite) && Math.hypot(x, y) >= 0.05
    && (frame_rotation == null || frame_rotation % 90 === 0);
  const arrow = byId("camera-north-arrow");
  arrow.toggleAttribute("hidden", !available);
  if (available) {
    const north = normalize(Math.atan2(x, -y) / radians - roll + imageRotation);
    arrow.setAttribute("transform", `rotate(${north} 12 12)`);
  } else arrow.removeAttribute("transform");
  byId("camera-compass-status").textContent = available ? "N · Experimental" : "North unavailable";
}

function rotateVector([x, y], angle) {
  const cosine = Math.cos(angle * radians), sine = Math.sin(angle * radians);
  return [x * cosine - y * sine, x * sine + y * cosine];
}

function rotatedBounds([left, top, right, bottom], angle) {
  const x = (left + right) / 2, y = (top + bottom) / 2;
  return extentOf([[left, top], [right, top], [right, bottom], [left, bottom]].map(([px, py]) => {
    const [dx, dy] = rotateVector([px - x, py - y], angle);
    return [x + dx, y + dy];
  }));
}
const mapped = coordinates.filter(Boolean).length;
byId("map-status").textContent = mapped + " of " + points.length + " time points mapped";
byId("layer-errors").textContent = object_layers.flatMap(({name, error, count}) => error
  ? [name + " · " + error] : count ? [] : [name + " · No polygon features"]).join("\n");
byId("map-empty").hidden = Boolean(origin);
fit.disabled = !origin;
fitFlight.disabled = !mapped;
showBuildings.disabled = !objects.length && !localBounds.length && !earthBounds.length;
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
let linkedGeometry = null;
let linkedInventory = null;
const objectGroup = byId("objects");
const objectElements = new Map();
const objectBadges = new Map();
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
const localBuildings = new Map();
const importedBuildings = new Map();
let relatedIds = new Set();
function localBuilding(object) {
  const [left, top, right, bottom] = extentOf(object.geometry
    ? Array.from(vertices(object.geometry), project) : projectedVertices(object.polygons));
  return {object, extent: Number.isFinite(left) ? [...mapPosition([left, top]), ...mapPosition([right, bottom])] : null};
}
for (const object of local_objects) localBuildings.set(object.id, localBuilding(object));
for (const object of earth_objects) importedBuildings.set(object.id, localBuilding(object));
function updateCounts() {
  filterCache = null;
  const available = buildings.length + localBuildings.size + importedBuildings.size;
  byId("layer-counts").textContent = "OSM " + buildings.length + " · MANUAL " + localBuildings.size
    + " · IMPORTED / GOOGLE_EARTH " + importedBuildings.size;
  if (!available && !object_layers.length) {
    byId("layer-viewport").textContent = "No GIS sources loaded. Use --objects, add a building or import a KML/KMZ.";
  }
  const drawable = buildings.length || [...localBuildings.values(), ...importedBuildings.values()].some(({extent}) => extent);
  byId("fit-gis").disabled = showBuildings.disabled = !drawable;
}
updateCounts();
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

const objectPrompt = objects.length || workspace ? "Select a building on the map or from the local object list."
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
  objectElements.forEach((element, entry) => {
    const group = flags[object?.id]?.inventory_id;
    const selected = entry === building || Boolean(group && group === flags[entry.object.id]?.inventory_id);
    element.classList.toggle("selected", selected);
    element.setAttribute("aria-pressed", String(selected));
  });
  const label = byId("object-status");
  label.textContent = object?.label ?? objectPrompt;
  label.title = object?.label ?? "";
  const identifier = byId("object-id");
  identifier.textContent = object ? "GIS ID " + object.id : "";
  identifier.title = identifier.textContent;
  const source = byId("object-source-id");
  source.hidden = !object?.source && object?.feature_id == null;
  source.textContent = [
    object?.source && "Source " + object.source,
    object?.feature_id != null && (object.source_type === "google_earth" ? "Placemark ID " : "Feature.id ") + object.feature_id,
  ].filter(Boolean).join(" · ");
  source.title = source.textContent;
  selectedMapData(object);
  fitBuilding.disabled = !building?.extent || !showBuildings.checked;
  if (!inventory?.pairing()) workspace?.chooseObject(object ?? null);
  gisEditor?.selected(object);
  inventory?.selected(object);
  mappedRoofs?.fromMap(object?.id, flags[object?.id]?.inventory_id);
}

function selectedMapData(object) {
  const state = flags[object?.id];
  byId("object-roof-details").hidden = !state?.inventory_id;
  byId("object-inventory").textContent = [
    state?.inventory_id && "Inventory " + state.inventory_id,
    state && state.frame_count + " distinct video frames",
    state?.verified && "Verified evidence",
  ].filter(Boolean).join(" · ");
}
function isLinked(id) {
  const group = flags[linkedId]?.inventory_id ?? linkedInventory;
  return id === linkedId || id === linkedGeometry || Boolean(group && group === flags[id]?.inventory_id);
}

function makeBuilding(building) {
  const {label, polygons, id} = building.object;
  const lines = polygons.flatMap((polygon) => polygon.map((ring) =>
    "M" + ring.map((position) => mapPosition(project(position)).join(" ")).join(" L") + " Z"
  ));
  const imported = importedBuildings.has(id);
  const attributes = {
    class: "object", "fill-rule": "evenodd",
    role: "button", tabindex: "0", "aria-label": label, "aria-pressed": String(building === selectedBuilding),
  };
  const shape = imported ? svg("g", {...attributes, class: "object imported-object"})
    : svg("path", {...attributes, d: lines.join(" ")});
  if (imported) {
    const position = (point) => mapPosition(project(point)).join(" ");
    for (const {type, coordinates} of geometryParts(building.object.geometry)) {
      if (type === "Point") shape.append(svg("path", {class: "imported-point", d: "M" + position(coordinates) + " h 0.001"}));
      if (type === "LineString") shape.append(svg("path", {class: "imported-line", d: "M" + coordinates.map(position).join(" L")}));
      if (type === "Polygon") shape.append(svg("path", {d: coordinates.map((ring) =>
        "M" + ring.map(position).join(" L") + " Z").join(" ")}));
    }
  }
  if (localBuildings.has(id)) shape.classList.toggle("local-object", true);
  shape.classList.toggle("inventory-related", relatedIds.has(id));
  const selectedGroup = flags[selectedBuilding?.object.id]?.inventory_id;
  const active = building === selectedBuilding || Boolean(selectedGroup && selectedGroup === flags[id]?.inventory_id);
  shape.classList.toggle("selected", active);
  shape.setAttribute("aria-pressed", String(active));
  shape.classList.toggle("linked", isLinked(id));
  shape.classList.toggle("has-video", Boolean(flags[id]?.video_linked));
  shape.classList.toggle("has-evidence", Boolean(flags[id]?.verified));
  const title = svg("title", {});
  title.textContent = [label, id, building.object.source, building.object.feature_id]
    .filter((value) => value != null).join(" · ");
  shape.append(title);
  onSelect(shape, () => selectObject(building));
  return shape;
}

function filteredBuildings() {
  if (filterCache) return filterCache;
  const representatives = new Map();
  const entries = [...buildings, ...localBuildings.values(), ...importedBuildings.values()];
  const visible = entries.filter(({object, extent}) => extent && (!inventory || inventory.shown(object, flags[object.id])));
  // Prefer an available building footprint over a source point or line.
  const rank = ({object}) => object.polygons.length
    ? (localBuildings.has(object.id) ? 0 : 1)
    : geometryParts(object.geometry).some(({type}) => type === "Polygon") ? 2 : 3;
  for (const entry of visible) {
    const id = entry.object.id;
    const group = flags[id]?.inventory_id;
    if (!group) continue;
    const existing = representatives.get(group);
    if (!existing || rank(entry) < rank(existing) ||
        (rank(entry) === rank(existing) && id < existing.object.id)) representatives.set(group, entry);
  }
  filterCache = {visible, representatives};
  return filterCache;
}

function forgetShape(building, shape) {
  shape.remove();
  objectElements.delete(building);
  objectBadges.get(building)?.remove();
  objectBadges.delete(building);
}

function drawBuildings(viewport, pixelsPerUnit) {
  if (!showBuildings.checked) {
    byId("layer-viewport").textContent = "GIS rendering is turned off.";
    return;
  }
  const {representatives} = filteredBuildings();
  const visible = new Set(visibleBuildings(tree, viewport));
  for (const entry of [...localBuildings.values(), ...importedBuildings.values()]) {
    if (entry.extent && intersects(entry.extent, viewport)) visible.add(entry);
  }
  for (const entry of visible) {
    const data = flags[entry.object.id];
    if ((inventory && !inventory.shown(entry.object, data)) ||
        (data?.inventory_id && representatives.get(data.inventory_id) !== entry)) visible.delete(entry);
  }
  const available = buildings.length + localBuildings.size + importedBuildings.size;
  if (available) byId("layer-viewport").textContent = visible.size
    ? visible.size + " GIS objects in view"
    : "No GIS objects in view. Check source filters and use Fit GIS objects.";
  for (const [building, shape] of objectElements) {
    if (!visible.has(building)) {
      forgetShape(building, shape);
    }
  }
  for (const building of visible) {
    if (!objectElements.has(building)) {
      const shape = makeBuilding(building);
      objectElements.set(building, shape);
      objectGroup.append(shape);
      const data = flags[building.object.id];
      const imported = importedBuildings.has(building.object.id);
      const manual = building.object.id.startsWith("local:");
      if (data?.frame_count || data?.verified || imported || manual) {
        const [left, top, right] = building.extent;
        const badge = svg("text", {x: (left + right) / 2, y: top, class: "gis-map-badge"});
        badge.textContent = [data?.frame_count, data?.verified && "E", imported && "GE", manual && "M"]
          .filter(Boolean).join(" ");
        byId("gis-badges").append(badge);
        objectBadges.set(building, badge);
      }
    }
    const badge = objectBadges.get(building);
    if (badge) {
      badge.setAttribute("font-size", 12 / pixelsPerUnit);
      badge.setAttribute("transform", `rotate(${-mapRotation} ${badge.getAttribute("x")} ${badge.getAttribute("y")})`);
    }
  }
}

workspace?.onLink((id, geometry, inventoryId) => {
  linkedId = id;
  linkedGeometry = geometry;
  linkedInventory = inventoryId;
  objectElements.forEach((shape, building) =>
    shape.classList.toggle("linked", isLinked(building.object.id)));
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
  mapWorld.setAttribute("transform", `rotate(${mapRotation} ${left + width / 2} ${top + height / 2})`);
  const pixelsPerUnit = map.getScreenCTM?.()?.a || 1000 / width;
  gisEditor?.draw(pixelsPerUnit);
  const rect = map.getBoundingClientRect?.();
  const paddingX = Math.max(0, ((rect?.width ?? 0) / pixelsPerUnit - width) / 2);
  const paddingY = Math.max(0, ((rect?.height ?? 0) / pixelsPerUnit - height) / 2);
  const viewport = rotatedBounds([left - paddingX, top - paddingY, left + width + paddingX, top + height + paddingY],
    -mapRotation);
  const layerKey = [...viewport, mapRotation, pixelsPerUnit, showBasemap.checked, showBuildings.checked].join(" ");
  if (layerKey !== layerView) {
    drawTiles(viewport, pixelsPerUnit);
    drawBuildings(viewport, pixelsPerUnit);
    layerView = layerKey;
  }
  zoomIn.disabled = !origin || width <= minViewWidth();
  zoomOut.disabled = !origin || width >= maxViewWidth;
  alignCamera.disabled = !origin || !Number.isFinite(points[selected].gimbal_yaw);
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
let requestedFrame;
function select(index, source) {
  if (switchingFrame) {
    if (source === "timeline" || source === "video") requestedFrame = {index, source};
    slider.value = String(selected);
    player?.pause();
    return;
  }
  if (index < 0 || index >= points.length || index === selected) {
    slider.value = String(Math.max(0, selected));
    return;
  }
  const consent = workspace ? workspace.leave() : true;
  if (consent === true) showFrame(index, source);
  else {
    slider.value = String(selected);
    if (consent === false) {
      player?.pause();
      player?.frame(selected);
      return;
    }
    switchingFrame = true;
    player?.pause();
    consent.then((allowed) => {
      if (allowed) {
        const pending = requestedFrame ?? {index, source};
        showFrame(pending.index, pending.source);
      } else player?.frame(selected);
    }).finally(() => { switchingFrame = false; requestedFrame = null; });
  }
}

function showFrame(index, source) {
  selected = index;
  player?.frame(index, source === "video");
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
  byId("camera-heading").textContent = Number.isFinite(yaw) ? degrees(yaw) + " · Experimental" : "Unavailable";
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
  drawMap();
}

function zoom(factor, anchor) {
  if (!origin) return;
  const [left, top, width, height] = view;
  const [x, y] = anchor ?? [left + width / 2, top + height / 2];
  const newWidth = Math.min(Math.max(maxViewWidth, width), Math.max(minViewWidth(), width * factor));
  const ratio = newWidth / width;
  view = [x + (left - x) * ratio, y + (top - y) * ratio, newWidth, height * ratio];
  drawMap();
}

let drag = null;
let suppressPointerClick = false;
function pointerPosition(event) {
  const matrix = mapWorld.getScreenCTM();
  if (!matrix) return null;
  const point = map.createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  const result = point.matrixTransform(matrix.inverse());
  return [result.x, result.y];
}
map.addEventListener("wheel", (event) => {
  if (!origin || drag || event.ctrlKey || !event.deltaY) return;
  const anchor = pointerPosition(event);
  if (!anchor) return;
  event.preventDefault();
  zoom(event.deltaY < 0 ? 0.8 : 1.25, anchor);
}, {passive: false});
map.addEventListener("pointerdown", (event) => {
  if (gisEditor?.startVertex(event)) return;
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
  const [worldX, worldY] = rotateVector([dx, dy], -mapRotation);
  view = [left - worldX / drag.scale, top - worldY / drag.scale, width, height];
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

function fitExtent(extent) {
  const [left, top, right, bottom] = rotatedBounds(extent, mapRotation);
  const width = Math.max(minViewWidth(), (right - left) * 1.35, (bottom - top) * 1.35 / 0.65);
  const height = width * 0.65;
  view = [(left + right - width) / 2, (top + bottom - height) / 2, width, height];
  drawMap();
}

function updateLayers() {
  basemapGroup.setAttribute("visibility", showBasemap.checked ? "visible" : "hidden");
  objectGroup.toggleAttribute("hidden", !showBuildings.checked);
  byId("gis-badges").toggleAttribute("hidden", !showBuildings.checked);
  byId("route").toggleAttribute("hidden", !showFlight.checked);
  fitBuilding.disabled = !selectedBuilding?.extent || !showBuildings.checked;
  drawMap();
}

for (const toggle of [showBasemap, showBuildings, showFlight, showCamera]) {
  toggle.addEventListener("change", updateLayers);
}
slider.max = String(points.length - 1);
slider.disabled = points.length === 1;
slider.addEventListener("input", () => select(Number(slider.value), "timeline"));
previous.addEventListener("click", () => select(selected - 1));
next.addEventListener("click", () => select(selected + 1));
zoomIn.addEventListener("click", () => zoom(0.625));
zoomOut.addEventListener("click", () => zoom(1.6));
function orientMap(angle, aligned = false) {
  mapRotation = angle;
  byId("map-north-arrow").setAttribute("transform", `rotate(${angle} 12 12)`);
  northUp.setAttribute("aria-pressed", String(!aligned));
  byId("map-orientation-status").textContent = aligned ? degrees(-angle) + " up · Experimental" : "North up";
  drawMap();
}
alignCamera.addEventListener("click", () => {
  const yaw = points[selected]?.gimbal_yaw;
  if (!Number.isFinite(yaw) || !window.confirm("Align using the experimental gimbal yaw? Its geographic reference is unverified.")) return;
  orientMap(-normalize(yaw), true);
});
northUp.addEventListener("click", () => orientMap(0));
fit.addEventListener("click", () => {
  const extra = [...localBuildings.values(), ...importedBuildings.values()].map(({extent}) => extent).filter(Boolean);
  if (extra.length || mapRotation) fitExtent(extentOf(corners([[0, 0, 1000, 650], ...extra])));
  else {
    view = initialView;
    drawMap();
  }
});
fitFlight.addEventListener("click", () => {
  if (mapped) fitExtent([...mapPosition(flightBounds.slice(0, 2)), ...mapPosition(flightBounds.slice(2))]);
});
byId("fit-gis").addEventListener("click", () => {
  const {visible, representatives} = filteredBuildings();
  const extents = visible.filter((entry) => {
    const group = flags[entry.object.id]?.inventory_id;
    return !group || representatives.get(group) === entry;
  }).map(({extent}) => extent);
  if (extents.length) {
    showBuildings.checked = true;
    updateLayers();
    fitExtent(extentOf(corners(extents)));
  } else byId("layer-viewport").textContent = "Enable a GIS source with geometry to fit it.";
});
fitBuilding.addEventListener("click", () => {
  if (selectedBuilding?.extent) fitExtent(selectedBuilding.extent);
});
const resetMap = byId("map-reset");
resetMap.disabled = !origin;
resetMap.addEventListener("click", () => {
  for (const toggle of [showBasemap, showBuildings, showFlight, showCamera]) {
    if (!toggle.disabled) toggle.checked = true;
  }
  view = initialView;
  orientMap(0);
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
if (workspace && window.createGisEditor) {
  gisEditor = window.createGisEditor({
    map, svg, basemap, hasOrigin: () => Boolean(origin), localObjects: local_objects, pointerPosition,
    toMap: (point) => mapPosition(project(point)),
    fromMap: ([x, y]) => {
      const lon = origin[0] + ((x - 500) * scale + (minX + maxX) / 2) / (longitudeScale * 111195);
      return [((lon + 540) % 360) - 180, origin[1] - ((y - 325) * scale + (minY + maxY) / 2) / 111195];
    },
    dragged: () => suppressPointerClick,
    select: (id) => {
      if (!id && !showBuildings.disabled && !showBuildings.checked) {
        showBuildings.checked = true;
        updateLayers();
      }
      selectObject(localBuildings.get(id) ?? null);
    },
    saved: (object) => {
      localBuildings.set(object.id, localBuilding(object));
      updateCounts();
      if (object.polygons.length) {
        showBuildings.disabled = false;
        showBuildings.checked = true;
      }
      layerView = null;
      updateLayers();
      selectObject(localBuildings.get(object.id));
    },
  });
}
if (workspace && window.createInventoryPanel) {
  const lookup = new Map(buildings.map((entry) => [entry.object.id, entry]));
  const find = (id) => importedBuildings.get(id) ?? localBuildings.get(id) ?? lookup.get(id);
  function setFlags(incoming) {
    if (JSON.stringify(flags) === JSON.stringify(incoming)) return;
    flags = incoming;
    filterCache = null;
    selectedMapData(selectedBuilding?.object);
    workspace.mapGroups(flags);
    for (const [entry, shape] of objectElements) forgetShape(entry, shape);
    layerView = null;
  }
  let flagRequest = 0;
  async function refreshFlags() {
    const request = ++flagRequest;
    try {
      const response = await fetch("/gis-state");
      if (!response.ok) return;
      const state = await response.json();
      if (flagRequest !== request) return;
      setFlags(state.flags);
      drawMap();
    } catch {
      // The persisted frame remains available if a layer refresh fails.
    }
  }
  mappedRoofs = window.createMappedRoofs?.(workspace, (ids) => {
    const available = ids.map(find).filter(Boolean);
    const entry = available.find((item) => objectElements.has(item)) ?? available[0];
    selectObject(entry ?? null);
    if (entry?.extent) fitExtent(entry.extent);
  }, select);
  workspace.onPersist(() => { refreshFlags(); mappedRoofs?.refresh(); });
  workspace.mapGroups(flags);
  inventory = window.createInventoryPanel({
    imports: earth_objects,
    selectionDetails: (detail) => workspace.selectionDetails(detail),
    flagsChanged: () => { refreshFlags(); mappedRoofs?.refresh(); },
    applyState: (state, fitImport = false) => {
      flagRequest++;
      setFlags(state.flags);
      const incoming = state.imported;
      const located = incoming.filter((obj) => obj.geometry);
      if (!origin && located.length) {
        origin = vertices(located[0].geometry).next().value;
        longitudeScale = longitudeRatio(origin);
        [minX, minY, maxX, maxY] = extentOf(located.flatMap((obj) => Array.from(vertices(obj.geometry), project)));
        scale = mapScale();
        byId("map-empty").hidden = true;
        fit.disabled = resetMap.disabled = false;
      }
      const previousId = selectedBuilding?.object.id;
      localBuildings.clear();
      for (const object of state.manual) localBuildings.set(object.id, localBuilding(object));
      gisEditor?.replaceObjects(state.manual);
      importedBuildings.clear();
      for (const object of incoming) importedBuildings.set(object.id, localBuilding(object));
      workspace.addLabels([...incoming, ...state.manual]);
      updateCounts();
      if (fitImport && located.length) {
        byId("inventory-imported").checked = true;
        showBuildings.checked = true;
        fitExtent(extentOf(corners([...importedBuildings.values()].flatMap(({extent}) => extent ? [extent] : []))));
      }
      if (previousId) selectObject(find(previousId) ?? null);
      layerView = null;
      updateLayers();
      mappedRoofs?.refresh();
    },
    select: (id) => selectObject(find(id) ?? null),
    chooseGeometry: (id, geometry) => {
      const imported = importedBuildings.get(id)?.object;
      const other = find(geometry)?.object;
      if (!imported || !other?.polygons.length) return false;
      workspace.chooseObject(imported, other);
      return true;
    },
    focus: (id) => {
      const extent = find(id)?.extent;
      if (extent) fitExtent(extent);
    },
    refresh: () => { filterCache = layerView = null; drawMap(); },
    highlight: (ids) => {
      relatedIds = new Set(ids);
      objectElements.forEach((element, entry) =>
        element.classList.toggle("inventory-related", relatedIds.has(entry.object.id)));
    },
  });
}
if (playback && typeof window !== "undefined") {
  player = window.createPlayback(playback, frame_times_ms?.map((time) => time / 1000)
    ?? points.map(({seconds}) => seconds), select);
}
select(0);

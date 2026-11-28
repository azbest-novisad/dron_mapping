const byId = (id) => document.getElementById(id);
const {points, objects, warnings, report_available, reversal_summary, video_available} =
  JSON.parse(byId("preview-data").textContent);
const map = byId("map");
const markers = byId("markers");
const heading = byId("heading");
const slider = byId("timeline");
const previous = byId("previous");
const next = byId("next");
const zoomIn = byId("zoom-in");
const zoomOut = byId("zoom-out");
const fit = byId("fit");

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
const origin = firstPoint ? [firstPoint.longitude, firstPoint.latitude] : objects[0]?.polygons[0][0][0];
const longitudeScale = origin && Math.max(0.000001, Math.cos(origin[1] * Math.PI / 180));

function project([lon, lat]) {
  const delta = ((lon - origin[0] + 540) % 360) - 180;
  return [delta * longitudeScale * 111195, (origin[1] - lat) * 111195];
}

const positions = points.map((point) => point.latitude === null ? null : project([point.longitude, point.latitude]));
const footprints = objects.map(({polygons}) => polygons.map((polygon) => polygon.map((ring) => ring.map(project))));

let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
function includePosition([x, y]) {
  minX = Math.min(minX, x);
  maxX = Math.max(maxX, x);
  minY = Math.min(minY, y);
  maxY = Math.max(maxY, y);
}
positions.filter(Boolean).forEach(includePosition);
for (const footprint of footprints) {
  for (const polygon of footprint) {
    for (const ring of polygon) ring.forEach(includePosition);
  }
}
const scale = origin ? Math.max((maxX - minX) / 830, (maxY - minY) / 485, 0.005) : 1;
function mapPosition([x, y]) {
  return [500 + (x - (minX + maxX) / 2) / scale, 325 + (y - (minY + maxY) / 2) / scale];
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
let view = [0, 0, 1000, 650];
const mapped = coordinates.filter(Boolean).length;
byId("map-status").textContent = mapped + " of " + points.length + " time points mapped";
byId("map-empty").hidden = Boolean(origin);
fit.disabled = !origin;

function onSelect(element, action) {
  element.addEventListener("click", action);
  element.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      action();
    }
  });
}

let selectedObject = null;
const objectElements = footprints.map((footprint, index) => {
  const label = objects[index].label;
  const lines = footprint.flatMap((polygon) => polygon.map((ring) =>
    "M" + ring.map(mapPosition).map((position) => position.join(" ")).join(" L") + " Z"
  ));
  const shape = svg("path", {
    class: "object", d: lines.join(" "), "fill-rule": "evenodd",
    role: "button", tabindex: "0", "aria-label": label, "aria-pressed": "false",
  });
  const title = svg("title", {});
  title.textContent = label;
  shape.append(title);
  onSelect(shape, () => {
    selectedObject?.classList.toggle("selected", false);
    selectedObject?.setAttribute("aria-pressed", "false");
    selectedObject = shape;
    shape.classList.toggle("selected", true);
    shape.setAttribute("aria-pressed", "true");
    byId("object-status").textContent = label;
  });
  return shape;
});
for (const shape of objectElements) byId("objects").append(shape);
byId("object-status").textContent = objects.length ? "Select a building on the map." : "No object layers loaded.";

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

function drawMap() {
  const [left, top, width, height] = view;
  map.setAttribute("viewBox", view.join(" "));
  zoomIn.disabled = !origin || width <= 125;
  zoomOut.disabled = !origin || width >= 4000;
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
      byId("frame-image").replaceChildren(image);
      byId("frame-status").textContent = "Requested video time " + time;
    } else {
      byId("frame-status").textContent = "Frame unavailable at " + time + ".";
    }
  }
  image.addEventListener("load", () => finish(true));
  image.addEventListener("error", () => finish(false));
  image.src = "/frames/" + index + ".jpg";
}

function select(index) {
  if (index < 0 || index >= points.length || index === selected) return;
  selected = index;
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

function zoom(factor) {
  const [left, top, width, height] = view;
  const ratio = Math.min(4000, Math.max(125, width * factor)) / width;
  view = [left + width * (1 - ratio) / 2, top + height * (1 - ratio) / 2, width * ratio, height * ratio];
  drawMap();
}

let drag = null;
map.addEventListener("pointerdown", (event) => {
  if (!origin || event.button !== 0 || drag || event.target.closest(".marker, .object")) return;
  const matrix = map.getScreenCTM();
  if (!matrix) return;
  map.setPointerCapture(event.pointerId);
  drag = {id: event.pointerId, x: event.clientX, y: event.clientY, view, scale: matrix.a};
  map.classList.add("dragging");
});
map.addEventListener("pointermove", (event) => {
  if (!drag || event.pointerId !== drag.id) return;
  const [left, top, width, height] = drag.view;
  view = [left - (event.clientX - drag.x) / drag.scale, top - (event.clientY - drag.y) / drag.scale, width, height];
  drawMap();
});
map.addEventListener("lostpointercapture", (event) => {
  if (!drag || event.pointerId !== drag.id) return;
  drag = null;
  map.classList.remove("dragging");
});

slider.max = String(points.length - 1);
slider.disabled = points.length === 1;
slider.addEventListener("input", () => select(Number(slider.value)));
previous.addEventListener("click", () => select(selected - 1));
next.addEventListener("click", () => select(selected + 1));
zoomIn.addEventListener("click", () => zoom(0.625));
zoomOut.addEventListener("click", () => zoom(1.6));
fit.addEventListener("click", () => {
  view = [0, 0, 1000, 650];
  drawMap();
});
byId("report-status").textContent = report_available
  ? (warnings.length ? "" : "The report contains no warnings.")
  : "Synchronization report unavailable.";
for (const warning of warnings) {
  const item = document.createElement("li");
  item.textContent = warning;
  byId("warnings").append(item);
}
byId("reversal-summary").textContent = reversal_summary ?? "";
select(0);

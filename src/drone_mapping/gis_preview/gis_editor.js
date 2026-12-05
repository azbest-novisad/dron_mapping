"use strict";

window.createGisEditor = function ({
  map, svg, basemap, hasOrigin, localObjects, pointerPosition, toMap, fromMap, dragged, select, saved,
}) {
  const field = (name) => document.getElementById("gis-" + name);
  const objects = new Map(localObjects.map((object) => [object.id, object]));
  const layer = field("draft");
  let current, draft, vertex, saving = false, vertexGesture = false;
  let undo = [], redo = [];
  const message = (text) => { field("message").textContent = text; };

  function draw(scale = map.getScreenCTM()?.a || 1) {
    if (!draft) {
      layer.replaceChildren();
      return;
    }
    const points = draft.ring.map(toMap);
    const outline = svg(points.length >= 3 ? "polygon" : "polyline", {points: points.join(" ")});
    layer.replaceChildren(outline, ...points.map(([cx, cy], index) =>
      svg("circle", {cx, cy, r: 6 / scale, "data-vertex": index})));
  }

  function refresh() {
    const editing = Boolean(draft);
    field("fields").hidden = !editing;
    field("fields").disabled = saving;
    for (const name of ["add", "select", "local"]) field(name).disabled = editing;
    field("edit").disabled = editing || !objects.has(current?.id);
    field("undo").disabled = !undo.length || Boolean(vertex);
    field("redo").disabled = !redo.length || Boolean(vertex);
    field("save").disabled = !draft || draft.ring.length < 3 || Boolean(vertex);
    field("pending").hidden = Boolean(draft?.ring.length || current?.polygons?.length && draft?.id);
    field("pending").disabled = Boolean(vertex);
    draw();
  }

  function list() {
    field("local").replaceChildren(new Option("Choose a local object", ""), ...Array.from(objects.values(),
      ({id, label}) => new Option(label + " · " + id.slice(6, 14) + "…", id)));
    field("local").value = objects.has(current?.id) ? current.id : "";
  }

  function begin(object) {
    const ring = object?.polygons[0]?.[0].slice(0, -1) ?? [];
    draft = {id: object?.id ?? null, revision: object?.revision ?? 0, ring};
    undo = [];
    redo = [];
    field("type").value = object?.object_type ?? "auxiliary";
    field("quality").value = basemap ? object?.geometry_status ?? "approximate" : "approximate";
    field("operator").value = object?.operator ?? field("operator").value;
    field("evidence").value = object?.evidence ?? "";
    message(basemap ? "" : "No georeferenced orthophoto. Save an approximate outline or a location pending record.");
    refresh();
  }

  function change(ring, previous = draft.ring) {
    undo.push(previous);
    redo = [];
    draft.ring = ring;
    refresh();
  }

  function restore(from, to) {
    to.push(draft.ring);
    draft.ring = from.pop();
    refresh();
  }

  async function save(pending) {
    const operator = field("operator");
    if (!operator.value.trim()) {
      message("Enter the operator name or identifier.");
      operator.focus();
      return;
    }
    saving = true;
    refresh();
    try {
      const response = await fetch("/gis-objects", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({...draft, ring: pending ? null : draft.ring, operator: operator.value,
          object_type: field("type").value, evidence: field("evidence").value,
          geometry_status: pending ? "approximate" : field("quality").value}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Request failed.");
      draft = null;
      objects.set(result.id, result);
      saved(result);
      message("Local GIS object saved.");
    } catch (error) {
      message("Save failed. " + error.message);
    } finally {
      saving = false;
      refresh();
    }
  }

  field("editor").hidden = false;
  field("quality").disabled = !basemap;
  field("select").onclick = () => {
    select(null);
    message("Select a building on the map or from the local object list.");
  };
  field("local").onchange = (event) => select(event.target.value);
  field("add").onclick = () => begin();
  field("edit").onclick = () => begin(current);
  field("cancel").onclick = () => {
    draft = null;
    message("");
    refresh();
  };
  field("undo").onclick = () => restore(undo, redo);
  field("redo").onclick = () => restore(redo, undo);
  field("save").onclick = () => save(false);
  field("pending").onclick = () => save(true);
  map.addEventListener("click", (event) => {
    if (!draft) return;
    event.stopImmediatePropagation();
    if (!hasOrigin() || saving || vertexGesture || dragged() || event.target.closest("[data-vertex]")) return;
    const point = pointerPosition(event);
    if (point && draft.ring.length < 500) change([...draft.ring, fromMap(point)]);
  }, true);
  map.addEventListener("keydown", (event) => {
    if (draft && ["Enter", " "].includes(event.key)) event.stopImmediatePropagation();
  }, true);
  map.addEventListener("pointermove", (event) => {
    if (vertex?.id !== event.pointerId) return;
    if (Math.hypot(event.clientX - vertex.x, event.clientY - vertex.y) < 2 && draft.ring === vertex.previous) return;
    const point = pointerPosition(event);
    if (!point) return;
    draft.ring = draft.ring.map((item, index) => index === vertex.index ? fromMap(point) : item);
    draw();
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
    map.addEventListener(name, (event) => {
      if (vertex?.id !== event.pointerId) return;
      const {previous} = vertex;
      vertex = null;
      if (name !== "pointerup") draft.ring = previous;
      if (draft.ring !== previous) change(draft.ring, previous);
      else refresh();
    });
  }
  // A captured vertex click targets the SVG after release. Consume that click.
  map.addEventListener("pointerdown", () => { vertexGesture = false; }, true);
  window.addEventListener("beforeunload", (event) => {
    if (draft) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  list();
  refresh();
  return {
    draw,
    replaceObjects(incoming) {
      objects.clear();
      for (const item of incoming) objects.set(item.id, item);
      list();
      refresh();
    },
    selected(object) {
      current = object;
      list();
      refresh();
    },
    startVertex(event) {
      const index = event.target.getAttribute("data-vertex");
      if (!draft || saving || event.button !== 0 || index === null) return false;
      vertexGesture = true;
      vertex = {id: event.pointerId, index: Number(index), previous: draft.ring, x: event.clientX, y: event.clientY};
      map.setPointerCapture(event.pointerId);
      refresh();
      return true;
    },
  };
};

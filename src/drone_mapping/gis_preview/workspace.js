"use strict";

function photoPixel(view, [x, y]) {
  return [(x - view.x) / view.scale, (y - view.y) / view.scale];
}

function photoZoom(view, anchor, scale) {
  const [x, y] = photoPixel(view, anchor);
  return {x: anchor[0] - x * scale, y: anchor[1] - y * scale, scale};
}

function photoRotation(turn, width, height) {
  return [
    [1, 0, 0, 1, 0, 0], [0, 1, -1, 0, height, 0],
    [-1, 0, 0, -1, width, height], [0, -1, 1, 0, 0, width],
  ][turn];
}

function photoScreen(view, [a, b, c, d, e, f], [x, y]) {
  return [view.x + (a * x + c * y + e) * view.scale, view.y + (b * x + d * y + f) * view.scale];
}

function photoOriginal(view, [a, b, c, d, e, f], position) {
  const [x, y] = photoPixel(view, position);
  return [a * (x - e) + b * (y - f), c * (x - e) + d * (y - f)];
}

function createAnnotationEditor(objects, recordingId, frameTimes, frameRotation, compass = () => {}) {
  const defaultTurn = Number.isFinite(frameRotation) && frameRotation % 90 === 0 ? frameRotation / 90 : 3;
  const get = (id) => document.getElementById(id);
  const root = get("annotation-editor");
  const canvas = get("annotation-canvas");
  const ctx = canvas.getContext("2d");
  const status = (message, tone = "neutral") => {
    const output = get("annotation-status");
    output.textContent = message;
    output.setAttribute("data-tone", tone);
  };
  const labels = new Map(objects.map(({id, label}) => [id, label]));
  const field = (id) => get("roof-" + id);
  const defaultMaterial = "visually_suspected_fibre_cement";
  let image, index, revision, records = [], saved = "[]", selected = null;
  let pending = null, saving = null, ready = false, candidate = null, outline = null, drag = null, pan = false;
  let outlineId, outlineMaterial, linkChanged = () => {};
  let lastSelection = null, selectionChanged = () => {};
  let canonical = null;
  let roofLinks = {}, roofSelection = () => {};
  let editing = null, persisted = () => {}, savedFrameChanged = () => {};
  let mapGroups = {};
  let linkReferences = new Map();
  let savedLinks = new Map();
  let undo = [], redo = [], outlineRedo = [], view, size;
  let fitting = true;
  let turn = defaultTurn;
  get("photo-rotation").textContent = turn * 90 + "°";
  const matrix = () => photoRotation(turn, image.naturalWidth, image.naturalHeight);
  const orientedSize = () => turn % 2
    ? [image.naturalHeight, image.naturalWidth] : [image.naturalWidth, image.naturalHeight];
  root.hidden = false;
  get("annotation-list").hidden = false;
  field("link-workflow").hidden = false;
  field("legend").hidden = false;

  const current = () => records.find(({id}) => id === selected);
  const snapshot = () => ({records, selected});
  const dirty = () => JSON.stringify(records) !== saved;
  const active = () => ready && !pending && !drag;
  const number = (position) => "#" + String(position + 1).padStart(2, "0");

  function draw() {
    if (!image || !view) return;
    const ratio = window.devicePixelRatio || 1;
    const [width, height] = size;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.translate(view.x, view.y);
    ctx.scale(view.scale, view.scale);
    ctx.transform(...matrix());
    ctx.drawImage(image, 0, 0, image.naturalWidth, image.naturalHeight);
    function trace(points, closed, highlight, unlinked = false) {
      if (!points.length) return;
      ctx.beginPath();
      points.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
      ctx.lineWidth = 2 / view.scale;
      ctx.setLineDash(unlinked ? [6 / view.scale, 4 / view.scale] : []);
      ctx.strokeStyle = highlight ? "#ffdd73" : "#6cf5e0";
      if (closed) {
        ctx.closePath();
        ctx.fillStyle = highlight ? "#ffdd7340" : "#6cf5e038";
        ctx.fill();
      }
      ctx.stroke();
      ctx.setLineDash([]);
      if (highlight) for (const [x, y] of points) {
        ctx.beginPath();
        ctx.arc(x, y, 4 / view.scale, 0, 2 * Math.PI);
        ctx.fillStyle = "#ffdd73";
        ctx.fill();
      }
    }
    for (const record of records) {
      trace(record.polygon, true, record.id === selected, savedLinks.get(record.id)?.link_status !== "confirmed");
    }
    if (outline) trace(outline, false, true);
    if (ctx.fillText && records.length) {
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.font = "bold 12px system-ui";
      records.forEach((record, i) => {
        const [x, y] = photoScreen(view, matrix(), record.polygon[0]);
        const left = Math.max(0, Math.min(width - 32, x + 8));
        const top = Math.max(0, Math.min(height - 18, y - 22));
        ctx.fillStyle = record.id === selected ? "#ffc100" : "#18283b";
        ctx.fillRect(left, top, 32, 18);
        ctx.fillStyle = record.id === selected ? "#211900" : "#fff";
        ctx.fillText(number(i), left + 4, top + 13);
      });
      ctx.translate(view.x, view.y);
      ctx.scale(view.scale, view.scale);
      ctx.transform(...matrix());
    }
  }

  function refresh() {
    get("frame-audit-unsaved").hidden = !(outline || dirty());
    if (selected !== lastSelection) {
      lastSelection = selected;
      candidate = canonical = null;
      selectionChanged();
    }
    const record = current();
    const canEdit = active();
    get("annotation-controls").disabled = !image;
    field("new").disabled = !canEdit || Boolean(outline || editing);
    field("cancel").disabled = !canEdit || !(outline || editing);
    field("cancel").textContent = editing ? "Cancel edit" : "Cancel outline";
    field("edit").disabled = !canEdit || !record || Boolean(outline || editing);
    field("change").disabled = !canEdit || !record || Boolean(outline || editing);
    field("undo").disabled = !canEdit || (outline ? !outline.length : !undo.length);
    field("redo").disabled = !canEdit || (outline ? !outlineRedo.length : !redo.length);
    for (const name of ["delete", "review"]) field(name).disabled = !canEdit || !record || Boolean(outline);
    field("material").disabled = !canEdit || (!outline && !record);
    field("propose").disabled = field("confirm").disabled = !canEdit || !record || !candidate || Boolean(outline);
    field("unlink").disabled = !canEdit || !record?.gis_object_id || Boolean(outline);
    field("save").disabled = !canEdit || (outline ? outline.length < 3 : !dirty());
    field("reload").disabled = index === undefined || Boolean(pending || drag);
    const list = field("select");
    list.disabled = !canEdit || Boolean(outline || editing);
    list.replaceChildren(new Option("Select an outline", ""));
    records.forEach((entry, i) => list.add(new Option(number(i), entry.id)));
    list.value = selected ?? "";
    field("material").value = outline ? outlineMaterial : record?.material ?? "unknown";
    field("review").value = record?.review_status ?? "draft";
    const linked = record?.gis_object_id;
    const geometry = record?.gis_geometry_id;
    const reference = linkReferences.get(record?.id);
    const roof = roofLinks[record?.id];
    const inventory = mapGroups[linked]?.inventory_id ?? reference?.inventory_id;
    const savedLink = savedLinks.get(record?.id);
    const pendingLink = savedLink?.gis_object_id !== linked || savedLink?.gis_geometry_id !== geometry
      || savedLink?.link_status !== record?.link_status;
    const shownLink = record?.link_status === "proposed" ? record : savedLink;
    const shownId = shownLink?.gis_object_id;
    const shownGeometry = shownLink?.gis_geometry_id;
    const linkLabel = !shownId ? "No GIS link" : shownLink.link_status === "confirmed"
      ? "Linked GIS object" : "Suggested candidate (not confirmed)";
    const selectedOnMap = candidate && (candidate.id !== shownId || candidate.geometry?.id !== shownGeometry);
    const linkStatus = [
      shownId ? [linkLabel, labels.get(shownId), shownId].filter(Boolean).join(" · ") : linkLabel,
      shownId === savedLink?.gis_object_id && reference?.feature_id != null && "Feature ID " + reference.feature_id,
      shownGeometry && "GIS geometry " + shownGeometry,
      shownGeometry === savedLink?.gis_geometry_id && reference?.geometry_reference?.feature_id != null
        && "Geometry feature ID " + reference.geometry_reference.feature_id,
      selectedOnMap && ["Selected GIS object (not yet linked)", candidate.label, candidate.feature_id,
        candidate.id].filter((value) => value != null).join(" · "),
      selectedOnMap && candidate.geometry && "Selected geometry " + candidate.geometry.id,
      selectedOnMap && candidate.geometry?.feature_id != null
        && "Selected geometry feature ID " + candidate.geometry.feature_id,
      pendingLink && "GIS link change pending save",
    ].filter(Boolean).join(" · ");
    const gisConfirmed = savedLink?.link_status === "confirmed";
    const unchangedSource = gisConfirmed && !pendingLink && candidate?.id === savedLink.gis_object_id &&
      candidate.geometry?.id === savedLink.gis_geometry_id;
    if (unchangedSource) field("confirm").disabled = true;
    const assignedInventory = roof?.object ?? (gisConfirmed ? mapGroups[savedLink.gis_object_id]?.inventory_id : null);
    const step = !savedLink || outline ? 1 : pendingLink || !gisConfirmed ? 2 : !assignedInventory ? 3 : !roof ? 4 : 5;
    const next = [
      outline ? "Finish and save the outline." : "Select a saved outline or draw and save a new one.",
      pendingLink ? "Save the GIS change." + (record?.link_status === "proposed" ? " Confirm the candidate when verified." : "")
        : candidate ? "Check the selected GIS ID, then confirm and save."
          : "Select the GIS object on the map or find it by ID.",
      "Check the canonical inventory building for the confirmed GIS source.",
      "Check the physical roof and assign this outline to a roof section.",
      "This outline is assigned. Review the recording audit or select another outline.",
    ][step - 1];
    field("next-action").textContent = "Step " + step + " · " + next;
    roofSelection({step, gisConfirmed,
      ready: Boolean(record && canEdit && !outline && !editing && !dirty()),
      roof, annotation: record?.id, inventory: gisConfirmed ? inventory : null,
      source: gisConfirmed ? savedLink.gis_object_id : null,
      recording: recordingId, time: frameTimes[index]});
    if (savedLink?.link_status === "confirmed") {
      linkChanged(savedLink.gis_object_id, savedLink.gis_geometry_id,
        mapGroups[savedLink.gis_object_id]?.inventory_id ?? reference?.inventory_id);
    } else linkChanged();
    field("legend-summary").textContent = record
      ? number(records.indexOf(record)) + " · Annotation " + record.id.slice(0, 8) : "No annotation selected";
    field("states").hidden = !record;
    const suggestion = record?.link_status === "proposed";
    const states = [
      ["saved", savedLink ? "Video annotation saved" : "Video annotation unsaved", savedLink && "saved"],
      ["suggestion", suggestion
        ? "GIS candidate suggested" + (pendingLink ? " · pending save" : "") : "No GIS suggestion",
        suggestion && "suggested"],
      ["confirmed", gisConfirmed ? "GIS link confirmed" + (pendingLink ? " · change pending save" : "")
        : record?.link_status === "confirmed" ? "GIS confirmation pending save" : "GIS link unconfirmed",
        gisConfirmed && "confirmed"],
      ["inventory", assignedInventory ? "Inventory assigned" : "Inventory unassigned", assignedInventory && "inventory"],
      ["section", roof ? "Roof section assigned" : "Roof section unassigned", roof && "section"],
    ];
    for (const [name, label, state] of states) {
      field("state-" + name).textContent = label;
      field("state-" + name).setAttribute("data-state", state || "");
    }
    field("legend-details").hidden = !record;
    field("legend-ids").textContent = record
      ? ["Frame-local annotation number " + number(records.indexOf(record)), "Annotation UUID " + record.id,
        linked && "Source GIS ID " + linked,
        shownId === savedLink?.gis_object_id && reference?.feature_id != null && "Feature ID " + reference.feature_id,
        geometry && "GIS geometry " + geometry,
        candidate && "Selected map GIS ID " + candidate.id,
        assignedInventory && "Canonical InventoryObject UUID " + assignedInventory,
        roof && "RoofSection UUID " + roof.section]
        .filter(Boolean).join("\n") : "";
    field("link").textContent = linkStatus;
    field("link").setAttribute("data-state", shownLink?.link_status ?? "unlinked");
    field("link").title = field("link").textContent;
    const existing = inventory;
    const inventoryId = canonical?.inventory_id;
    const conflicts = canonical?.canonical_candidates ?? [];
    const workflow = field("link-canonical");
    workflow.textContent = [
      existing && "Saved inventory ID " + existing,
      inventoryId && "Selected inventory ID " + inventoryId,
      canonical && !inventoryId && "Selected GIS source has no canonical inventory object.",
      conflicts.length && "Other candidates for manual review: " + conflicts.join(", "),
    ].filter(Boolean).join(" · ");
    workflow.title = workflow.textContent;
    const linkedToInventory = unchangedSource && inventoryId && existing === inventoryId;
    field("link-object").textContent = linkedToInventory ? "Already linked"
      : !inventoryId && canonical ? "Create inventory object and link"
      : linked ? "Change link" : "Link annotation to object";
    field("link-object").disabled = !canEdit || Boolean(outline) || !linkReferences.has(record?.id) || !canonical ||
      Boolean(linkedToInventory);
    field("unlink-object").disabled = !canEdit || Boolean(outline) || !linked || !linkReferences.has(record?.id);
    draw();
  }

  function fit(actual = false) {
    if (!image) return;
    size = [canvas.clientWidth, canvas.clientHeight];
    const [width, height] = size;
    fitting = !actual;
    const [photoWidth, photoHeight] = orientedSize();
    const scale = actual ? 1 : Math.min(width / photoWidth, height / photoHeight);
    if (!scale) return;
    view = {scale, x: (width - photoWidth * scale) / 2,
      y: (height - photoHeight * scale) / 2};
    draw();
  }

  function change(next, id = selected, previous = snapshot()) {
    undo.push(previous);
    redo = [];
    records = next;
    selected = id;
    status(dirty() ? "Unsaved changes." : "Saved version.");
    refresh();
  }

  function restore(from, to) {
    if (!from.length) return;
    to.push(snapshot());
    ({records, selected} = from.pop());
    status(dirty() ? "Unsaved changes." : "Saved version.");
    refresh();
  }

  function update(fields) {
    if (!active() || !current() || outline) return;
    change(records.map((entry) => entry.id === selected ? {...entry, ...fields} : entry));
  }

  async function request(save, additions = null, action = null, roofAction = null) {
    if (pending || index === undefined) return false;
    const controller = new AbortController();
    const operation = {controller};
    pending = operation;
    refresh();
    status(save ? "Saving annotations…" : "Loading saved annotations…");
    let timer;
    try {
      const deadline = new Promise((_, reject) => {
        timer = setTimeout(() => {
          reject(new Error("Request timed out. Retry or reload the saved frame before navigating."));
          controller.abort();
        }, 8000);
      });
      const within = (value) => Promise.race([value, deadline]);
      const url = "/annotations/" + index;
      const options = save ? {
        signal: controller.signal,
        method: "POST", headers: {"Content-Type": "application/json",
          "X-Workspace-Frame": recordingId + "/" + frameTimes[index]},
        body: JSON.stringify({revision, annotations: additions ? [...records, additions] : records,
          ...(action ? {link_action: action} : {}), ...(roofAction ? {roof_action: roofAction} : {})}),
      } : {signal: controller.signal};
      let response = await within(fetch(url, options));
      let result = await within(response.json());
      if (save && response.status === 400 && result.error === "Load the frame before saving") {
        const frame = await within(fetch("/frames/" + index + ".jpg", {signal: controller.signal}));
        if (!frame.ok) throw new Error("Frame unavailable. Keep this tab open and retry.");
        await within(frame.blob());
        response = await within(fetch(url, options));
        result = await within(response.json());
      }
      if (pending !== operation) return false;
      if (!response.ok) throw new Error(result.error || "Request failed.");
      if (additions) {
        undo.push(snapshot());
        redo = [];
        outline = null;
        selected = additions.id;
      }
      revision = result.revision;
      roofLinks = result.roof_links ?? {};
      linkReferences = new Map(result.annotations.map(({id, gis_reference}) => [id, gis_reference]));
      records = result.annotations.map(({id, polygon, material, review_status, gis_object_id, link_status, gis_geometry_id}) =>
        ({id, polygon, material, review_status, gis_object_id, link_status,
          ...(gis_geometry_id ? {gis_geometry_id} : {})}));
      saved = JSON.stringify(records);
      savedLinks = new Map(records.map((record) => [record.id, record]));
      if (!current()) selected = records[0]?.id ?? null;
      if (!save) {
        outline = null;
        undo = [];
        redo = [];
      }
      editing = null;
      ready = true;
      if (action?.source && candidate?.id === action.source && canonical) {
        canonical = {...canonical, inventory_id: linkReferences.get(action.annotation)?.inventory_id};
      }
      status(save ? "Annotations saved." : "Saved annotations loaded.", save ? "success" : "neutral");
      savedFrameChanged(index);
      if (save) persisted();
      return true;
    } catch (error) {
      if (pending === operation) status((save ? "Save failed. " : "Load failed. ") + error.message, "error");
      return false;
    } finally {
      clearTimeout(timer);
      if (pending === operation) {
        pending = null;
        refresh();
      }
    }
  }

  function saveChanges() {
    if (saving) return saving;
    if (!active() || (outline ? outline.length < 3 : !dirty())) return Promise.resolve(false);
    const additions = outline && {id: outlineId, polygon: outline, material: outlineMaterial, review_status: "draft",
      gis_object_id: null, link_status: "unlinked"};
    saving = request(true, additions).finally(() => { saving = null; });
    return saving;
  }

  function clearFrame() {
    pending?.controller.abort();
    pending = null;
    image = view = index = undefined;
    ready = false;
    records = [];
    saved = "[]";
    selected = null;
    candidate = null;
    canonical = null;
    editing = outline = drag = null;
    linkReferences.clear();
    savedLinks.clear();
    roofLinks = {};
    undo = [];
    redo = [];
    canvas.hidden = true;
    compass();
    status("");
    refresh();
    return true;
  }

  function leave() {
    if (saving) return saving.then((ok) => ok && clearFrame());
    if (drag) endDrag({pointerId: drag.pointer}, true);
    if (outline) {
      if (outline.length < 3) {
        status("Add at least three vertices and save, or cancel the outline before switching frames.");
        return false;
      }
      if (!window.confirm("Finish and save this outline before switching frames? Cancel keeps this frame open.")) {
        return false;
      }
    }
    return outline || dirty() ? saveChanges().then((ok) => ok && clearFrame()) : clearFrame();
  }

  function point(event) {
    const rect = canvas.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  }
  function bounded([x, y]) {
    return [Math.max(0, Math.min(x, image.naturalWidth)), Math.max(0, Math.min(y, image.naturalHeight))];
  }

  canvas.addEventListener("wheel", (event) => {
    if (!view || drag) return;
    event.preventDefault();
    const [width, height] = orientedSize();
    const scale = Math.max(Math.min(0.05, size[0] / width, size[1] / height),
      Math.min(16, view.scale * (event.deltaY < 0 ? 1.2 : 1 / 1.2)));
    view = photoZoom(view, point(event), scale);
    fitting = false;
    draw();
  }, {passive: false});
  canvas.addEventListener("pointerdown", (event) => {
    if (!view || drag || ![0, 1].includes(event.button)) return;
    const position = point(event);
    if (pan || event.button === 1 || event.shiftKey) {
      event.preventDefault();
      drag = {position, view};
    } else if (active()) {
      const pixel = photoOriginal(view, matrix(), position);
      const inside = pixel[0] >= 0 && pixel[0] <= image.naturalWidth &&
        pixel[1] >= 0 && pixel[1] <= image.naturalHeight;
      if (outline) {
        if (inside && outline.length < 500) {
          outline.push(pixel);
          outlineRedo = [];
        }
      } else {
        const vertex = editing ? current()?.polygon.findIndex(([x, y]) =>
          Math.hypot(x - pixel[0], y - pixel[1]) * view.scale <= 9) ?? -1 : -1;
        if (vertex >= 0) drag = {vertex, previous: snapshot()};
        else {
          const hit = [...records].reverse().find(({polygon}) => {
            ctx.beginPath();
            polygon.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
            ctx.closePath();
            const ratio = window.devicePixelRatio || 1;
            return ctx.isPointInPath(position[0] * ratio, position[1] * ratio);
          });
          if (!editing) selected = hit?.id ?? null;
        }
      }
    }
    if (drag) {
      drag.pointer = event.pointerId;
      canvas.setPointerCapture(event.pointerId);
    }
    refresh();
  });
  canvas.addEventListener("pointermove", (event) => {
    if (drag?.pointer !== event.pointerId) return;
    const position = point(event);
    if (drag.view) {
      fitting = false;
      view = {...drag.view, x: drag.view.x + position[0] - drag.position[0],
        y: drag.view.y + position[1] - drag.position[1]};
    } else {
      records = drag.previous.records.map((entry) => entry.id === selected ? {
        ...entry, polygon: entry.polygon.map((vertex, i) => i === drag.vertex
          ? bounded(photoOriginal(view, matrix(), position)) : vertex),
      } : entry);
    }
    draw();
  });
  function endDrag(event, cancel) {
    if (drag?.pointer !== event.pointerId) return;
    const {previous} = drag;
    drag = null;
    if (previous && cancel) records = previous.records;
    if (previous && !cancel && JSON.stringify(previous.records) !== JSON.stringify(records)) {
      change(records, selected, previous);
    } else refresh();
  }
  canvas.addEventListener("pointerup", (event) => endDrag(event, false));
  canvas.addEventListener("pointercancel", (event) => endDrag(event, true));
  canvas.addEventListener("lostpointercapture", (event) => endDrag(event, true));
  window.addEventListener("blur", () => {
    if (drag) endDrag({pointerId: drag.pointer}, true);
  });
  new ResizeObserver(() => {
    if (!image) return;
    const next = [canvas.clientWidth, canvas.clientHeight];
    if (!next[0] || !next[1] || (next[0] === size?.[0] && next[1] === size?.[1])) return;
    if (drag) endDrag({pointerId: drag.pointer}, true);
    if (fitting || !view) {
      fit();
    } else {
      view = {...view, x: view.x + (next[0] - size[0]) / 2, y: view.y + (next[1] - size[1]) / 2};
      size = next;
      draw();
    }
  }).observe(canvas);

  const click = (id, action) => get(id).addEventListener("click", action);
  function setPan(enabled) {
    pan = enabled;
    get("photo-pan").setAttribute("aria-pressed", String(pan));
  }
  click("photo-pan", () => setPan(!pan));
  click("photo-fit", () => fit());
  click("photo-actual", () => fit(true));
  click("photo-reset", () => {
    setPan(false);
    fit();
  });
  function rotate(next) {
    if (drag) endDrag({pointerId: drag.pointer}, true);
    const center = size?.map((dimension) => dimension / 2);
    const anchor = image && view && photoOriginal(view, matrix(), center);
    turn = next;
    get("photo-rotation").textContent = turn * 90 + "°";
    compass(index, turn * 90);
    if (anchor && !fitting) {
      const [x, y] = photoScreen({...view, x: 0, y: 0}, matrix(), anchor);
      view = {...view, x: center[0] - x, y: center[1] - y};
      draw();
    } else fit();
  }
  click("photo-rotate-left", () => rotate((turn + 3) % 4));
  click("photo-rotate-right", () => rotate((turn + 1) % 4));
  click("photo-rotate-reset", () => rotate(defaultTurn));
  click("roof-new", () => {
    setPan(false);
    outline = [];
    outlineMaterial = defaultMaterial;
    outlineId = crypto.randomUUID().replaceAll("-", "");
    outlineRedo = [];
    status("Click the roof corners, then choose Save.");
    refresh();
  });
  click("roof-cancel", () => {
    if (editing) {
      ({records, selected} = editing.snapshot);
      ({undo, redo} = editing);
      editing = null;
    }
    outline = null;
    status(dirty() ? "Unsaved changes." : "Saved version.");
    refresh();
  });
  click("roof-edit", () => {
    if (!active() || !current() || outline || editing) return;
    editing = {snapshot: snapshot(), undo, redo};
    undo = [];
    redo = [];
    setPan(false);
    status("Drag vertices, then save or cancel the edit.");
    refresh();
  });
  click("roof-change", () => {
    field("link-workflow").scrollIntoView({block: "nearest"});
    if (field("link-object").disabled) {
      status("Select the replacement GIS object on the map, then confirm the change.");
      field("link-operator").focus();
    } else field("link-object").focus();
  });
  click("roof-delete", () => change(records.filter(({id}) => id !== selected), null));
  click("roof-undo", () => {
    if (outline) {
      outlineRedo.push(outline.pop());
      refresh();
    } else restore(undo, redo);
  });
  click("roof-redo", () => {
    if (outline) {
      outline.push(outlineRedo.pop());
      refresh();
    } else restore(redo, undo);
  });
  function setLink(link_status, object) {
    const savedLink = savedLinks.get(selected);
    if (object && savedLink?.link_status === "confirmed" &&
        (link_status !== "confirmed" || savedLink.gis_object_id !== object.id ||
          savedLink.gis_geometry_id !== object.geometry?.id) &&
        !window.confirm("Replace the confirmed GIS link after saving?")) return;
    update({gis_object_id: object?.id ?? null, link_status, gis_geometry_id: object?.geometry?.id});
  }
  function commitLink(unlink) {
    const record = current();
    const operator = field("link-operator");
    if (!active() || outline || !record || saving || (!unlink && (!candidate || !canonical))) return;
    if (!operator.value.trim()) {
      status("Enter the operator name or identifier before confirming the link.");
      operator.focus();
      return;
    }
    const source = unlink ? null : candidate.id;
    const expected_inventory = unlink ? null : canonical.inventory_id;
    const create = Boolean(source && !expected_inventory);
    const question = unlink ? "Unlink the selected annotation?"
      : create && canonical.canonical_candidates?.length
        ? "Create a separate inventory object? Review the other candidates before confirming."
        : record.gis_object_id && (record.gis_object_id !== source || linkReferences.get(record.id)?.inventory_id)
          ? "Change the saved annotation link?" : null;
    if (question && !window.confirm(question)) return;
    const action = {annotation: record.id, source, expected_inventory, create, operator: operator.value,
      geometry: unlink ? null : candidate.geometry?.id ?? null};
    saving = request(true, null, action).finally(() => { saving = null; });
  }
  click("roof-propose", () => setLink("proposed", candidate));
  click("roof-confirm", () => setLink("confirmed", candidate));
  click("roof-copy-ids", () => navigator.clipboard.writeText(field("legend-ids").textContent)
    .then(() => status("Identifiers copied."), () => status("Select the identifiers to copy them.")));
  click("roof-unlink", () => {
    if (window.confirm("Remove the saved GIS link after confirming Save?")) setLink("unlinked");
  });
  click("roof-link-object", () => commitLink(false));
  click("roof-unlink-object", () => commitLink(true));
  click("roof-save", saveChanges);
  click("roof-reload", () => {
    if ((!dirty() && !outline) || window.confirm("Discard unsaved changes and reload this frame?")) request(false);
  });
  field("select").addEventListener("change", () => {
    selected = field("select").value || null;
    refresh();
  });
  field("material").addEventListener("change", () => {
    if (outline) outlineMaterial = field("material").value;
    else update({material: field("material").value});
  });
  field("review").addEventListener("change", () => update({review_status: field("review").value}));
  window.addEventListener("beforeunload", (event) => {
    if (dirty() || outline) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  clearFrame();
  return {
    leave,
    selectedSaved: () => savedLinks.get(selected)?.id,
    selectedNumber: () => [...savedLinks.keys()].indexOf(selected) + 1,
    canOpenAuditAnnotation: () => !pending && !saving && !outline && !editing && !drag && !dirty(),
    open(frame, source) {
      index = frame;
      image = source;
      canvas.hidden = false;
      compass(index, turn * 90);
      fit();
      return request(false);
    },
    selectSaved(id) {
      if (!active() || outline || editing || !savedLinks.has(id) || !records.some((record) => record.id === id)) {
        return false;
      }
      selected = id;
      refresh();
      return true;
    },
    chooseObject(object, geometry) {
      if (candidate?.id !== object?.id) canonical = null;
      if (object) labels.set(object.id, object.label);
      candidate = geometry ? {...object, geometry} : object && {...object, geometry: null};
      refresh();
    },
    addLabels(items) {
      for (const {id, label} of items) labels.set(id, label);
    },
    selectionDetails(detail) {
      canonical = detail?.id === candidate?.id ? detail : null;
      refresh();
    },
    onLink(callback) {
      linkChanged = callback;
    },
    onSelectionChange(callback) { selectionChanged = callback; },
    onPersist(callback) { persisted = callback; },
    onSavedFrame(callback) { savedFrameChanged = callback; },
    onRoofSelection(callback) { roofSelection = callback; refresh(); },
    async changeRoof(inventory, section, label, operator) {
      const record = current();
      if (!record || !active() || outline || editing || dirty() || saving) return false;
      saving = request(true, null, null, {annotation: record.id, inventory, section, label, operator})
        .finally(() => { saving = null; });
      return saving;
    },
    mapGroups(flags) { mapGroups = flags; refresh(); },
  };
}

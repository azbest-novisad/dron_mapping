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

function createAnnotationEditor(objects, recordingId, frameTimes) {
  const defaultTurn = 3;
  const get = (id) => document.getElementById(id);
  const root = get("annotation-editor");
  const canvas = get("annotation-canvas");
  const ctx = canvas.getContext("2d");
  const status = (message) => { get("annotation-status").textContent = message; };
  const labels = new Map(objects.map(({id, label}) => [id, label]));
  const field = (id) => get("roof-" + id);
  let image, index, revision, records = [], saved = "[]", selected = null;
  let pending = null, saving = null, ready = false, candidate = null, outline = null, drag = null, pan = false;
  let outlineId, linkChanged = () => {};
  let undo = [], redo = [], outlineRedo = [], view, size;
  let fitting = true;
  let turn = defaultTurn;
  const matrix = () => photoRotation(turn, image.naturalWidth, image.naturalHeight);
  const orientedSize = () => turn % 2
    ? [image.naturalHeight, image.naturalWidth] : [image.naturalWidth, image.naturalHeight];
  root.hidden = false;
  get("annotation-list").hidden = false;

  const current = () => records.find(({id}) => id === selected);
  const snapshot = () => ({records, selected});
  const dirty = () => JSON.stringify(records) !== saved;
  const active = () => ready && !pending && !drag;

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
    function trace(points, closed, highlight) {
      if (!points.length) return;
      ctx.beginPath();
      points.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
      ctx.lineWidth = 2 / view.scale;
      ctx.strokeStyle = highlight ? "#ffdd73" : "#6cf5e0";
      if (closed) {
        ctx.closePath();
        ctx.fillStyle = highlight ? "#ffdd7340" : "#6cf5e038";
        ctx.fill();
      }
      ctx.stroke();
      if (highlight) for (const [x, y] of points) {
        ctx.beginPath();
        ctx.arc(x, y, 4 / view.scale, 0, 2 * Math.PI);
        ctx.fillStyle = "#ffdd73";
        ctx.fill();
      }
    }
    for (const record of records) trace(record.polygon, true, record.id === selected);
    if (outline) trace(outline, false, true);
  }

  function refresh() {
    const record = current();
    const canEdit = active();
    get("annotation-controls").disabled = !image;
    field("new").disabled = !canEdit || Boolean(outline);
    field("cancel").disabled = !canEdit || !outline;
    field("undo").disabled = !canEdit || (outline ? !outline.length : !undo.length);
    field("redo").disabled = !canEdit || (outline ? !outlineRedo.length : !redo.length);
    for (const name of ["delete", "material", "review"]) field(name).disabled = !canEdit || !record || Boolean(outline);
    field("propose").disabled = field("confirm").disabled = !canEdit || !record || !candidate || Boolean(outline);
    field("unlink").disabled = !canEdit || !record?.gis_object_id || Boolean(outline);
    field("save").disabled = !canEdit || (outline ? outline.length < 3 : !dirty());
    field("reload").disabled = Boolean(pending || drag);
    const list = field("select");
    list.disabled = !canEdit || Boolean(outline);
    list.replaceChildren(new Option("Select an outline", ""));
    records.forEach((entry, i) => list.add(new Option("Outline " + (i + 1), entry.id)));
    list.value = selected ?? "";
    field("material").value = record?.material ?? "unknown";
    field("review").value = record?.review_status ?? "draft";
    const linked = record?.gis_object_id;
    linkChanged(linked);
    field("link").textContent = (linked
      ? (record.link_status === "confirmed" ? "Confirmed " : "Proposed ") + (labels.get(linked) ?? "Unavailable GIS object")
      : "No GIS link") + (candidate ? " · Map selection " + candidate.label : "");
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

  async function request(save, additions = null) {
    if (pending || index === undefined) return false;
    const operation = Symbol();
    pending = operation;
    refresh();
    status(save ? "Saving annotations…" : "Loading saved annotations…");
    try {
      const url = "/annotations/" + index;
      const options = save ? {
        method: "POST", headers: {"Content-Type": "application/json",
          "X-Workspace-Frame": recordingId + "/" + frameTimes[index]},
        body: JSON.stringify({revision, annotations: additions ? [...records, additions] : records}),
      } : undefined;
      let response = await fetch(url, options);
      let result = await response.json();
      if (save && response.status === 400 && result.error === "Load the frame before saving") {
        const frame = await fetch("/frames/" + index + ".jpg");
        if (!frame.ok) throw new Error("Frame unavailable. Keep this tab open and retry.");
        await frame.blob();
        response = await fetch(url, options);
        result = await response.json();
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
      records = result.annotations.map(({id, polygon, material, review_status, gis_object_id, link_status}) =>
        ({id, polygon, material, review_status, gis_object_id, link_status}));
      saved = JSON.stringify(records);
      if (!current()) selected = records[0]?.id ?? null;
      if (!save) {
        outline = null;
        undo = [];
        redo = [];
      }
      ready = true;
      status(save ? "Annotations saved." : "Saved annotations loaded.");
      return true;
    } catch (error) {
      if (pending === operation) status((save ? "Save failed. " : "Load failed. ") + error.message);
      return false;
    } finally {
      if (pending === operation) {
        pending = null;
        refresh();
      }
    }
  }

  function saveChanges() {
    if (saving) return saving;
    if (!active() || (outline ? outline.length < 3 : !dirty())) return Promise.resolve(false);
    const additions = outline && {id: outlineId, polygon: outline, material: "unknown", review_status: "draft",
      gis_object_id: null, link_status: "unlinked"};
    saving = request(true, additions).finally(() => { saving = null; });
    return saving;
  }

  function clearFrame() {
    pending = null;
    image = view = index = undefined;
    ready = false;
    records = [];
    saved = "[]";
    selected = null;
    candidate = null;
    undo = [];
    redo = [];
    canvas.hidden = true;
    status("");
    refresh();
    return true;
  }

  function leave() {
    if (saving) return saving.then((ok) => ok && clearFrame());
    if (drag) {
      status("Finish moving the vertex before switching frames.");
      return false;
    }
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
        const vertex = current()?.polygon.findIndex(([x, y]) =>
          Math.hypot(x - pixel[0], y - pixel[1]) * view.scale <= 9) ?? -1;
        if (vertex >= 0) drag = {vertex, previous: snapshot()};
        else {
          const hit = [...records].reverse().find(({polygon}) => {
            ctx.beginPath();
            polygon.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
            ctx.closePath();
            const ratio = window.devicePixelRatio || 1;
            return ctx.isPointInPath(position[0] * ratio, position[1] * ratio);
          });
          selected = hit?.id ?? null;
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
  canvas.addEventListener("lostpointercapture", (event) => endDrag(event, true));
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
    outlineId = crypto.randomUUID().replaceAll("-", "");
    outlineRedo = [];
    status("Click the roof corners, then choose Save.");
    refresh();
  });
  click("roof-cancel", () => {
    outline = null;
    status(dirty() ? "Unsaved changes." : "Saved version.");
    refresh();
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
  click("roof-propose", () => update({gis_object_id: candidate.id, link_status: "proposed"}));
  click("roof-confirm", () => update({gis_object_id: candidate.id, link_status: "confirmed"}));
  click("roof-unlink", () => update({gis_object_id: null, link_status: "unlinked"}));
  click("roof-save", saveChanges);
  click("roof-reload", () => {
    if ((!dirty() && !outline) || window.confirm("Discard unsaved changes and reload this frame?")) request(false);
  });
  field("select").addEventListener("change", () => {
    selected = field("select").value || null;
    refresh();
  });
  field("material").addEventListener("change", () => update({material: field("material").value}));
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
    open(frame, source) {
      index = frame;
      image = source;
      canvas.hidden = false;
      fit();
      request(false);
    },
    chooseObject(object) {
      candidate = object;
      refresh();
    },
    onLink(callback) {
      linkChanged = callback;
    },
  };
}

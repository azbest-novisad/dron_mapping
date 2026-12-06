"use strict";

window.createInventoryPanel = function ({imports, select, focus, refresh, highlight, chooseGeometry, selectionDetails,
  applyState, flagsChanged}) {
  const field = (name) => document.getElementById("inventory-" + name);
  const type = (obj) => obj.source_type === "google_earth" ? "imported"
    : obj.id.startsWith("local:") ? "manual" : "osm";
  const label = (obj) => type(obj).toUpperCase() + " · " + (obj.label || obj.id);
  const record = field("record");
  const findRecord = field("find-id");
  const details = field("details");
  const recovery = setupRecovery((state) => {
    list(state.imported);
    applyState(state);
  });
  let current, anchor, target, records = [], sequence = 0, saving = false;
  const edit = setupEarthEdit((state) => {
    list(state.imported);
    applyState(state);
    recovery.reload();
  });
  const message = (text, tone = "neutral") => {
    field("message").textContent = text;
    field("message").dataset.tone = tone;
  };
  const request = async (payload) => {
    const response = await fetch("/inventory-associations", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Inventory request failed.");
    return result;
  };

  function buttons(section, title, items, action) {
    const root = field(section);
    root.replaceChildren();
    if (!items.length) return;
    const heading = document.createElement("p");
    heading.textContent = title;
    root.append(heading);
    for (const item of items) {
      const button = document.createElement("button");
      button.textContent = label(item) + " · " + item.id;
      button.title = item.id;
      button.onclick = () => action(item.id);
      root.append(button);
    }
  }

  function refreshControls() {
    const active = Boolean(anchor);
    field("start").hidden = active;
    field("start").disabled = !current?.details;
    for (const name of ["cancel", "operator-field", "save"]) field(name).hidden = !active;
    field("cancel").disabled = saving;
    field("save").disabled = saving || !target?.details;
  }

  function start() {
    if (anchor || !current?.details) return;
    anchor = current;
    target = null;
    message("Choose a candidate below or select another source on the map.", "warning");
    refreshControls();
  }

  function finish() {
    const id = anchor.obj.id;
    anchor = target = null;
    select(id);
  }

  async function selected(obj) {
    recovery.selected(obj);
    edit.selected(obj?.source_type === "google_earth" ? obj : null);
    const version = ++sequence;
    current = obj ? {obj} : null;
    if (anchor && !saving) target = null;
    if (!anchor) {
      selectionDetails(null);
      details.hidden = !obj;
      highlight([]);
      buttons("related", "", [], null);
      buttons("candidates", "", [], null);
      message("");
    }
    field("provenance").textContent = obj ? [
      type(obj) === "imported" ? "IMPORTED / GOOGLE_EARTH" : type(obj).toUpperCase(),
      obj.geometry_type, obj.review_status, obj.geometry_issue,
    ].filter(Boolean).join(" · ") : "";
    field("description").textContent = anchor?.obj.source_description || obj?.source_description || "";
    record.value = obj && type(obj) === "imported" ? obj.id : "";
    refreshControls();
    if (!obj || saving) return;
    try {
      const result = await request({id: obj.id});
      if (version !== sequence) return;
      current.details = result;
      if (anchor) {
        target = obj.id !== anchor.obj.id ? current : null;
        message(target ? "Review and save association with " + label(obj)
          : "Choose a different inventory source.");
      } else {
        selectionDetails(result);
        const {inventory_id, related, candidates} = current.details;
        highlight(related.map(({id}) => id));
        buttons("related", "Linked source geometries", related, (id) => {
          focus(id);
          if (obj.source_type === "google_earth" && chooseGeometry(obj.id, id)) {
            message("Geometry selected for the next roof link. The Google Earth record stays selected.");
          } else select(id);
        });
        buttons("candidates", "Duplicate candidates for review", candidates, (id) => {
          start();
          select(id);
          focus(id);
        });
        if (inventory_id) message("Inventory ID " + inventory_id, "success");
      }
      refreshControls();
    } catch (error) {
      if (version === sequence) message(error.message, "error");
    }
  }

  field("sources").hidden = false;
  function list(objects) {
    records = objects;
    record.replaceChildren(new Option("Choose a record", ""), ...objects.map((obj) =>
      new Option(obj.label + " · " + obj.id, obj.id)));
    record.disabled = !objects.length;
  }
  list(imports);
  record.onchange = () => { select(record.value); focus(record.value); };
  findRecord.onkeydown = (event) => {
    if (event.key !== "Enter") return;
    const query = findRecord.value.trim().toLowerCase();
    const matches = records.filter(({id}) => query && id.toLowerCase().startsWith(query));
    findRecord.setCustomValidity(matches.length === 1 ? "" :
      matches.length ? "Enter more of the GIS ID." : "No active Google Earth record matches this ID.");
    if (!findRecord.reportValidity()) return;
    select(matches[0].id);
    focus(matches[0].id);
  };
  findRecord.oninput = () => findRecord.setCustomValidity("");
  for (const name of ["osm", "manual", "imported", "video", "verified"]) field(name).onchange = refresh;
  field("start").onclick = start;
  field("cancel").onclick = finish;
  field("save").onclick = async () => {
    const operator = field("operator");
    if (!operator.value.trim()) {
      message("Enter the operator name or identifier.", "warning");
      operator.focus();
      return;
    }
    const id = anchor.obj.id;
    const other = target.obj.id;
    saving = true;
    refreshControls();
    try {
      await request({id, target: other, operator: operator.value,
        expected: {[id]: anchor.details.inventory_id, [other]: target.details.inventory_id}});
      saving = false;
      flagsChanged();
      finish();
    } catch (error) {
      saving = false;
      message(error.message, "error");
      refreshControls();
    }
  };
  setupEarthImport((state) => {
    list(state.imported);
    applyState(state, true);
    recovery.reload();
  });
  return {selected, pairing: () => Boolean(anchor), shown: (obj, flags = {}) =>
    field(type(obj)).checked && (!flags.video_linked || field("video").checked)
      && (!flags.verified || field("verified").checked)};
};

function setupEarthEdit(onChange) {
  const get = (name) => document.getElementById("earth-edit-" + name);
  const panel = document.getElementById("earth-edit");
  const save = get("save");
  let active, pending = false;
  save.onclick = async () => {
    if (!active || pending) return;
    const target = active;
    const point = target.geometry?.type === "Point";
    const coordinates = point ? [get("longitude").valueAsNumber, get("latitude").valueAsNumber] : null;
    if (point && (coordinates.some((value) => !Number.isFinite(value)) ||
        !get("longitude").reportValidity() || !get("latitude").reportValidity())) {
      get("status").textContent = "Enter a valid longitude and latitude.";
      return;
    }
    pending = save.disabled = true;
    try {
      const response = await fetch("/earth-record", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({id: target.id, revision: target.revision, label: get("name").value,
          description: get("description").value, operator: get("operator").value, coordinates}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Could not edit the record.");
      onChange(result.state);
      if (active?.id === target.id) get("status").textContent = "Record revision saved.";
    } catch (error) {
      if (active?.id === target.id) get("status").textContent = error.message;
    } finally {
      pending = save.disabled = false;
    }
  };
  return {selected(obj) {
    if (obj?.id === active?.id && obj?.revision === active?.revision) return;
    if (obj?.id !== active?.id) panel.open = false;
    active = obj;
    panel.hidden = !obj;
    get("status").textContent = "";
    if (!obj) return;
    get("name").value = obj.label;
    get("description").value = obj.working_description ?? "";
    const point = obj.geometry?.type === "Point";
    get("point").hidden = !point;
    if (point) {
      get("longitude").value = obj.geometry.coordinates[0];
      get("latitude").value = obj.geometry.coordinates[1];
    }
  }};
}

function setupEarthImport(onImport) {
  const get = (name) => document.getElementById("earth-" + name);
  const input = get("file");
  const update = get("update");
  const operator = get("operator");
  const preview = get("preview");
  const confirm = get("confirm");
  const status = get("status");
  const issues = get("issues");
  let review = null, busy = false;

  function buttons() {
    input.disabled = update.disabled = busy;
    preview.disabled = busy || !input.files.length;
    confirm.disabled = busy || !review || review.requires_update || !operator.value.trim();
  }

  function reset() {
    review = null;
    status.textContent = "";
    issues.replaceChildren();
    buttons();
  }

  async function send(apply) {
    const file = input.files[0];
    if (!file || busy || (apply && !review)) return;
    if (file.size > 32 * 1024 * 1024) {
      status.textContent = "KML/KMZ exceeds the 32 MiB limit.";
      return;
    }
    busy = true;
    buttons();
    status.textContent = apply ? "Importing Google Earth records…" : "Checking Google Earth file…";
    try {
      const response = await fetch("/earth-import/" + (apply ? "apply" : "preview"), {
        method: "POST", body: file, headers: {
          "Content-Type": "application/octet-stream", "X-Import-Filename": encodeURIComponent(file.name),
          "X-Import-Update": String(update.checked),
          ...(apply ? {"X-Import-Token": review.token, "X-Import-Operator": encodeURIComponent(operator.value)} : {}),
        },
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Import request failed.");
      if (apply) {
        review = null;
        onImport(result.state);
        status.textContent = "Imported · " + result.added + " added · " + result.updated + " updated · "
          + result.unchanged + " unchanged";
      } else {
        review = result;
        status.textContent = result.points + " points · " + result.lines + " lines · " + result.polygons + " polygons · "
          + result.invalid + " invalid · " + result.potential_duplicates + " possible duplicates"
          + (result.requires_update ? " · Source changed. Enable Update existing source and preview again." : "");
        issues.replaceChildren(...result.invalid_records.map(({placemark, issue}) => {
          const item = document.createElement("li");
          item.textContent = "Placemark " + placemark + " · " + issue;
          return item;
        }));
      }
    } catch (error) {
      review = null;
      status.textContent = error.message;
    } finally {
      busy = false;
      buttons();
    }
  }
  input.addEventListener("change", reset);
  update.addEventListener("change", reset);
  operator.addEventListener("input", buttons);
  preview.onclick = () => send(false);
  confirm.onclick = () => send(true);
}

function setupRecovery(onChange) {
  const get = (name) => document.getElementById("recovery-" + name);
  const details = document.getElementById("gis-recovery");
  const batches = get("batch"), archived = get("record");
  const status = get("status");
  let current, review, history = new Map(), operation = 0;
  async function request(body) {
    const response = await fetch("/gis-recovery", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Recovery request failed.");
    return result;
  }
  function controls() {
    get("batch-review").disabled = !batches.value;
    get("batch-review").textContent = history.get(batches.value)?.status === "undone" ? "Preview restore batch" : "Preview undo";
    get("delete").disabled = !current;
    get("restore").disabled = !archived.value;
    get("confirm-controls").hidden = !review?.allowed;
    get("confirm").disabled = !review?.allowed || !get("operator").value.trim();
  }
  function clear() {
    operation++;
    review = null;
    status.textContent = "";
    get("impact").replaceChildren();
    controls();
  }
  async function reload() {
    if (!details.open) return;
    try {
      const data = await request({});
      const batchId = batches.value;
      const recordId = archived.value;
      history = new Map(data.batches.map((item) => [item.id, item]));
      batches.replaceChildren(new Option("Choose import batch", ""), ...data.batches.map((item) =>
        new Option([item.source, item.imported_at, item.count + " records", item.status, item.id].join(" · "), item.id)));
      archived.replaceChildren(new Option("Choose archived record", ""), ...data.archived.map((item) =>
        new Option(item.label + " · " + item.id, item.id)));
      if (history.has(batchId)) batches.value = batchId;
      if (data.archived.some((item) => item.id === recordId)) archived.value = recordId;
      controls();
    } catch (error) { status.textContent = error.message; }
  }
  async function preview(kind, id, restore) {
    clear();
    const sequence = operation;
    const action = {kind, id, restore};
    try {
      const result = await request(action);
      if (operation !== sequence) return;
      review = {...result, action};
      status.textContent = (result.allowed ? (restore ? "Restore" : "Archive") : "Blocked") + " · "
        + result.items.length + " GIS records";
      const list = document.createElement("ol");
      for (const item of result.items) {
        const row = document.createElement("li");
        row.textContent = [item.label + " · " + item.id, item.inventory_id,
          ...item.video_links.map((link) => "Video " + link.recording + " / " + link.time_ms + " ms / " + link.annotation),
          ...item.other_sources.map((key) => "Other source " + key), ...item.evidence.map((key) => "Evidence " + key),
          ...item.blockers].filter(Boolean).join(" · ");
        list.append(row);
      }
      get("impact").replaceChildren(list);
      controls();
    } catch (error) { if (operation === sequence) status.textContent = error.message; }
  }
  details.addEventListener("toggle", reload);
  batches.addEventListener("change", clear);
  archived.addEventListener("change", clear);
  get("operator").addEventListener("input", controls);
  get("batch-review").onclick = () => preview("batch", batches.value, history.get(batches.value)?.status === "undone");
  get("delete").onclick = () => preview("source", current, false);
  get("restore").onclick = () => preview("source", archived.value, true);
  get("confirm").onclick = async () => {
    const result = review;
    if (!result?.allowed || get("confirm").disabled) return;
    get("confirm").disabled = true;
    try {
      const response = await request({...result.action, token: result.token, operator: get("operator").value});
      onChange(response.state);
      clear();
      status.textContent = result.action.restore ? "GIS records restored." : "GIS records archived.";
      await reload();
    } catch (error) {
      clear();
      status.textContent = error.message;
    }
  };
  return {reload, selected(obj) {
    const identifier = obj?.id;
    const next = identifier?.startsWith("local:") || identifier?.startsWith("earth:") ? identifier : null;
    if (next !== current && review?.action.kind === "source" && !review.action.restore) clear();
    current = next;
    controls();
  }};
}

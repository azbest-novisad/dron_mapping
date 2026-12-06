"use strict";

window.createMappedRoofs = function (workspace, highlight, seek) {
  const field = (name) => document.getElementById("mapped-" + name);
  const search = field("search"), object = field("object"), section = field("section");
  const panel = document.getElementById("mapped-roofs");
  const guide = document.getElementById("roof-guide");
  const guideSteps = [...document.querySelectorAll("#roof-guide-steps li")];
  let objects = [], objectId = "", sectionId = "", mapObject = "", annotation = {};
  let request = 0, changing = false;
  const short = (id) => id.replace(/^inventory:/, "").slice(0, 8);
  const counts = (entry) => entry.frame_count + " distinct frames · " + entry.flight_count + " assigned flights" +
    (entry.unassigned_recordings ? " · " + entry.unassigned_recordings + " recordings without flight ID" : "");

  function render() {
    const query = search.value.trim().toLowerCase();
    const visible = objects.filter((item) => item.id === objectId || [
      item.id, ...item.sources.flatMap(({id, feature_id}) => [id, feature_id]),
      ...item.sections.flatMap(({id, label}) => [id, label]),
    ].some((value) => String(value ?? "").toLowerCase().includes(query)));
    object.replaceChildren(new Option("Select an inventory object", ""), ...visible.map((item) =>
      new Option(short(item.id) + " · " + counts(item) + " · " + item.sections.length + " sections", item.id)));
    object.value = objectId;
    const selected = objects.find(({id}) => id === objectId);
    section.replaceChildren(new Option("Select a roof section", ""), ...(selected?.sections ?? []).map((item) =>
      new Option(item.label + " · " + short(item.id) + " · " + counts(item), item.id)));
    section.value = sectionId;
    const roof = selected?.sections.find(({id}) => id === sectionId);
    field("source").textContent = mapObject ? "Selected source GIS ID " + mapObject : "Select a GIS building on the map.";
    field("summary").textContent = selected ? [
      "Canonical InventoryObject UUID " + selected.id, counts(selected), "Evidence: " + selected.evidence_status,
      selected.sources.length ? "GIS: " + selected.sources.map(({id, feature_id}) =>
        id + (feature_id != null ? " (source " + feature_id + ")" : "")).join(", ") : "No active GIS sources",
    ].join(" · ") : "";
    field("section-summary").textContent = roof ? [
      "RoofSection UUID " + roof.id, counts(roof), "Evidence: " + roof.evidence_status,
      "Frame GIS links: " + ([...new Set(roof.frames.map(({gis_status}) => gis_status))].join(", ") || "none"),
    ].join(" · ") : "";
    const sectionFrames = (item) => item.frames.map((frame) => {
      const primary = item.frames[0];
      const isPrimary = frame.recording === primary.recording && frame.time_ms === primary.time_ms;
      return {...frame, role: (isPrimary ? "Primary" : "Supporting") + " frame · " + item.label};
    });
    const items = roof ? sectionFrames(roof) : [
      ...(selected?.sections.flatMap(sectionFrames) ?? []),
      ...(selected?.legacy_annotations.map((frame) => ({...frame, role: "GIS-linked annotation"})) ?? []),
    ];
    field("frames").replaceChildren(...items.map((frame) => {
      const row = document.createElement("li");
      row.textContent = frame.role +
        " · recording " + short(frame.recording) + " · " + frame.time_ms / 1000 + " s · #" +
        String(frame.number).padStart(2, "0") + " · annotation UUID " + frame.annotation;
      if (frame.index !== null) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "Open frame";
        button.addEventListener("click", () => seek(frame.index, "timeline"));
        row.append(" ", button);
      }
      return row;
    }));
    const ready = !changing && annotation.ready && Boolean(annotation.annotation);
    const confirmed = Boolean(selected && annotation.inventory === selected.id);
    const sameFrame = roof?.frames.some((frame) =>
      frame.recording === annotation.recording && frame.time_ms === annotation.time);
    const existing = selected?.sections.length;
    field("link").textContent = annotation.roof ? "Change roof link"
      : existing ? "Add to existing roof" : "Link to existing roof";
    field("link").disabled = !ready || !confirmed || !roof || sameFrame || roof.id === annotation.roof?.section;
    field("create").disabled = !ready || !confirmed || !field("label").value.trim();
    field("building").disabled = !ready || Boolean(mapObject && selected);
    field("unlink").disabled = !ready || !annotation.roof;
    field("hint").textContent = !annotation.ready ? "Save and select a roof outline first."
      : !confirmed ? "Confirm the GIS link for this building in Roof annotations before adding roof evidence."
        : sameFrame ? "The selected roof already has evidence from this frame."
          : existing && !annotation.roof ? "Add to an existing roof if this outline shows the same roof. Create a section for a separate roof."
            : "";

    const step = !annotation.frame ? 1 : !annotation.ready ? 2 : !confirmed ? 3
      : annotation.roof?.object === selected.id ? 0 : roof || field("label").value.trim() ? 5 : 4;
    guideSteps.forEach((item, index) => {
      if (step === index + 1) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
    });
    document.getElementById("roof-guide-progress").textContent = step ? "Current step " + step
      : "Roof linked. Pick another frame to add more evidence.";
  }

  function choose(id, roof = "") {
    objectId = id;
    sectionId = roof;
    render();
  }

  async function refresh() {
    const version = ++request;
    try {
      const response = await fetch("/mapped-roofs");
      if (!response.ok) throw new Error();
      const incoming = await response.json();
      if (version !== request) return;
      objects = incoming;
      const current = objects.find(({id}) => id === objectId);
      if (current) choose(objectId, current.sections.some(({id}) => id === sectionId) ? sectionId : "");
      else fromMap(mapObject, "");
    } catch {
      if (version === request) field("status").textContent = "Could not load mapped roofs.";
    }
  }

  function fromMap(source, group) {
    const changed = mapObject !== source;
    mapObject = source;
    const item = objects.find(({id, sources}) => id === group || sources.some(({id}) => id === source));
    if (item && item.id !== objectId) choose(item.id);
    else if (changed && source && !item) choose("");
    else render();
  }

  async function save(inventory, roof, label) {
    const operator = field("operator").value.trim();
    if (!operator) {
      field("status").textContent = "Enter the operator before saving a roof link.";
      field("operator").focus();
      return;
    }
    const question = !inventory ? "Unlink this annotation from its roof section?"
      : label ? "Create roof section " + label + " and link this annotation?"
        : "Link this annotation to " + section + "?";
    if (changing || !window.confirm(question)) return;
    changing = true;
    render();
    try {
      const saved = await workspace.changeRoof(inventory, roof, label, operator);
      if (saved && label) field("label").value = "";
      field("status").textContent = saved ? "Roof link saved."
        : document.getElementById("annotation-status").textContent;
      if (saved) {
        await refresh();
        if (annotation.roof) choose(annotation.roof.object, annotation.roof.section);
      }
    } finally {
      changing = false;
      render();
    }
  }

  search.addEventListener("input", render);
  field("label").addEventListener("input", render);
  object.addEventListener("change", () => {
    choose(object.value);
    highlight(objects.find(({id}) => id === objectId)?.sources.map(({id}) => id) ?? []);
  });
  section.addEventListener("change", () => choose(objectId, section.value));
  field("link").addEventListener("click", () => save(objectId, sectionId, null));
  field("create").addEventListener("click", () => save(objectId, null, field("label").value.trim()));
  field("building").addEventListener("click", () => {
    const target = document.getElementById(mapObject ? "roof-link-object" : "gis-add");
    target.scrollIntoView({block: "nearest"});
    target.focus();
    if (!mapObject) target.click();
  });
  field("unlink").addEventListener("click", () => save(null, null, null));
  workspace.onRoofSelection((selection) => { annotation = selection; render(); });
  panel.hidden = false;
  guide.hidden = false;
  refresh();
  return {refresh, fromMap};
};

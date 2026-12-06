"use strict";

window.setupReconciliation = function (openObservation, canConfirm, committed, operator) {
  const panel = document.getElementById("inventory-reconciliation");
  const list = document.getElementById("reconciliation-groups");
  const renderedGroups = new WeakMap();
  const status = document.getElementById("reconciliation-status");
  const report = (message, tone = "neutral") => {
    status.textContent = message;
    status.dataset.tone = tone;
  };
  const types = {auxiliary: "Auxiliary building", canopy: "Canopy / attached shelter",
    garage: "Garage", building: "Building (use unspecified)", other: "Unknown"};
  const element = (tag, text) => Object.assign(document.createElement(tag), {textContent: text ?? ""});
  const button = (text, action) => {
    const node = element("button", text);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  };
  const label = (text, control) => {
    const node = element("label", text + " ");
    node.append(control);
    return node;
  };
  async function request(payload) {
    const response = await fetch("/inventory-reconciliation", payload && {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    return data;
  }

  function render(group) {
    const details = element("details");
    const simple = group.maximum === 1;
    const complete = group.observations.every((row) => row.section);
    const conflict = group.observations.some((row) => row.section && row.object !== group.inventory);
    const state = group.blocked ? "GIS source unavailable" : conflict ? "Conflicting existing assignment" : complete ? "Assigned"
      : simple ? "Proposal for review" : "Classification required";
    details.dataset.source = group.source;
    renderedGroups.set(details, JSON.stringify(group));
    const summary = element("summary", group.source + " · " + state);
    summary.dataset.tone = group.blocked || conflict ? "error" : complete ? "success" : "warning";
    details.append(summary,
      element("p", group.observations.length + " saved annotations · " +
        group.distinct_frames + " distinct frames · " + group.maximum + " maximum polygons per frame"),
      element("p", group.inventory ? "Canonical inventory building " + group.inventory : "No canonical inventory building"),
      element("p", "Existing roofs: " + (group.sections.map((roof) => roof.label).join(", ") || "none")));
    const form = element("fieldset");
    form.append(element("legend", "Review roof assignments"));
    const type = element("select");
    for (const [key, name] of Object.entries(types)) type.add(new Option(name, key));
    type.value = group.kind;
    type.disabled = Boolean(group.inventory) || group.blocked || complete;
    type.title = "New building type is an operator-reviewed proposal. Existing building types are preserved.";
    const actor = element("input");
    actor.maxLength = 120;
    actor.disabled = group.blocked || complete;
    actor.autocomplete = "off";
    actor.dataset.sessionOperator = "";
    actor.value = operator();
    form.append(label(group.inventory ? "Existing type" : "Proposed type", type), label("Operator", actor),
      element("p", simple
        ? "One polygon per frame is a proposal. Exclude observations or give them different roof labels if needed."
        : "Review each frame and choose a roof for each included polygon."),
      element("p", "Mark polygons from a different physical building as deferred. They need a distinct confirmed GIS source ID before assignment."));
    const assignedSections = new Set(group.observations.map((row) => row.section).filter(Boolean));
    const preferred = assignedSections.size === 1 ? [...assignedSections][0]
      : assignedSections.size === 0 && group.sections.length === 1 ? group.sections[0].id : "";
    const rows = [];
    let frame, previousTime;
    for (const row of group.observations) {
      if (previousTime !== row.time_ms) {
        previousTime = row.time_ms;
        frame = element("fieldset");
        frame.append(element("legend", (row.index == null ? "Off timeline" : "Point " + (row.index + 1)) +
          " · " + (row.time_ms / 1000) + " s"));
        form.append(frame);
      }
      const line = element("div");
      const included = element("input");
      included.type = "checkbox";
      included.disabled = group.blocked || complete || Boolean(row.section);
      included.checked = simple || Boolean(row.section);
      const roof = element("select");
      roof.disabled = included.disabled;
      roof.add(new Option("Choose roof", ""));
      for (const section of group.sections) roof.add(new Option(section.label, section.id));
      roof.add(new Option("New roof section", "new"));
      roof.add(new Option("Different building (defer)", "defer"));
      const name = element("input");
      name.maxLength = 200;
      name.disabled = included.disabled;
      name.value = simple ? "Roof 1" : "";
      name.placeholder = "e.g. Roof 2";
      roof.value = row.section || (simple ? preferred || (group.sections.length ? "" : "new") : "");
      roof.title = "A proposed roof becomes assigned only after you preview and confirm.";
      const named = label("New roof name", name);
      named.hidden = roof.value !== "new";
      const buildingName = element("input");
      buildingName.value = "Building 2";
      buildingName.maxLength = 120;
      const deferred = label("Deferred building label", buildingName);
      deferred.hidden = true;
      roof.addEventListener("change", () => {
        named.hidden = roof.value !== "new";
        deferred.hidden = roof.value !== "defer";
        included.disabled = roof.value === "defer";
        if (included.disabled) included.checked = false;
      });
      line.append(label("Include polygon " + row.number, included), label("Assignment", roof), named, deferred);
      const open = button("Open polygon " + row.number, () => {
        if (!openObservation(row)) status.textContent = "Finish loading or save or cancel current edits before opening a polygon.";
      });
      open.disabled = row.index == null;
      line.append(open);
      frame.append(line);
      rows.push({row, included, roof, name, buildingName});
    }
    const review = element("div");
    let revision = 0;
    const invalidate = () => { revision += 1; review.replaceChildren(); };
    form.addEventListener("input", invalidate);
    const preview = button("Preview assignment", async () => {
      invalidate();
      const current = revision;
      const assignments = {};
      const deferred = [];
      for (const {row, included, roof, name, buildingName} of rows) {
        if (roof.value === "defer") {
          deferred.push((row.time_ms / 1000) + " s · Polygon " + row.number + " · " +
            (buildingName.value.trim() || "Different building"));
        }
        if (!included.checked) continue;
        if (!roof.value) {
          status.textContent = "Choose a roof for each included polygon.";
          return;
        }
        assignments[row.annotation] = roof.value === "new" ? {label: name.value} : {section: roof.value};
      }
      if (!Object.keys(assignments).length) {
        status.textContent = "Include at least one polygon for this building. Deferred polygons will stay unassigned.";
        return;
      }
      const payload = {source: group.source, kind: type.value, operator: actor.value, assignments};
      try {
        const result = await request(payload);
        if (revision !== current || !details.isConnected) return;
        status.textContent = "";
        const changes = element("ul");
        for (const change of result.changes) changes.append(element("li",
          (change.time_ms / 1000) + " s · Polygon " + change.number + " → " + change.target_label +
          (change.section ? " (already assigned)" : change.target_section ? " (reuse roof)" : " (create roof)")));
        const confirm = button("Confirm assignment", async () => {
          if (!canConfirm() || actor.value !== payload.operator) {
            report("Finish current edits and preview again if the operator changed.", "warning");
            return;
          }
          confirm.disabled = true;
          form.disabled = true;
          try {
            const saved = await request({...payload, token: result.token});
            await load(group.source);
            report("Reviewed " + saved.assigned + " observations for " + saved.inventory + ".", "success");
            committed();
          } catch (error) {
            report(error.message, "error");
            confirm.disabled = false;
          } finally {
            form.disabled = false;
          }
        });
        review.append(element("p", result.inventory ? "Reuse " + result.inventory
          : "Create one draft building · " + types[result.kind]), changes);
        if (deferred.length) {
          const skipped = element("ul");
          for (const item of deferred) skipped.append(element("li", item));
          review.append(element("p", "Deferred observations, excluded from this save"), skipped);
        }
        review.append(confirm);
      } catch (error) {
        if (revision === current) report(error.message, "error");
      }
    });
    preview.disabled = complete || group.blocked;
    form.append(preview, review);
    details.append(form);
    return details;
  }

  let latest = 0;
  const find = (source) => [...list.children].find((node) => node.dataset.source === source);
  async function load(source) {
    const sequence = ++latest;
    report("Loading confirmed GIS groups…");
    try {
      const {groups} = await request();
      if (sequence !== latest) return;
      const existing = find(source);
      if (existing) {
        const group = groups.find((item) => item.source === source);
        if (group) {
          const replacement = render(group);
          replacement.open = existing.open;
          existing.replaceWith(replacement);
        } else existing.remove();
      } else {
        const existingBySource = new Map([...list.children].map((node) => [node.dataset.source, node]));
        const active = document.activeElement;
        const updated = groups.map((group) => {
          const previous = existingBySource.get(group.source);
          if (previous && renderedGroups.get(previous) === JSON.stringify(group)) return previous;
          const node = render(group);
          node.open = previous?.open ?? false;
          return node;
        });
        for (const node of [...list.children]) if (!updated.includes(node)) node.remove();
        updated.forEach((node, index) => {
          if (list.children[index] !== node) list.insertBefore(node, list.children[index] ?? null);
        });
        if (active instanceof HTMLElement && active.isConnected && list.contains(active)) {
          active.focus({preventScroll: true});
        }
      }
      report(groups.length ? "" : "No saved observations with confirmed GIS links.");
    } catch (error) {
      if (sequence === latest) report(error.message, "error");
    }
  }
  panel.addEventListener("toggle", () => { if (panel.open && !list.childElementCount && !latest) load(); });
  document.addEventListener("saved-annotation-changed", () => { if (panel.open) load(); });
  document.getElementById("reconciliation-refresh").addEventListener("click", () => load());
  return {
    async open(source) {
      panel.open = true;
      if (!find(source)) await load();
      const group = find(source);
      if (group) group.open = true;
      const target = group?.querySelector("summary") ?? panel.querySelector("summary");
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "nearest"});
      if (source && !group) report("No reconciliation group is available for this GIS source.", "warning");
    },
  };
};

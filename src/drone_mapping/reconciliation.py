"""Review and assign saved observations without changing their GIS links."""
from collections import Counter
from hashlib import sha256
import json

from . import gis_recovery, national_inventory as inventory, roof_identity
from .inventory_sources import earth_objects, members, reference, visible_earth


class Conflict(ValueError):
    pass


def snapshot(workspace, db):
    indices = {time: index for index, time in enumerate(workspace.times)}
    hidden = gis_recovery.tombstones(db)
    objects = {**workspace.osm, **{obj["id"]: obj for obj in workspace.local_objects(db)},
               **{obj["id"]: visible_earth(obj) for obj in earth_objects(db)}}
    memberships = members(db)
    groups = {}
    for time, revision, raw in db.execute(
        "SELECT time_ms, revision, records FROM frames WHERE recording_id=? ORDER BY time_ms",
        (workspace.recording_id,),
    ):
        identities = roof_identity.frame_identities(db, workspace.recording_id, time)
        for number, record in enumerate(json.loads(raw), 1):
            source = record.get("gis_object_id")
            if not source or record.get("link_status") != "confirmed":
                continue
            group = groups.setdefault(source, {"source": source, "observations": []})
            group["observations"].append({
                "annotation": record["id"], "index": indices.get(time), "time_ms": time,
                "number": number, "revision": revision, **identities.get(record["id"], {}),
            })
    for source, group in groups.items():
        owner = memberships.get(source)
        obj = inventory.object_row(db, owner) if owner else None
        sections = list(inventory.object_sections(db, owner)) if owner and not obj["merged_into"] else []
        counts = Counter(row["time_ms"] for row in group["observations"])
        maximum = max(counts.values())
        occupants = list(db.execute("""SELECT l.time_ms,l.section_id,l.annotation_id
            FROM roof_frame_links_v1 l WHERE l.recording_id=?
            ORDER BY l.time_ms,l.section_id,l.annotation_id""", (workspace.recording_id,))) if sections else []
        section_ids = {row[0] for row in sections}
        group.update(inventory=owner, kind=obj["object_type"] if obj else "auxiliary",
                     inventory_revision=obj["revision"] if obj else None,
                     sections=[{"id": row[0], "label": row[1]} for row in sections],
                     occupants=[row for row in occupants if row[0] in counts and row[1] in section_ids],
                     distinct_frames=len(counts), maximum=maximum,
                     blocked=source in hidden or source not in objects or bool(obj and obj["merged_into"]),
                     provenance=reference(objects[source]) if source in objects else None)
    return groups, objects


def digest(value):
    return sha256(inventory.encode(value).encode()).hexdigest()


def plan(group, assignments):
    if not isinstance(assignments, dict) or not assignments:
        raise ValueError("Select at least one observation and roof")
    observations = {row["annotation"]: row for row in group["observations"]}
    sections = {row["id"]: row["label"] for row in group["sections"]}
    existing_labels = {label.casefold() for label in sections.values()}
    new_labels = {}
    occupied = {(time, section): key for time, section, key in group["occupants"]}
    changes = []
    for key, target in sorted(assignments.items()):
        if key not in observations:
            raise Conflict("A selected confirmed observation is no longer in this group")
        if not isinstance(target, dict) or set(target) not in ({"section"}, {"label"}):
            raise ValueError("Select an existing roof or enter a new roof label")
        row = observations[key]
        if "section" in target:
            section = inventory.text(target["section"])
            if section not in sections:
                raise Conflict("The selected roof is no longer available")
            label = sections[section]
            slot = section
        else:
            section = None
            label = inventory.text(target["label"])
            slot = ("new", label.casefold())
            if slot[1] in existing_labels:
                raise ValueError("Choose the existing roof with this label")
            label = new_labels.setdefault(slot, label)
        if row.get("section") and row["section"] != section:
            raise Conflict("An observation already belongs to a different roof")
        position = (row["time_ms"], slot)
        if occupied.get(position, key) != key:
            raise Conflict("Assign observations from the same frame to separate roof sections")
        occupied[position] = key
        changes.append({**row, "target_section": section, "target_label": label})
    return changes


def request(workspace, db, payload):
    if payload is None:
        groups, _ = snapshot(workspace, db)
        return {"groups": list(groups.values())}
    required = {"source", "kind", "assignments", "operator"}
    if not isinstance(payload, dict) or set(payload) not in (required, required | {"token"}):
        raise ValueError("Invalid reconciliation request")
    source = inventory.text(payload["source"], 1000)
    kind = inventory.text(payload["kind"])
    actor = inventory.text(payload["operator"], 120)
    committing = "token" in payload
    token = inventory.text(payload["token"]) if committing else None
    reviewed = {key: payload[key] for key in required}
    request_hash = digest(reviewed)
    receipt_id = f"{workspace.recording_id}/{token}"
    if committing:
        receipt = db.execute("""SELECT after FROM inventory_audit
            WHERE entity='inventory_reconciliation' AND entity_id=? AND action='assign'""",
            (receipt_id,)).fetchone()
        if receipt:
            result = json.loads(receipt[0])
            if result["request"] != request_hash:
                raise Conflict("Confirmation does not match the reviewed operation")
            return result
    groups, objects = snapshot(workspace, db)
    group = groups.get(source)
    if not group or group["blocked"]:
        raise Conflict("The confirmed GIS group is unavailable")
    if committing and token != digest([workspace.recording_id, group, reviewed]):
        raise Conflict("The group changed. Review a new preview before confirming.")
    if kind not in inventory.OBJECT_TYPES or (group["inventory"] and kind != group["kind"]):
        raise ValueError("Select a supported type or keep the existing building type")
    changes = plan(group, payload["assignments"])
    if not committing:
        return {"token": digest([workspace.recording_id, group, reviewed]), "inventory": group["inventory"],
                "kind": kind, "changes": changes}

    owner = group["inventory"]
    reason = "Assign reviewed observations in Inventory Reconciliation"
    if not owner:
        owner = inventory.create_object(db, actor, reason, kind)
        obj = objects[source]
        inventory.register_gis_source(db, obj, actor, reason)
        inventory.attach(db, owner, source, actor, reason, reference(obj))
    created = {}
    touched = set()
    for change in changes:
        key, time = change["annotation"], change["time_ms"]
        label, section = change["target_label"], change["target_section"]
        if change.get("section"):
            continue
        section = section or created.get(label)
        raw, = db.execute("SELECT records FROM frames WHERE recording_id=? AND time_ms=?",
                          (workspace.recording_id, time)).fetchone()
        records = json.loads(raw)
        roof_identity.apply(db, workspace.recording_id, time, {key: change}, records,
                            {"annotation": key, "inventory": owner, "section": section,
                             "label": None if section else label, "operator": actor})
        if not section:
            created[label] = roof_identity.frame_links(db, workspace.recording_id, time)[key]
        touched.add(time)
    db.executemany("UPDATE frames SET revision=revision+1 WHERE recording_id=? AND time_ms=?",
                   [(workspace.recording_id, time) for time in touched])
    result = {"inventory": owner, "assigned": len(changes), "request": request_hash}
    inventory.audit(db, "inventory_reconciliation", receipt_id, "assign", actor, reason,
                    before={"source": source, "inventory": group["inventory"], "changes": changes}, after=result)
    return result

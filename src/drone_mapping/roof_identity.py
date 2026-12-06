"""Private, explicit frame evidence for existing inventory roof sections."""
import json
from uuid import uuid4

from . import national_inventory as national


def migrated(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='roof_frame_links_v1'").fetchone()


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS roof_frame_links_v1 (
        annotation_id TEXT PRIMARY KEY NOT NULL,
        recording_id TEXT NOT NULL,
        time_ms INTEGER NOT NULL,
        section_id TEXT NOT NULL REFERENCES inventory_roof_sections(id),
        linked_at TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS roof_frame_links_section
                  ON roof_frame_links_v1(section_id, linked_at, annotation_id)""")
    db.execute("""CREATE INDEX IF NOT EXISTS roof_frame_links_location
                  ON roof_frame_links_v1(recording_id, time_ms)""")
    db.execute("""CREATE TABLE IF NOT EXISTS roof_recording_flights (
        recording_id TEXT PRIMARY KEY NOT NULL, flight_id TEXT NOT NULL
    )""")


def register_flight(db, recording, flight):
    flight = national.text(flight, 120)
    current = db.execute("SELECT flight_id FROM roof_recording_flights WHERE recording_id=?", (recording,)).fetchone()
    if current and current[0] != flight:
        raise ValueError("This recording already has a different local flight ID")
    if not current:
        db.execute("INSERT INTO roof_recording_flights VALUES (?, ?)", (recording, flight))


def frame_links(db, recording, time_ms):
    return dict(db.execute("""SELECT annotation_id, section_id FROM roof_frame_links_v1
                              WHERE recording_id=? AND time_ms=?""", (recording, time_ms)))


def frame_identities(db, recording, time_ms):
    return {annotation: {"section": section, "object": national.root(db, national.section_owner(db, section))}
            for annotation, section in frame_links(db, recording, time_ms).items()}


def apply(db, recording, time_ms, old, records, action):
    links = frame_links(db, recording, time_ms)
    keys = {row["id"] for row in records}
    if links.keys() - keys:
        raise ValueError("Unlink the roof section before deleting its annotation")
    if action is None:
        return
    if (not isinstance(action, dict) or set(action) !=
            {"annotation", "inventory", "section", "label", "operator"}):
        raise ValueError("Invalid roof section action")
    key = national.text(action["annotation"])
    actor = national.text(action["operator"], 120)
    if key not in old or key not in keys:
        raise ValueError("Select a saved annotation first")
    current = db.execute("""SELECT recording_id,time_ms,section_id FROM roof_frame_links_v1
                            WHERE annotation_id=?""", (key,)).fetchone()
    if current and current[:2] != (recording, time_ms):
        raise ValueError("Annotation identity is already assigned to another frame")
    previous = current[2] if current else None
    inventory, section, label = (action[name] for name in ("inventory", "section", "label"))
    reason = "Operator-selected roof section for saved video annotation"
    if inventory is None:
        if section is not None or label is not None:
            raise ValueError("Invalid roof unlink")
    else:
        inventory = national.text(inventory)
        national.active(db, inventory)
        if section is None:
            label = national.text(label)
            if any(row[1].casefold() == label.casefold() for row in national.object_sections(db, inventory)):
                raise ValueError("A section with this name already exists. Select the existing roof.")
            section = str(uuid4())
            db.execute("INSERT INTO inventory_roof_sections VALUES (?, ?, ?, ?)",
                       (section, inventory, label, national.timestamp()))
            national.audit(db, "section", section, "create", actor, reason, after=inventory)
        elif label is not None or national.root(db, national.section_owner(db, national.text(section))) != inventory:
            raise ValueError("Select a section belonging to the chosen inventory object")
    if previous == section:
        return
    if section and db.execute(
        """SELECT 1 FROM roof_frame_links_v1
           WHERE recording_id=? AND time_ms=? AND section_id=?""", (recording, time_ms, section)
    ).fetchone():
        raise ValueError("This roof section already has evidence from this frame")
    if previous:
        db.execute("DELETE FROM roof_frame_links_v1 WHERE annotation_id=?", (key,))
    if section:
        db.execute("INSERT INTO roof_frame_links_v1 VALUES (?, ?, ?, ?, ?)",
                   (key, recording, time_ms, section, national.timestamp()))
    national.audit(db, "roof_frame_link", key,
                   "change" if previous and section else "link" if section else "unlink", actor, reason,
                   {"section": previous, "recording": recording, "time_ms": time_ms},
                   {"section": section, "recording": recording, "time_ms": time_ms})


def mapped(db, hidden, frame_indices, recording):
    flights = dict(db.execute("SELECT recording_id, flight_id FROM roof_recording_flights"))
    objects = {key: {"id": key, "sources": [], "sections": [], "legacy_annotations": []} for (key,) in db.execute(
        "SELECT id FROM inventory_objects WHERE merged_into IS NULL ORDER BY id")}
    groups = {}
    for source, owner, raw in db.execute(
            "SELECT object_id, inventory_id, reference FROM inventory_members ORDER BY object_id"):
        if source in hidden or source.startswith("drone:"):
            continue
        data = json.loads(raw)
        groups[source] = national.root(db, owner)
        objects[groups[source]]["sources"].append({"id": source, "feature_id": data.get("feature_id")})
    sections = {}
    for key, owner, label in db.execute("SELECT id, inventory_id, label FROM inventory_roof_sections ORDER BY label,id"):
        sections[key] = {"id": key, "label": label, "frames": [], "evidence_status": "none"}
        objects[national.root(db, owner)]["sections"].append(sections[key])
    statuses = {}
    for section, owner, status in db.execute("""SELECT e.section_id,e.inventory_id,v.review_status
        FROM inventory_evidence e JOIN inventory_evidence_versions v ON e.id=v.evidence_id
        WHERE v.revision=(SELECT MAX(revision) FROM inventory_evidence_versions WHERE evidence_id=e.id)"""):
        statuses.setdefault(section or national.root(db, owner), set()).add(status)
    def evidence_status(key, has_frames):
        entries = statuses.get(key, set())
        return ", ".join(sorted(entries)) or ("unreviewed frame references" if has_frames else "none")

    links_by_frame = {}
    for annotation, rec, time_ms, section in db.execute(
            "SELECT annotation_id, recording_id, time_ms, section_id FROM roof_frame_links_v1"):
        links_by_frame.setdefault((rec, time_ms), {})[annotation] = section
    for rec, time_ms, raw in db.execute("SELECT recording_id,time_ms,records FROM frames ORDER BY recording_id,time_ms"):
        links = links_by_frame.get((rec, time_ms), {})
        for number, row in enumerate(json.loads(raw), 1):
            frame = {"recording": rec, "time_ms": time_ms, "annotation": row["id"], "number": number,
                     "index": frame_indices.get(time_ms) if rec == recording else None,
                     "gis_status": row.get("link_status", "unlinked")}
            if row["id"] in links:
                sections[links[row["id"]]]["frames"].append(frame)
            source = row.get("gis_object_id")
            if row.get("link_status") == "confirmed" and source in groups:
                obj = objects[groups[source]]
                if not any(section["id"] == links.get(row["id"]) for section in obj["sections"]):
                    obj["legacy_annotations"].append(frame)
    for obj in objects.values():
        frames = list(obj["legacy_annotations"])
        for section in obj["sections"]:
            section["frames"].sort(key=lambda frame: (frame["recording"], frame["time_ms"], frame["annotation"]))
            section["evidence_status"] = evidence_status(section["id"], section["frames"])
            frames.extend(section["frames"])
        for item in [obj, *obj["sections"]]:
            entries = frames if item is obj else item["frames"]
            item["frame_count"] = len({(f["recording"], f["time_ms"]) for f in entries})
            recordings = {f["recording"] for f in entries}
            item["flight_count"] = len({flights[rec] for rec in recordings & flights.keys()})
            item["unassigned_recordings"] = len(recordings - flights.keys())
        obj["evidence_status"] = evidence_status(obj["id"], frames)
    return list(objects.values())

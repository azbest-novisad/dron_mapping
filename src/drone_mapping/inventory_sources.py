"""Transactional source imports and explicitly reviewed inventory associations."""
import argparse
from collections import Counter, defaultdict, deque
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from shapely import STRtree
from shapely.geometry import MultiPolygon, Polygon, shape

from .google_earth import canonical_json, digest, read_source, parse_source
from . import national_inventory as national
from . import gis_recovery as recovery


def now():
    return datetime.now(timezone.utc).isoformat()


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS earth_sources (
        source_key TEXT, sha256 TEXT, source_file TEXT NOT NULL, operator TEXT NOT NULL,
        imported_at TEXT NOT NULL, original_file BLOB NOT NULL,
        PRIMARY KEY (source_key, sha256)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS earth_object_revisions (
        id TEXT, revision INTEGER, source_key TEXT NOT NULL, record TEXT NOT NULL,
        PRIMARY KEY (id, revision)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS earth_source_idx ON earth_object_revisions(source_key, id, revision)")
    db.execute("""CREATE TABLE IF NOT EXISTS inventory_members (
        object_id TEXT PRIMARY KEY, inventory_id TEXT NOT NULL, reference TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS inventory_link_audit (
        sequence INTEGER PRIMARY KEY, inventory_id TEXT NOT NULL, operator TEXT NOT NULL,
        linked_at TEXT NOT NULL, action TEXT NOT NULL, references_json TEXT NOT NULL
    )""")


def earth_objects(db, source_key=None):
    where = "WHERE source_key = ?" if source_key is not None else ""
    return [json.loads(row[0]) for row in db.execute(f"""
        SELECT record FROM earth_object_revisions JOIN (
            SELECT id, MAX(revision) AS latest FROM earth_object_revisions {where} GROUP BY id
        ) current USING (id) WHERE revision = latest ORDER BY id
    """, (source_key,) if source_key is not None else ())]


def members(db):
    return dict(db.execute("SELECT object_id, inventory_id FROM inventory_members"))


def visible_earth(record):
    edits = record.get("working_edits", {})
    return {
        "id": record["id"], "source": "Google Earth · " + record["source_file"],
        "source_type": "google_earth", "feature_id": record["source_feature_id"],
        "label": edits.get("label") or record["source_name"] or "Placemark " + str(record["metadata"]["placemark_index"]),
        "source_description": record["source_description"], "source_file": record["source_file"],
        "working_description": edits.get("description", ""),
        "geometry": edits.get("geometry", record["normalized_geometry"]), "geometry_type": record["geometry_type"],
        "review_status": record["review_status"], "geometry_issue": record["metadata"]["geometry_issue"],
        "revision": record["revision"], "polygons": [],
    }


def reference(obj):
    return {key: obj[key] for key in (
        "id", "source", "feature_id", "source_type", "source_file", "revision",
    ) if key in obj}


class CandidateIndex:
    def __init__(self, objects):
        entries = []
        for obj in objects:
            if obj.get("geometry"):
                geom = shape(obj["geometry"])
            elif obj.get("polygons"):
                geom = MultiPolygon([Polygon(rings[0], rings[1:]) for rings in obj["polygons"]])
            else:
                continue
            if geom.is_valid and not geom.is_empty:
                entries.append((obj, geom))
        self.objects = [obj for obj, _ in entries]
        self.tree = STRtree([geom for _, geom in entries])

    def candidates(self, imported, limit=20):
        geom = imported.get("normalized_geometry")
        if not geom:
            return []
        matches = self.tree.query(shape(geom), predicate="intersects")
        result = []
        for index in matches:
            obj = self.objects[index]
            if obj["id"] != imported.get("id"):
                result.append(obj)
                if len(result) == limit:
                    break
        return result


def feature_anchor(entry):
    meta = entry["metadata"]
    if entry["source_feature_id"]:
        return ("id", meta["member"], entry["source_feature_id"])
    return ("anonymous", meta["member"], tuple(meta["folders"]), entry["source_name"])


def fingerprint(entry):
    return digest(entry["normalized_geometry"] or entry["original_geometry"])


def content_signature(entry):
    meta = entry["metadata"]
    return digest([entry["source_feature_id"], entry["source_name"], entry["source_description"],
                   entry["geometry_type"], entry["original_geometry"], meta["placemark_xml"], meta["folders"]])


def plan_import(previous, incoming):
    groups = defaultdict(list)
    old_groups = defaultdict(list)
    for entry in previous:
        old_groups[feature_anchor(entry)].append(entry)
    for entry in incoming:
        groups[feature_anchor(entry)].append(entry)
    plan = []
    for anchor, entries in groups.items():
        old = old_groups[anchor].copy()
        if anchor[0] == "id":
            if len(entries) != 1 or len(old) > 1:
                raise ValueError("Duplicate explicit Placemark ID; resolve the source conflict before import")
            plan.append((entries[0], old[0] if old else None))
            continue
        by_signature = defaultdict(deque)
        for prior in old:
            by_signature[content_signature(prior)].append(prior)
        unmatched = []
        for entry in entries:
            exact = by_signature[content_signature(entry)]
            if exact:
                plan.append((entry, exact.popleft()))
            else:
                unmatched.append(entry)
        old_by_geometry = defaultdict(list)
        for remaining in by_signature.values():
            for prior in remaining:
                old_by_geometry[fingerprint(prior)].append(prior)
        unmatched_by_geometry = Counter(map(fingerprint, unmatched))
        unresolved = []
        for entry in unmatched:
            geometry_key = fingerprint(entry)
            matches = old_by_geometry[geometry_key]
            if len(matches) == unmatched_by_geometry[geometry_key] == 1:
                plan.append((entry, matches.pop()))
            else:
                unresolved.append(entry)
        old = [prior for entries in old_by_geometry.values() for prior in entries]
        unmatched = unresolved
        if unmatched and old and (len(unmatched) != 1 or len(old) != 1):
            raise ValueError("Ambiguous changed Placemark without a unique ID; resolve the source conflict before import")
        plan.extend((entry, old[0] if old else None) for entry in unmatched)
    return sorted(plan, key=lambda item: item[0]["metadata"]["placemark_index"])


def import_source(storage, path, *, source_key=None, operator=None, update=False, expect=None, osm=()):
    path = Path(path)
    raw, incoming = read_source(path)
    return store_import(storage, path.name, raw, incoming, source_key=source_key, operator=operator,
                        update=update, expect=expect, osm=osm)


def import_uploaded_source(storage, filename, raw, *, operator=None, update=False, expect=None, osm=()):
    if (not filename or len(filename) > 240 or any(char in filename for char in "/\\:\0")
            or any(ord(char) < 32 for char in filename)):
        raise ValueError("Invalid local KML/KMZ filename")
    incoming = parse_source(raw, Path(filename).suffix.lower())
    return store_import(storage, filename, raw, incoming, operator=operator, update=update, expect=expect, osm=osm)


def store_import(storage, filename, raw, incoming, *, source_key=None, operator=None, update=False, expect=None, osm=()):
    checksum = sha256(raw).hexdigest()
    key = source_key or filename.casefold()
    if not 1 <= len(key.strip()) <= 240:
        raise ValueError("Use a stable source key of at most 240 characters")
    if expect is not None and (not operator or not 1 <= len(operator.strip()) <= 120):
        raise ValueError("Import requires an operator of at most 120 characters")
    with closing(storage.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE" if expect is not None else "BEGIN")
        previous = earth_objects(db, key)
        latest = db.execute("SELECT sha256 FROM earth_sources WHERE source_key=? ORDER BY rowid DESC LIMIT 1",
                            (key,)).fetchone()
        latest = latest[0] if latest else None
        token = digest([key, checksum, latest, update])
        if expect is not None and expect != token:
            raise ValueError("Import preview is stale; run the preview again")
        unchanged_source = latest == checksum
        plan = plan_import(previous, incoming)
        counts = Counter()
        for item in incoming:
            counts.update(item["metadata"]["geometry_counts"])
        old_ids = {prior["id"] for _, prior in plan if prior}
        hidden = recovery.tombstones(db)
        candidates = CandidateIndex(obj for obj in [
            *osm, *storage.local_objects(db), *(visible_earth(r) for r in earth_objects(db)),
        ] if obj["id"] not in hidden)
        issues, hints = [], []
        deltas = Counter()
        batch_index = CandidateIndex([{"id": f"batch:{entry['metadata']['placemark_index']}",
                                       "geometry": entry["normalized_geometry"]} for entry in incoming])
        for entry, prior in plan:
            index = entry["metadata"]["placemark_index"]
            if entry["review_status"] == "invalid":
                issues.append({"placemark": index, "issue": entry["metadata"]["geometry_issue"]})
            matches = [obj for obj in candidates.candidates({**entry, "id": prior["id"] if prior else None})]
            batch = batch_index.candidates({**entry, "id": f"batch:{index}"})
            if matches or batch:
                hints.append({"placemark": index, "loaded_matches": dict(Counter(
                    "IMPORTED" if obj.get("source_type") == "google_earth" else
                    "MANUAL" if obj["id"].startswith("local:") else "OSM" for obj in matches
                )), "source_matches": [int(obj["id"].split(":")[1]) for obj in batch]})
            changed = not prior or content_signature(entry) != content_signature(prior)
            deltas["added" if not prior else "updated" if changed else "unchanged"] += 1
        summary = {"placemarks": len(incoming), "points": counts["Point"], "lines": counts["LineString"],
                   "polygons": counts["Polygon"], "valid": len(incoming) - len(issues), "invalid": len(issues),
                   "potential_duplicates": len(hints), "invalid_records": issues, "duplicate_candidates": hints,
                   "added": deltas["added"], "updated": deltas["updated"], "unchanged": deltas["unchanged"],
                   "missing_retained": len(previous) - len(old_ids), "token": token,
                   "requires_update": bool(latest and not unchanged_source and not update)}
        if expect is None or unchanged_source:
            return summary
        if latest and not update:
            raise ValueError("Source changed; preview and confirm with --update")
        if db.execute("SELECT 1 FROM earth_sources WHERE source_key=? AND sha256=?", (key, checksum)).fetchone():
            raise ValueError("Source matches an older archived version; use a new source version instead of reverting")
        timestamp = now()
        batch_id = recovery.batch(db, key, checksum, filename, operator.strip(), timestamp)
        summary["batch_id"] = batch_id
        db.execute("INSERT INTO earth_sources VALUES (?, ?, ?, ?, ?, ?)",
                   (key, checksum, filename, operator.strip(), timestamp, raw))
        indexed = {}
        for entry, prior in plan:
            index = entry["metadata"]["placemark_index"]
            if prior and content_signature(entry) == content_signature(prior):
                indexed[index] = prior
                continue
            if prior and prior["id"] in hidden:
                raise ValueError("Restore the archived source before updating it")
            record = {**entry, "id": prior["id"] if prior else "earth:" + str(uuid4()),
                      "revision": prior["revision"] + 1 if prior else 1, "source_type": "google_earth",
                      "source_file": filename, "source_sha256": checksum, "source_key": key, "origin": "imported",
                      "imported_at": timestamp, "operator": operator.strip()}
            if prior and "working_edits" in prior:
                record["working_edits"] = prior["working_edits"]
                if entry["geometry_type"] != prior["geometry_type"]:
                    record["working_edits"] = {key: value for key, value in prior["working_edits"].items()
                                               if key != "geometry"}
            db.execute("INSERT INTO earth_object_revisions VALUES (?, ?, ?, ?)",
                       (record["id"], record["revision"], key, canonical_json(record)))
            national.register_gis_source(db, record, operator, "Import Google Earth source revision")
            db.execute("INSERT INTO gis_import_batch_items VALUES (?, ?, ?, ?)",
                       (batch_id, record["id"], record["revision"], int(prior is None)))
            indexed[index] = record
        for index, record in indexed.items():
            for obj in candidates.candidates(record):
                national.register_gis_source(db, obj, operator, "Index import duplicate candidate")
                national.queue_candidate(db, record["id"], obj["id"], "system", "Intersecting import geometries")
            for match in batch_index.candidates({**record, "id": f"batch:{index}"}):
                other = indexed[int(match["id"].split(":")[1])]
                national.queue_candidate(db, record["id"], other["id"], "system", "Intersecting import geometries")
        return summary


def link_members(db, left, right, operator):
    ids = (left["id"], right["id"])
    memberships = members(db)
    first, second = (memberships.get(key) for key in ids)
    if first and second and first != second:
        raise ValueError("These sources belong to different inventory objects")
    if first and first == second:
        return first
    kind = next((obj.get("object_type") for obj in (left, right)
                 if obj.get("object_type") in national.OBJECT_TYPES), "other")
    inventory_id = first or second or national.create_object(db, operator, "Explicit GIS source association", kind)
    for obj in (left, right):
        national.register_gis_source(db, obj, operator, "Index source used in explicit GIS association")
        national.attach(db, inventory_id, obj["id"], operator, "Explicit GIS source association", reference(obj))
    pair = sorted(ids)
    if db.execute("""UPDATE inventory_duplicates SET state='resolved' WHERE left_id=? AND right_id=?
                     AND state='pending'""", pair).rowcount:
        national.audit(db, "duplicate", pair[0], "resolved", operator, "Explicit GIS source association",
                       "pending", {"other": pair[1], "status": "resolved"})
    db.execute("""INSERT INTO inventory_link_audit (inventory_id, operator, linked_at, action, references_json)
                  VALUES (?, ?, ?, ?, ?)""",
               (inventory_id, operator, now(), "manual_link", canonical_json([reference(left), reference(right)])))
    return inventory_id


def main():
    from .annotation_workspace import WorkspaceStorage
    from .camera_gis_preview import load_objects

    parser = argparse.ArgumentParser(description="Preview or confirm a private Google Earth inventory import")
    parser.add_argument("source", type=Path)
    parser.add_argument("--source-key", help="Stable logical key, defaults to the source basename")
    parser.add_argument("--objects", action="append", type=Path, default=[], help="Local OSM GeoJSON for candidates")
    parser.add_argument("--objects-crs")
    parser.add_argument("--operator")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--apply", metavar="PREVIEW_TOKEN", help="Commit the previously reviewed preview")
    args = parser.parse_args()
    if args.apply is not None and not args.operator:
        parser.error("--apply requires --operator")
    try:
        osm = [obj for path in args.objects for obj in load_objects(path, args.objects_crs, include_original=True)]
    except (OSError, ValueError):
        parser.error("Could not load the local OSM candidate layer")
    try:
        storage = WorkspaceStorage(Path("outputs/annotation_workspace"))
        result = import_source(storage, args.source, source_key=args.source_key, operator=args.operator,
                               update=args.update, expect=args.apply, osm=osm)
    except (OSError, sqlite3.Error):
        parser.error("Could not read the local source or access private inventory storage")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

"""Local annotation storage and validation for the camera GIS workspace."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import sqlite3
from stat import FILE_ATTRIBUTE_REPARSE_POINT
from tempfile import mkstemp
from threading import Lock
from uuid import uuid4

from pyproj import Transformer
from pyproj.exceptions import ProjError
from shapely.geometry import Polygon, box
from .inventory_sources import CandidateIndex, earth_objects, link_members, members, migrate, reference, visible_earth
from . import frame_bookmarks, national_inventory as national, reconciliation, roof_identity
from . import gis_recovery as recovery


MATERIALS = {"unknown", "visually_suspected_fibre_cement", "other"}
REVIEWS = {"draft", "submitted", "approved", "needs_changes"}
LINKS = {"unlinked", "proposed", "confirmed"}
ANNOTATION_ID = re.compile(r"[0-9a-f]{32}")
OBJECT_TYPES = {"auxiliary", "garage", "canopy", "other"}
GEOMETRY_STATUSES = {"approximate", "orthophoto_traced", "independently_verified"}


class RevisionConflict(ValueError):
    pass


def jpeg_size(data: bytes) -> tuple[int, int]:
    offset = 2
    while data[:2] == b"\xff\xd8" and offset + 9 <= len(data) and data[offset] == 255:
        marker = data[offset + 1]
        length = int.from_bytes(data[offset + 2:offset + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            height = int.from_bytes(data[offset + 5:offset + 7], "big")
            width = int.from_bytes(data[offset + 7:offset + 9], "big")
            if width and height:
                return width, height
            break
        if length < 2 or marker == 0xDA:
            break
        offset += length + 2
    raise ValueError("Could not determine decoded frame dimensions")


class WorkspaceStorage:
    def __init__(self, directory: Path):
        self.directory = directory.absolute()
        self.database = self.directory / "annotations.sqlite3"
        self.check_paths()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(self.database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if (not national.migrated(connection) or not recovery.migrated(connection)
                    or not roof_identity.migrated(connection) or not frame_bookmarks.migrated(connection)) and connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                self.backup()
            connection.execute("""
                CREATE TABLE IF NOT EXISTS frames (
                    recording_id TEXT, time_ms INTEGER, revision INTEGER, records TEXT,
                    PRIMARY KEY (recording_id, time_ms)
                )
            """)
            connection.execute("""CREATE TABLE IF NOT EXISTS gis_object_revisions (
                id TEXT, revision INTEGER, record TEXT NOT NULL, PRIMARY KEY (id, revision)
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS gis_link_revisions (
                recording_id TEXT, time_ms INTEGER, annotation_id TEXT, revision INTEGER, record TEXT NOT NULL,
                PRIMARY KEY (recording_id, time_ms, annotation_id, revision)
            )""")
            migrate(connection)
            national.migrate(connection)
            recovery.migrate(connection)
            roof_identity.migrate(connection)
            frame_bookmarks.migrate(connection)

    def backup(self):
        """Back up the committed database, including committed WAL pages."""
        self.check_paths()
        folder = self.directory / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        if (not folder.is_dir() or folder.is_symlink() or
                getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Backup requires a private local directory")
        handle, destination = mkstemp(prefix="pre-workspace-", suffix=".sqlite3", dir=folder)
        os.close(handle)
        try:
            with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as source, closing(
                    sqlite3.connect(destination)) as backup:
                source.backup(backup)
                if backup.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError("SQLite backup failed integrity verification")
        except BaseException:
            Path(destination).unlink(missing_ok=True)
            raise
        return Path(destination)

    @staticmethod
    def reference(obj):
        return {key: obj[key] for key in ("id", "source", "feature_id") if key in obj}

    def local_objects(self, connection):
        return [json.loads(row[0]) for row in connection.execute("""
            SELECT record FROM gis_object_revisions JOIN (
                SELECT id, MAX(revision) AS latest FROM gis_object_revisions GROUP BY id
            ) current USING (id) WHERE revision = latest ORDER BY id
        """)]

    def check_paths(self):
        paths = [self.directory, *self.directory.parents]
        paths.extend(self.database.with_name(self.database.name + suffix)
                     for suffix in ("", "-journal", "-wal", "-shm"))
        for path in paths:
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if path.is_symlink() or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("Workspace storage must use regular local paths")
            if path in paths[-4:] and (not path.is_file() or info.st_nlink != 1):
                raise ValueError("Workspace database must use regular local files")

    def connect(self):
        self.check_paths()
        db = sqlite3.connect(self.database, timeout=5)
        db.execute("PRAGMA foreign_keys=ON")
        return db


class AnnotationWorkspace(WorkspaceStorage):
    def __init__(self, directory: Path, video: Path, preview: dict, basemap=None):
        self.basemap = basemap
        self.osm = {obj["id"]: obj for obj in preview["objects"]}
        self.objects = {key: self.reference(obj) for key, obj in self.osm.items()}
        self.imported_polygons = [Polygon(rings[0], rings[1:]) for obj in self.osm.values()
                                  for rings in obj.get("polygons", []) if len(obj["polygons"]) == 1]
        if len(self.objects) != len(preview["objects"]):
            raise ValueError("Duplicate GIS object IDs. Use distinct layer filenames and feature IDs.")
        seconds = [point["seconds"] for point in preview["points"]]
        if any(not 0 <= time <= (2**53 - 1) / 1000 for time in seconds):
            raise ValueError("Workspace frame time is outside the supported range")
        self.times = [int(time * 1000 + 0.5) for time in seconds]
        if any(time > 2**53 - 1 for time in self.times) or len(set(self.times)) != len(self.times):
            raise ValueError("Workspace requires unique frame times at millisecond precision")
        with video.open("rb") as source:
            self.recording_id = file_digest(source, "sha256").hexdigest()
        self.dimensions = {}
        self.duration_ms = None
        self.lock = Lock()
        super().__init__(directory)
        if preview.get("flight_id") is not None:
            with closing(self.connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                roof_identity.register_flight(connection, self.recording_id, preview["flight_id"])

    def bookmarks(self, payload=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if payload is not None else "BEGIN")
            if payload is not None:
                frame_bookmarks.apply(db, self.recording_id, payload, self.duration_ms)
            return frame_bookmarks.list_for_recording(db, self.recording_id)

    def inventory_view(self):
        data = self.gis_state()
        return data["manual"], data["imported"]

    def edit_earth(self, payload):
        if (not isinstance(payload, dict) or set(payload) !=
                {"id", "revision", "label", "description", "coordinates", "operator"}):
            raise ValueError("Invalid Google Earth edit")
        key = national.text(payload["id"])
        actor = national.text(payload["operator"], 120)
        label = national.text(payload["label"])
        description = payload["description"]
        if not key.startswith("earth:") or type(payload["revision"]) is not int:
            raise ValueError("Select a Google Earth feature")
        if not isinstance(description, str) or len(description) > 2000:
            raise ValueError("Working description is limited to 2000 characters")
        coordinates = payload["coordinates"]
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT revision, source_key, record FROM earth_object_revisions
                                WHERE id=? ORDER BY revision DESC LIMIT 1""", (key,)).fetchone()
            if not row or key in recovery.tombstones(db):
                raise ValueError("Select an active Google Earth feature")
            revision, source_key, raw = row
            if revision != payload["revision"]:
                raise RevisionConflict("Record changed. Select it again before editing.")
            record = json.loads(raw)
            prior = record.get("working_edits", {})
            changes = {**prior, "label": label, "description": description.strip()}
            if coordinates is not None:
                if (record["geometry_type"] != "Point" or not isinstance(coordinates, list) or len(coordinates) != 2
                        or any(type(value) not in (int, float) or not -limit <= value <= limit
                               for value, limit in zip(coordinates, (180, 90)))):
                    raise ValueError("Enter valid WGS84 longitude and latitude for a point feature.")
                existing_geometry = visible_earth(record)["geometry"] or {}
                if coordinates != existing_geometry.get("coordinates"):
                    changes["geometry"] = {"type": "Point", "coordinates": coordinates}
            if changes != prior:
                record.update(revision=revision + 1, revision_kind="working_edit", working_edits=changes)
                db.execute("INSERT INTO earth_object_revisions VALUES (?, ?, ?, ?)",
                           (key, revision + 1, source_key, national.encode(record)))
                national.audit(db, "earth_record", key, "edit", actor, "Edit working record", prior, changes)
        return {"state": self.gis_state()}

    def gis_state(self):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN")
            hidden = recovery.tombstones(connection)
            return {
                "manual": [obj for obj in self.local_objects(connection) if obj["id"] not in hidden],
                "imported": [visible_earth(obj) for obj in earth_objects(connection) if obj["id"] not in hidden],
                "flags": recovery.map_flags(connection),
            }

    def recovery_request(self, payload):
        with closing(self.connect()) as db, db:
            if payload == {}:
                db.execute("BEGIN")
                return {"batches": recovery.history(db), "archived": [
                    recovery.source_info(db, key) for (key,) in db.execute(
                        "SELECT source_id FROM gis_tombstones WHERE batch_id IS NULL ORDER BY removed_at DESC")
                ]}
            if (not isinstance(payload, dict) or set(payload) not in (
                    {"kind", "id", "restore"}, {"kind", "id", "restore", "token", "operator"})
                    or not isinstance(payload["id"], str) or type(payload["restore"]) is not bool):
                raise ValueError("Invalid private recovery request")
            arguments = (payload["kind"], payload["id"], payload["restore"])
            db.execute("BEGIN IMMEDIATE" if "token" in payload else "BEGIN")
            if "token" not in payload:
                return recovery.preview(db, *arguments)
            recovery.apply(db, *arguments, payload["token"], payload["operator"])
        return {"state": self.gis_state()}

    def inventory_details(self, entry):
        if not isinstance(entry, dict) or set(entry) not in ({"id"}, {"id", "target", "operator", "expected"}):
            raise ValueError("Invalid inventory association")
        key, target = entry["id"], entry.get("target")
        writing = "target" in entry
        if (not isinstance(key, str) or (writing and (not isinstance(target, str) or target == key or
                not isinstance(entry["operator"], str) or not 1 <= len(entry["operator"].strip()) <= 120 or
                not isinstance(entry["expected"], dict) or set(entry["expected"]) != {key, target}))):
            raise ValueError("Select two distinct objects and enter an operator")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            imported = {obj["id"]: obj for obj in earth_objects(db)}
            local = {obj["id"]: obj for obj in self.local_objects(db)}
            hidden = recovery.tombstones(db)
            objects = {**self.osm, **{key: obj for key, obj in local.items() if key not in hidden},
                       **{identifier: visible_earth(obj) for identifier, obj in imported.items() if identifier not in hidden}}
            if key not in objects or (writing and target not in objects):
                raise ValueError("Unknown inventory source")
            groups = members(db)
            if writing:
                if any(entry["expected"][item] != groups.get(item) for item in (key, target)):
                    raise RevisionConflict("Inventory membership changed. Select the sources again.")
                if all(identifier not in imported for identifier in (key, target)) and (
                        (key in local) == (target in local)):
                    raise ValueError("Select a different source type to associate")
                if any(item in local and not local[item]["polygons"] for item in (key, target)):
                    raise ValueError("Locate the manual object before associating its geometry")
                link_members(db, objects[key], objects[target], entry["operator"].strip())
                groups = members(db)
            group = groups.get(key)
            def choice(obj):
                return {**reference(obj), "label": obj["label"], "inventory_id": groups.get(obj["id"])}
            connected = [choice(objects[item]) if item in objects else
                         json.loads(db.execute("SELECT reference FROM inventory_members WHERE object_id=?",
                                               (item,)).fetchone()[0])
                         for item, value in groups.items() if group and value == group and item != key]
            candidates = []
            if key in imported and not writing:
                index = CandidateIndex(objects.values())
                for obj in index.candidates(imported[key]):
                    if group and groups.get(obj["id"]) == group:
                        continue
                    national.register_gis_source(db, obj, "system", "Index GIS duplicate candidate")
                    national.queue_candidate(db, key, obj["id"], "system", "Intersecting GIS source geometries")
                    left, right = sorted((key, obj["id"]))
                    state = db.execute("SELECT state FROM inventory_duplicates WHERE left_id=? AND right_id=?",
                                       (left, right)).fetchone()
                    if state == ("pending",):
                        candidates.append(choice(obj))
            canonical = [row[0] for row in db.execute("""
                SELECT DISTINCT m.inventory_id FROM inventory_duplicates d JOIN inventory_members m
                ON m.object_id=CASE WHEN d.left_id=? THEN d.right_id ELSE d.left_id END
                WHERE d.state='pending' AND ? IN (d.left_id, d.right_id)
                ORDER BY m.inventory_id
            """, (key, key)) if row[0] != group]
            return {"id": key, "inventory_id": group, "related": connected, "candidates": candidates,
                    "canonical_candidates": canonical}

    def load_objects(self):
        with closing(self.connect()) as connection:
            hidden = recovery.tombstones(connection)
            return [obj for obj in self.local_objects(connection) if obj["id"] not in hidden]

    def save_object(self, entry):
        fields = {"id", "revision", "object_type", "geometry_status", "ring", "operator", "evidence"}
        if not isinstance(entry, dict) or set(entry) != fields or type(entry["revision"]) is not int:
            raise ValueError("Invalid GIS object fields")
        kind, status = entry["object_type"], entry["geometry_status"]
        if not isinstance(kind, str) or kind not in OBJECT_TYPES:
            raise ValueError("Invalid object type")
        if not isinstance(status, str) or status not in GEOMETRY_STATUSES:
            raise ValueError("Invalid geometry status")
        operator, evidence = entry["operator"], entry["evidence"]
        if (not isinstance(operator, str) or not 1 <= len(operator.strip()) <= 120
                or not isinstance(evidence, str) or len(evidence) > 500):
            raise ValueError("Enter an operator and use at most 500 characters for evidence")
        if status != "approximate" and (self.basemap is None or entry["ring"] is None):
            raise ValueError("A georeferenced orthophoto and a polygon are required for this status")
        if status == "independently_verified" and not evidence.strip():
            raise ValueError("Record the independent verification source")
        ring = entry["ring"]
        polygons, native_ring = [], None
        crs = "OGC:CRS84"
        source = "location_pending"
        if ring is not None:
            if (not isinstance(ring, list) or not 3 <= len(ring) <= 500 or any(
                not isinstance(point, list) or len(point) != 2 or
                any(type(value) not in (int, float) or not -limit <= value <= limit
                    for value, limit in zip(point, (180, 90))) for point in ring
            )):
                raise ValueError("Invalid longitude/latitude vertices")
            shape = Polygon(ring)
            if (len(set(map(tuple, ring))) != len(ring) or not shape.is_valid or
                    shape.area == 0 or shape.bounds[2] - shape.bounds[0] >= 180):
                raise ValueError("Use a valid polygon with distinct vertices")
            ring = [*ring, ring[0]]
            polygons = [[ring]]
            native_ring = ring
            source = "operator_estimate"
            if self.basemap is not None:
                native_crs = self.basemap.metadata["source_crs"]
                transform = Transformer.from_crs(crs, native_crs, always_xy=True)
                try:
                    transformed = [transform.transform(*point, errcheck=True) for point in ring]
                except ProjError:
                    raise ValueError("Polygon cannot be converted to the raster CRS") from None
                if status != "approximate":
                    inverse = self.basemap.source_to_pixel
                    pixels = Polygon([(inverse.a * x + inverse.b * y + inverse.c,
                                       inverse.d * x + inverse.e * y + inverse.f) for x, y in transformed])
                    if not pixels.is_valid or not box(0, 0, *self.basemap.source_size).covers(pixels):
                        raise ValueError("Trace the polygon within the georeferenced raster footprint")
                    source = self.basemap.path.name
                crs, native_ring = native_crs, transformed
        with self.lock, closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = {obj["id"]: obj for obj in self.local_objects(connection)}
            if isinstance(entry["id"], str) and entry["id"] in recovery.tombstones(connection):
                raise ValueError("Restore this GIS record before editing")
            key = entry["id"]
            if key is None:
                prior = {}
                key = "local:" + str(uuid4())
            elif isinstance(key, str) and key in existing:
                prior = existing[key]
            else:
                raise ValueError("Unknown local GIS object")
            if entry["revision"] != prior.get("revision", 0):
                raise RevisionConflict("GIS object changed in another tab. Reload the page.")
            if polygons and any(other["polygons"] and Polygon(other["polygons"][0][0]).equals(shape)
                                for identifier, other in existing.items() if identifier != key):
                raise ValueError("A local GIS object already uses this polygon")
            if polygons and any(imported.bounds == shape.bounds and imported.equals(shape)
                                for imported in self.imported_polygons):
                raise ValueError("An imported building already uses this polygon. Select it on the map.")
            now = datetime.now(timezone.utc).isoformat()
            record = {"id": key, "revision": entry["revision"] + 1, "object_type": kind,
                      "label": f"{kind} · {status}" if polygons else f"{kind} · location pending",
                      "source": "local GIS", "geometry_source": source, "geometry_status": status,
                      "polygons": polygons, "native_ring": native_ring, "crs": crs if polygons else None,
                      "operator": operator.strip(), "evidence": evidence.strip(), "origin": "local_operator",
                      "created_at": prior.get("created_at", now), "updated_at": now}
            connection.execute("INSERT INTO gis_object_revisions VALUES (?, ?, ?)",
                               (key, record["revision"], json.dumps(record, allow_nan=False)))
            national.register_gis_source(connection, record, operator, "Save private manual GIS revision")
        return record

    def frame(self, connection, index):
        row = connection.execute(
            "SELECT revision, records FROM frames WHERE recording_id=? AND time_ms=?",
            (self.recording_id, self.times[index]),
        ).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, [])

    def load(self, index):
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN")
            revision, annotations = self.frame(connection, index)
            roofs = roof_identity.frame_identities(connection, self.recording_id, self.times[index])
        return {"revision": revision, "annotations": annotations, **({"roof_links": roofs} if roofs else {})}

    def mapped_roofs(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            return roof_identity.mapped(db, recovery.tombstones(db),
                                        {time: i for i, time in enumerate(self.times)}, self.recording_id)

    def reconcile(self, payload=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if isinstance(payload, dict) and "token" in payload else "BEGIN")
            try:
                return reconciliation.request(self, db, payload)
            except reconciliation.Conflict as exc:
                raise RevisionConflict(str(exc)) from exc

    def annotation_audit(self, index=None):
        indices = {time: index for index, time in enumerate(self.times)}
        counts = dict.fromkeys(("total", "confirmed", "proposed", "unlinked",
                                "inventory_assigned", "section_assigned"), 0)
        outstanding, observations, incomplete = [], [], []
        frames, buildings, sections = set(), set(), set()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            hidden = recovery.tombstones(db)
            groups = members(db)
            if index is None:
                saved_frames = ((time, json.loads(raw)) for time, raw in db.execute(
                    "SELECT time_ms, records FROM frames WHERE recording_id=? ORDER BY time_ms",
                    (self.recording_id,)))
            else:
                _, records = self.frame(db, index)
                saved_frames = [(self.times[index], records)]
            for time, records in saved_frames:
                identities = roof_identity.frame_identities(db, self.recording_id, time)
                for number, record in enumerate(records, 1):
                    source = record.get("gis_object_id")
                    status = record.get("link_status")
                    gis = status if source and status in ("confirmed", "proposed") else "unlinked"
                    identity = identities.get(record["id"], {})
                    owner = groups.get(source) if gis == "confirmed" and source not in hidden else None
                    inventory = identity.get("object") or (national.root(db, owner) if owner else None)
                    section = identity.get("section")
                    counts["total"] += 1
                    counts[gis] += 1
                    counts["inventory_assigned"] += bool(inventory)
                    counts["section_assigned"] += bool(section)
                    frames.add(time)
                    if inventory:
                        buildings.add(inventory)
                    if section:
                        sections.add(section)
                    observation = {"index": indices.get(time), "time_ms": time, "number": number,
                                   "annotation": record["id"], "gis": gis,
                                   "inventory": bool(inventory), "section": bool(section)}
                    if index is not None:
                        observations.append(observation)
                    mapping_incomplete = gis != "confirmed" or not inventory or not section
                    if mapping_incomplete:
                        outstanding.append(observation)
                    if index is None:
                        material_review = record.get("material") == "unknown" or record.get("review_status") != "approved"
                        if mapping_incomplete or material_review:
                            incomplete.append({**observation, "material_review": material_review})
        counts.update(inventory_unassigned=counts["total"] - counts["inventory_assigned"],
                      section_unassigned=counts["total"] - counts["section_assigned"],
                      distinct_frames=len(frames), distinct_buildings=len(buildings), distinct_sections=len(sections))
        result = {"counts": counts, "outstanding": outstanding}
        if index is not None:
            result.update(index=index, timepoints=len(self.times), observations=observations)
        else:
            result["incomplete"] = incomplete
        return result

    def save(self, index, payload):
        fields = {"revision", "annotations"}
        if (not isinstance(payload, dict) or set(payload) not in
                (fields, fields | {"link_action"}, fields | {"roof_action"})
                or type(payload["revision"]) is not int or not isinstance(payload["annotations"], list)
                or len(payload["annotations"]) > 200):
            raise ValueError("Invalid annotation batch")
        dimensions = self.dimensions.get(index)
        if dimensions is None:
            raise ValueError("Load the frame before saving")
        with self.lock, closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            revision, previous = self.frame(connection, index)
            if payload["revision"] != revision:
                raise RevisionConflict("Frame changed in another tab. Reload its saved version.")
            old = {record["id"]: record for record in previous}
            manual = self.local_objects(connection)
            geometry_ids = self.osm.keys() | {obj["id"] for obj in manual if obj["polygons"]}
            sources = {**self.objects, **{obj["id"]: self.reference(obj) for obj in manual}}
            imported = {obj["id"]: visible_earth(obj) for obj in earth_objects(connection)}
            sources.update({identifier: reference(obj) for identifier, obj in imported.items()})
            hidden = recovery.tombstones(connection)
            sources = {identifier: ref for identifier, ref in sources.items() if identifier not in hidden}
            geometry_ids -= hidden
            groups = members(connection)
            action = payload.get("link_action")
            annotations = payload["annotations"]
            link_key = actor = None
            if "link_action" in payload:
                objects = {**self.osm, **{obj["id"]: obj for obj in manual}, **imported}
                objects = {identifier: obj for identifier, obj in objects.items() if identifier not in hidden}
                annotations, link_key, actor = self.explicit_link(
                    connection, annotations, old, action, objects, groups)
            for identifier, inventory_id in groups.items():
                if identifier in sources:
                    sources[identifier]["inventory_id"] = inventory_id
            records = [self.validate(index, dimensions, entry, old, sources, geometry_ids)
                       for entry in annotations]
            if link_key and action["source"]:
                record = next(record for record in records if record["id"] == link_key)
                record = {**record, "gis_reference": {
                    **record["gis_reference"], "inventory_id": groups[action["source"]],
                }}
                records = [record if item["id"] == link_key else item for item in records]
            for identifier in {record["gis_object_id"] for record in records} & self.osm.keys():
                national.register_gis_source(connection, self.osm[identifier], "local_operator",
                                             "Index explicitly selected annotation source")
            if len({record["id"] for record in records}) != len(records):
                raise ValueError("Duplicate annotation ID")
            roof_identity.apply(connection, self.recording_id, self.times[index], old, records,
                                payload.get("roof_action"))
            revision += 1
            current = {record["id"]: record for record in records}
            for key in old.keys() | current.keys():
                before, after = old.get(key, {}), current.get(key, {})
                previous_link, next_link = self.link_state(before, sources), self.link_state(after, sources)
                if previous_link != next_link:
                    details = {"before": previous_link, "after": next_link,
                               "updated_at": datetime.now(timezone.utc).isoformat()}
                    if key == link_key:
                        reason = "Explicit annotation link" if action["source"] else "Explicit annotation unlink"
                        details.update(operator=actor, reason=reason)
                        national.audit(connection, "annotation_link",
                                       f"{self.recording_id}/{self.times[index]}/{key}",
                                       "link" if action["source"] else "unlink", actor, reason, previous_link, next_link)
                    connection.execute("INSERT INTO gis_link_revisions VALUES (?, ?, ?, ?, ?)", (
                        self.recording_id, self.times[index], key, revision, json.dumps(details),
                    ))
            connection.execute("INSERT OR REPLACE INTO frames VALUES (?, ?, ?, ?)", (
                self.recording_id, self.times[index], revision, json.dumps(records, allow_nan=False),
            ))
            roofs = roof_identity.frame_identities(connection, self.recording_id, self.times[index])
        return {"revision": revision, "annotations": records, **({"roof_links": roofs} if roofs else {})}

    def explicit_link(self, db, annotations, old, action, objects, groups):
        if (not isinstance(action, dict) or set(action) !=
                {"annotation", "source", "geometry", "expected_inventory", "create", "operator"}
                or type(action["create"]) is not bool):
            raise ValueError("Invalid link action")
        key, source, geometry = (action[name] for name in ("annotation", "source", "geometry"))
        if (not isinstance(key, str) or key not in old
                or sum(isinstance(row, dict) and row.get("id") == key for row in annotations) != 1):
            raise ValueError("Select a saved annotation first")
        operator = national.text(action["operator"], 120)
        if source is None:
            if action["create"] or geometry is not None or action["expected_inventory"] is not None:
                raise ValueError("Invalid unlink action")
        else:
            if not isinstance(source, str) or source not in objects:
                raise ValueError("Choose a loaded GIS source")
            current = groups.get(source)
            if current != action["expected_inventory"]:
                raise RevisionConflict("Canonical membership changed. Select the GIS source again.")
            if current is None:
                if not action["create"]:
                    raise ValueError("Explicitly choose to create a canonical inventory object")
                obj = objects[source]
                national.register_gis_source(db, obj, operator, "Index source for explicit annotation link")
                kind = obj.get("object_type", "building" if source in self.osm else "other")
                current = national.create_object(db, operator, "Create from selected GIS source", kind)
                national.attach(db, current, source, operator, "Attach explicitly selected GIS source", reference(obj))
                groups[source] = current
            if geometry is not None and (not source.startswith("earth:") or not isinstance(geometry, str)
                    or geometry not in objects or not objects[geometry]["polygons"] or groups.get(geometry) != current):
                raise ValueError("Choose a currently associated OSM or manual geometry")
        changed = []
        for row in annotations:
            if isinstance(row, dict) and row.get("id") == key:
                row = {**row, "gis_object_id": source, "link_status": "confirmed" if source else "unlinked"}
                row.pop("gis_geometry_id", None)
                if geometry is not None:
                    row["gis_geometry_id"] = geometry
            changed.append(row)
        return changed, key, operator

    @staticmethod
    def link_state(record, sources):
        identifier = record.get("gis_object_id")
        return {"status": record.get("link_status", "unlinked"),
                "reference": record.get("gis_reference") or (
                    sources.get(identifier, {"id": identifier}) if identifier else None)}

    def validate(self, index, dimensions, entry, old, sources, geometry_ids):
        fields = {"id", "polygon", "material", "review_status", "gis_object_id", "link_status"}
        if not isinstance(entry, dict) or set(entry) not in (fields, fields | {"gis_geometry_id"}):
            raise ValueError("Invalid annotation fields")
        key = entry["id"]
        if not isinstance(key, str) or not ANNOTATION_ID.fullmatch(key):
            raise ValueError("Invalid annotation ID")
        for field, options in (("material", MATERIALS), ("review_status", REVIEWS), ("link_status", LINKS)):
            if not isinstance(entry[field], str) or entry[field] not in options:
                raise ValueError("Invalid " + field)
        link = entry["link_status"]
        obj = entry["gis_object_id"]
        prior = old.get(key, {})
        geometry_id = entry.get("gis_geometry_id")
        if link == "unlinked":
            if obj is not None:
                raise ValueError("Unlinked annotations cannot select an object")
        elif not isinstance(obj, str) or (
            obj not in sources
            and (obj, link) != (prior.get("gis_object_id"), prior.get("link_status"))
        ):
            raise ValueError("Unknown GIS object")
        same_geometry = (obj, geometry_id) == (prior.get("gis_object_id"), prior.get("gis_geometry_id"))
        if geometry_id is not None:
            if (not isinstance(geometry_id, str) or not isinstance(obj, str) or not obj.startswith("earth:")
                    or link == "unlinked"):
                raise ValueError("Choose an associated OSM or manual geometry for the imported record")
            if not same_geometry:
                inventory_id = sources.get(obj, {}).get("inventory_id")
                if (not inventory_id or geometry_id not in geometry_ids
                        or sources[geometry_id].get("inventory_id") != inventory_id):
                    raise ValueError("Choose an associated OSM or manual geometry for the imported record")
        polygon = entry["polygon"]
        if not isinstance(polygon, list) or not 3 <= len(polygon) <= 500:
            raise ValueError("A polygon requires 3 to 500 vertices")
        for point in polygon:
            if (not isinstance(point, list) or len(point) != 2 or
                    not all(type(value) in (int, float) and 0 <= value <= bound
                            for value, bound in zip(point, dimensions))):
                raise ValueError("Vertices must be inside the original frame")
        if len(set(map(tuple, polygon))) != len(polygon):
            raise ValueError("Vertices must be distinct")
        shape = Polygon(polygon)
        if not shape.is_valid or shape.area < 1:
            raise ValueError("Polygon crosses itself or has insufficient area")
        if prior and same_geometry and all(prior[field] == entry[field] for field in fields):
            return prior
        gis_reference = (prior.get("gis_reference") if prior.get("gis_object_id") == obj else None)
        gis_reference = gis_reference or sources.get(obj, {"id": obj} if obj else None)
        if gis_reference is not None and not same_geometry:
            gis_reference = {key: value for key, value in gis_reference.items() if key != "geometry_reference"}
            if geometry_id:
                gis_reference["inventory_id"] = sources[obj]["inventory_id"]
                gis_reference["geometry_reference"] = sources[geometry_id]
        now = datetime.now(timezone.utc).isoformat()
        return {**entry, "recording_id": self.recording_id, "frame_time_ms": self.times[index],
                "gis_reference": gis_reference,
                "original_resolution": list(dimensions), "roof_id": obj if link == "confirmed" else None,
                "created_at": prior.get("created_at", now), "updated_at": now,
                "edit_origin": "local_operator"}

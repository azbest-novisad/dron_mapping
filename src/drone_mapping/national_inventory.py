"""Private canonical inventory. Entry points are for trusted local Python callers."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import file_digest, sha256
import json
from pathlib import Path
from uuid import UUID, uuid4


IDENTITY = {"unresolved", "identified", "disputed", "duplicate_candidate"}
OBJECT_TYPES = {"building", "auxiliary", "garage", "canopy", "other"}
SOURCES = {"osm", "google_earth", "manual", "drone", "field_survey", "citizen_report"}
EVIDENCE = {"drone_video", "drone_annotation", "photograph", "field_observation",
            "official_document", "laboratory_report", "other"}
FINDINGS = {"positive": "laboratory_confirmed", "not_detected": "not_detected_in_sample",
            "inconclusive": "inconclusive"}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def text(value, limit=200):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        raise ValueError("Required text is missing or exceeds the allowed length")
    return value.strip()


def audit(db, entity, identifier, action, actor, reason, before=None, after=None):
    db.execute("""INSERT INTO inventory_audit (entity, entity_id, action, actor, reason, changed_at, before, after)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
               (entity, identifier, action, text(actor), text(reason, 2000), timestamp(), encode(before), encode(after)))


def migrated(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='national_inventory_v1'").fetchone()


def migrate(db):
    if migrated(db):
        return
    for sql in (
        """CREATE TABLE inventory_objects (
            id TEXT PRIMARY KEY, object_type TEXT NOT NULL, created_at TEXT NOT NULL,
            identity_status TEXT NOT NULL, publication_status TEXT NOT NULL, revision INTEGER NOT NULL,
            merged_into TEXT REFERENCES inventory_objects(id))""",
        """CREATE TABLE inventory_audit (
            sequence INTEGER PRIMARY KEY, entity TEXT NOT NULL, entity_id TEXT NOT NULL, action TEXT NOT NULL,
            actor TEXT NOT NULL, reason TEXT NOT NULL, changed_at TEXT NOT NULL, before TEXT, after TEXT)""",
        """CREATE TABLE inventory_source_records (
            id TEXT PRIMARY KEY, source_type TEXT NOT NULL, external_id TEXT, created_at TEXT NOT NULL,
            review_status TEXT NOT NULL)""",
        """CREATE TABLE inventory_source_versions (
            source_id TEXT REFERENCES inventory_source_records(id), revision INTEGER, payload TEXT NOT NULL,
            PRIMARY KEY (source_id, revision))""",
        """CREATE TABLE inventory_duplicates (
            left_id TEXT REFERENCES inventory_source_records(id), right_id TEXT REFERENCES inventory_source_records(id),
            state TEXT NOT NULL, detected_at TEXT NOT NULL, PRIMARY KEY (left_id, right_id))""",
        """CREATE TABLE inventory_merges (
            id TEXT PRIMARY KEY, survivor TEXT REFERENCES inventory_objects(id), absorbed TEXT REFERENCES inventory_objects(id),
            snapshot TEXT NOT NULL, rolled_back INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE inventory_roof_sections (
            id TEXT PRIMARY KEY, inventory_id TEXT REFERENCES inventory_objects(id),
            label TEXT NOT NULL, created_at TEXT NOT NULL)""",
        """CREATE TABLE inventory_evidence (
            id TEXT PRIMARY KEY, inventory_id TEXT REFERENCES inventory_objects(id),
            section_id TEXT REFERENCES inventory_roof_sections(id), kind TEXT NOT NULL)""",
        """CREATE TABLE inventory_evidence_versions (
            evidence_id TEXT REFERENCES inventory_evidence(id), revision INTEGER, payload TEXT NOT NULL,
            review_status TEXT NOT NULL, PRIMARY KEY (evidence_id, revision))""",
        """CREATE TABLE inventory_lab_samples (
            id TEXT PRIMARY KEY, section_id TEXT REFERENCES inventory_roof_sections(id),
            evidence_id TEXT NOT NULL, evidence_revision INTEGER NOT NULL, payload TEXT NOT NULL,
            FOREIGN KEY (evidence_id, evidence_revision) REFERENCES inventory_evidence_versions(evidence_id, revision))""",
        """CREATE TABLE inventory_sample_evidence (
            sample_id TEXT REFERENCES inventory_lab_samples(id), evidence_id TEXT NOT NULL,
            evidence_revision INTEGER NOT NULL, PRIMARY KEY (sample_id, evidence_id, evidence_revision),
            FOREIGN KEY (evidence_id, evidence_revision) REFERENCES inventory_evidence_versions(evidence_id, revision))""",
        """CREATE TABLE inventory_citizen_submissions (
            id TEXT PRIMARY KEY, submitter TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL,
            public_visibility INTEGER NOT NULL DEFAULT 0 CHECK(public_visibility=0),
            fingerprint TEXT NOT NULL, content TEXT NOT NULL, UNIQUE (submitter, fingerprint))""",
        """CREATE TABLE inventory_review_decisions (
            id TEXT PRIMARY KEY, submission_id TEXT REFERENCES inventory_citizen_submissions(id),
            moderator TEXT NOT NULL, decided_at TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL)""",
        """CREATE TABLE inventory_abuse_reports (
            id TEXT PRIMARY KEY, submission_id TEXT REFERENCES inventory_citizen_submissions(id),
            reporter TEXT NOT NULL, reported_at TEXT NOT NULL, reason TEXT NOT NULL)""",
        """CREATE TABLE inventory_public_projection (
            inventory_id TEXT PRIMARY KEY REFERENCES inventory_objects(id), snapshot TEXT NOT NULL,
            approved_at TEXT NOT NULL, moderator TEXT NOT NULL,
            submission_id TEXT REFERENCES inventory_citizen_submissions(id), object_revision INTEGER NOT NULL)""",
        "CREATE INDEX inventory_members_by_object ON inventory_members(inventory_id)",
        "CREATE INDEX inventory_merge_redirect ON inventory_objects(merged_into)",
        "CREATE INDEX inventory_sections_by_object ON inventory_roof_sections(inventory_id)",
        "CREATE INDEX inventory_audit_by_entity ON inventory_audit(entity, entity_id, sequence)",
        "CREATE INDEX inventory_evidence_by_section ON inventory_evidence(section_id)",
        "CREATE INDEX inventory_sample_by_section ON inventory_lab_samples(section_id)",
        "CREATE INDEX inventory_submission_rate ON inventory_citizen_submissions(submitter, created_at)",
    ):
        db.execute(sql)
    existing = list(db.execute("""SELECT m.inventory_id, MIN(a.linked_at) FROM inventory_members m
                                  LEFT JOIN inventory_link_audit a ON m.inventory_id=a.inventory_id
                                  GROUP BY m.inventory_id"""))
    for identifier, created in existing:
        db.execute("INSERT INTO inventory_objects VALUES (?, 'other', ?, 'unresolved', 'draft', 1, NULL)",
                   (identifier, created or timestamp()))
        audit(db, "object", identifier, "migrate", "migration", "Preserve existing canonical identity",
              after=object_row(db, identifier))
    for identifier, payload in db.execute("SELECT object_id, reference FROM inventory_members"):
        data = json.loads(payload)
        register_source(db, identifier, source_type(data, identifier), data.get("feature_id"), data,
                        "migration", "Preserve existing source membership")
    # Earlier annotations and native GIS revisions remain byte-for-byte intact.
    for table, kind in (("gis_object_revisions", "manual"), ("earth_object_revisions", "google_earth")):
        for identifier, revision, payload in db.execute(f"SELECT id, revision, record FROM {table} ORDER BY id, revision"):
            data = json.loads(payload)
            if data.get("revision_kind") == "working_edit":
                continue
            register_source(db, identifier, kind, data.get("source_feature_id"),
                            {"native_id": identifier, "native_revision": revision}, "migration", "Index native revision")
    db.execute("CREATE TABLE national_inventory_v1 (installed_at TEXT NOT NULL)")
    db.execute("INSERT INTO national_inventory_v1 VALUES (?)", (timestamp(),))


def source_type(item, identifier):
    if item.get("source_type") == "google_earth" or identifier.startswith("earth:"):
        return "google_earth"
    return "manual" if identifier.startswith("local:") else "osm"


def register_gis_source(db, item, actor, reason):
    key = item["id"]
    kind = source_type(item, key)
    external = item.get("source_feature_id", item.get("feature_id"))
    payload = item
    if kind != "osm":
        if kind == "google_earth":
            revision = db.execute("""SELECT MAX(revision) FROM earth_object_revisions WHERE id=?
                AND json_extract(record, '$.revision_kind') IS NOT 'working_edit'""", (key,)).fetchone()[0]
        else:
            revision = db.execute("SELECT MAX(revision) FROM gis_object_revisions WHERE id=?", (key,)).fetchone()[0]
        if revision is None:
            raise ValueError("Unknown native GIS source")
        payload = {"native_id": key, "native_revision": revision}
    elif "original_feature" not in payload:
        prior = db.execute("""SELECT payload FROM inventory_source_versions WHERE source_id=?
                              ORDER BY revision DESC LIMIT 1""", (key,)).fetchone()
        if prior:
            previous = json.loads(prior[0])
            if "original_feature" in previous and previous.get("polygons") == payload.get("polygons"):
                payload = {**previous, **payload}
    register_source(db, key, kind, external, payload, actor, reason)


def register_source(db, identifier, kind, external_id, payload, actor, reason):
    if kind not in SOURCES:
        raise ValueError("Unsupported source type")
    encoded = encode(payload)
    row = db.execute("SELECT source_type, external_id, review_status FROM inventory_source_records WHERE id=?",
                     (identifier,)).fetchone()
    external = str(external_id) if external_id is not None else None
    if row and (row[0] != kind or external is not None and row[1] not in (None, external)):
        raise ValueError("Source identity conflicts with an existing record")
    if not row:
        db.execute("INSERT INTO inventory_source_records VALUES (?, ?, ?, ?, 'unreviewed')",
                   (identifier, kind, external, timestamp()))
    elif row[1] is None and external is not None:
        db.execute("UPDATE inventory_source_records SET external_id=? WHERE id=?", (external, identifier))
    latest = db.execute("SELECT revision, payload FROM inventory_source_versions WHERE source_id=? ORDER BY revision DESC LIMIT 1",
                        (identifier,)).fetchone()
    if latest and latest[1] == encoded:
        return
    revision = latest[0] + 1 if latest else 1
    db.execute("INSERT INTO inventory_source_versions VALUES (?, ?, ?)", (identifier, revision, encoded))
    if row and row[2] != "unreviewed":
        db.execute("UPDATE inventory_source_records SET review_status='unreviewed' WHERE id=?", (identifier,))
    audit(db, "source", identifier, "version", actor, reason,
          {"revision": latest[0], "review_status": row[2]} if latest else None,
          {"revision": revision, "review_status": "unreviewed"})
    if actor != "migration":
        touch_member(db, identifier, actor, reason, "source_revision")


def object_row(db, identifier):
    row = db.execute("""SELECT id, object_type, created_at, identity_status, publication_status, revision, merged_into
                        FROM inventory_objects WHERE id=?""", (identifier,)).fetchone()
    if row is None:
        raise ValueError("Unknown inventory object")
    return dict(zip(("id", "object_type", "created_at", "identity_status", "publication_status", "revision", "merged_into"), row))


def create_object(db, actor, reason, kind="other"):
    if kind not in OBJECT_TYPES:
        raise ValueError("Unknown inventory object type")
    identifier = "inventory:" + str(uuid4())
    db.execute("INSERT INTO inventory_objects VALUES (?, ?, ?, 'unresolved', 'draft', 1, NULL)",
               (identifier, kind, timestamp()))
    audit(db, "object", identifier, "create", actor, reason, after=object_row(db, identifier))
    return identifier


def active(db, identifier):
    row = object_row(db, identifier)
    if row["merged_into"] is not None:
        raise ValueError("Select the active inventory identity")
    return row


def root(db, identifier):
    while (destination := object_row(db, identifier)["merged_into"]) is not None:
        identifier = destination
    return identifier


def change_object(db, identifier, actor, reason, action, **changes):
    before = object_row(db, identifier)
    if before["publication_status"] == "approved" and action != "publication":
        changes.setdefault("publication_status", "needs_changes")
    updated = {**before, **changes, "revision": before["revision"] + 1}
    db.execute("""UPDATE inventory_objects SET object_type=:object_type, identity_status=:identity_status,
                  publication_status=:publication_status, revision=:revision, merged_into=:merged_into WHERE id=:id""",
               updated)
    audit(db, "object", identifier, action, actor, reason, before, updated)


def attach(db, identifier, source, actor, reason, reference):
    active(db, identifier)
    if not db.execute("SELECT 1 FROM inventory_source_records WHERE id=?", (source,)).fetchone():
        raise ValueError("Unknown source record")
    current = db.execute("SELECT inventory_id FROM inventory_members WHERE object_id=?", (source,)).fetchone()
    if current == (identifier,):
        return
    if current:
        raise ValueError("Source is already attached; detach explicitly first")
    db.execute("INSERT INTO inventory_members VALUES (?, ?, ?)", (source, identifier, encode(reference)))
    audit(db, "membership", source, "attach", actor, reason, None, identifier)
    change_object(db, identifier, actor, reason, "attach_source")


def touch_member(db, source, actor, reason, action):
    membership = db.execute("SELECT inventory_id FROM inventory_members WHERE object_id=?", (source,)).fetchone()
    if membership:
        change_object(db, membership[0], actor, reason, action)


def queue_candidate(db, left, right, actor, reason):
    if left == right:
        return
    left, right = sorted((left, right))
    groups = [row[0] for row in db.execute("SELECT inventory_id FROM inventory_members WHERE object_id IN (?, ?)",
                                          (left, right))]
    if len(groups) == 2 and groups[0] == groups[1]:
        return
    if db.execute("INSERT OR IGNORE INTO inventory_duplicates VALUES (?, ?, 'pending', ?)",
                  (left, right, timestamp())).rowcount:
        audit(db, "duplicate", left, "queue", actor, reason, after={"other": right, "status": "pending"})


class Inventory:
    """The caller is trusted and supplies the offline moderator allow-list."""

    def __init__(self, storage, *, moderators=()):
        self.storage = storage
        self.moderators = frozenset(moderators)

    @contextmanager
    def edit(self):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def moderator(self, actor):
        actor = text(actor)
        if actor not in self.moderators:
            raise ValueError("A trusted local moderator is required")
        return actor

    def create(self, kind, actor, reason):
        with self.edit() as db:
            return create_object(db, actor, reason, kind)

    def get(self, identifier):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN")
            return {**object_row(db, identifier), "active_id": root(db, identifier)}

    def identify(self, identifier, status, actor, reason):
        if status not in IDENTITY:
            raise ValueError("Unknown identity status")
        with self.edit() as db:
            active(db, identifier)
            change_object(db, identifier, actor, reason, "identity", identity_status=status)

    def revise_object_type(self, identifier, kind, actor, reason):
        if kind not in OBJECT_TYPES:
            raise ValueError("Unknown inventory object type")
        with self.edit() as db:
            active(db, identifier)
            change_object(db, identifier, actor, reason, "object_type", object_type=kind)

    def source(self, kind, external_id, payload, actor, reason, *, identifier=None):
        identifier = identifier or "source:" + str(uuid4())
        with self.edit() as db:
            register_source(db, identifier, kind, external_id, payload, actor, reason)
        return identifier

    def source_records(self, identifier):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN")
            object_row(db, identifier)
            return [dict(zip(("id", "source_type", "external_id", "review_status"), row)) for row in db.execute("""
                SELECT s.id, s.source_type, s.external_id, s.review_status FROM inventory_members m
                JOIN inventory_source_records s ON s.id=m.object_id WHERE m.inventory_id=? ORDER BY s.id
            """, (root(db, identifier),))]

    def source_versions(self, identifier):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN")
            row = db.execute("SELECT source_type FROM inventory_source_records WHERE id=?", (identifier,)).fetchone()
            if not row:
                raise ValueError("Unknown source")
            native_table = {"manual": "gis_object_revisions", "google_earth": "earth_object_revisions"}.get(row[0])
            versions = []
            for revision, payload in db.execute(
                "SELECT revision, payload FROM inventory_source_versions WHERE source_id=? ORDER BY revision", (identifier,)
            ):
                data = json.loads(payload)
                if native_table and "native_revision" in data:
                    native = db.execute(f"SELECT record FROM {native_table} WHERE id=? AND revision=?",
                                        (identifier, data["native_revision"])).fetchone()
                    if native:
                        data = json.loads(native[0])
                versions.append({"revision": revision, "data": data})
            return versions

    def attach_drone_annotation(self, identifier, recording_id, time_ms, annotation_id, actor, reason):
        with self.edit() as db:
            row = db.execute("SELECT revision, records FROM frames WHERE recording_id=? AND time_ms=?",
                             (recording_id, time_ms)).fetchone()
            frame = json.loads(row[1]) if row else []
            annotation = next((item for item in frame if item.get("id") == annotation_id), None)
            if annotation is None:
                raise ValueError("Unknown saved drone annotation")
            original = [recording_id, time_ms, annotation_id]
            source = "drone:" + sha256(encode(original).encode()).hexdigest()
            register_source(db, source, "drone", annotation_id,
                            {"recording_id": recording_id, "time_ms": time_ms, "frame_revision": row[0],
                             "annotation": annotation}, actor, reason)
            attach(db, identifier, source, actor, reason, {"id": source})
            return source

    def review_source(self, identifier, status, actor, reason):
        self.moderator(actor)
        if status not in {"accepted", "rejected", "needs_changes"}:
            raise ValueError("Invalid source review")
        with self.edit() as db:
            row = db.execute("SELECT review_status FROM inventory_source_records WHERE id=?", (identifier,)).fetchone()
            if not row:
                raise ValueError("Unknown source")
            db.execute("UPDATE inventory_source_records SET review_status=? WHERE id=?", (status, identifier))
            audit(db, "source", identifier, "review", actor, reason, row[0], status)
            touch_member(db, identifier, actor, reason, "source_review")

    def attach(self, identifier, source, actor, reason):
        with self.edit() as db:
            attach(db, identifier, source, actor, reason, {"id": source})

    def detach(self, identifier, source, actor, reason):
        with self.edit() as db:
            active(db, identifier)
            if not db.execute("DELETE FROM inventory_members WHERE object_id=? AND inventory_id=?",
                              (source, identifier)).rowcount:
                raise ValueError("Source is not attached to this object")
            audit(db, "membership", source, "detach", actor, reason, identifier, None)
            change_object(db, identifier, actor, reason, "detach_source")

    def review_queue(self):
        with closing(self.storage.connect()) as db:
            return db.execute("""SELECT d.left_id, d.right_id FROM inventory_duplicates d
                                 LEFT JOIN inventory_members l ON d.left_id=l.object_id
                                 LEFT JOIN inventory_members r ON d.right_id=r.object_id
                                 WHERE d.state='pending' AND
                                 (l.inventory_id IS NULL OR r.inventory_id IS NULL OR l.inventory_id<>r.inventory_id)
                                 ORDER BY d.detected_at, d.left_id, d.right_id""").fetchall()

    def suggest_duplicate(self, left, right, actor, reason):
        with self.edit() as db:
            queue_candidate(db, left, right, actor, reason)

    def decide_duplicate(self, left, right, status, actor, reason):
        self.moderator(actor)
        if status not in {"dismissed", "resolved"}:
            raise ValueError("Invalid duplicate decision")
        left, right = sorted((left, right))
        with self.edit() as db:
            if not db.execute("""UPDATE inventory_duplicates SET state=? WHERE left_id=? AND right_id=?
                                 AND state='pending'""", (status, left, right)).rowcount:
                raise ValueError("No pending duplicate candidate")
            audit(db, "duplicate", left, status, actor, reason, "pending", {"other": right, "status": status})

    def merge(self, survivor, absorbed, actor, reason):
        self.moderator(actor)
        if survivor == absorbed:
            raise ValueError("Select two distinct identities")
        with self.edit() as db:
            active(db, survivor)
            active(db, absorbed)
            sources = [row[0] for row in db.execute("SELECT object_id FROM inventory_members WHERE inventory_id=?",
                                                    (absorbed,))]
            identifier = str(uuid4())
            db.execute("INSERT INTO inventory_merges VALUES (?, ?, ?, ?, 0)",
                       (identifier, survivor, absorbed, encode(sources)))
            db.execute("UPDATE inventory_members SET inventory_id=? WHERE inventory_id=?", (survivor, absorbed))
            change_object(db, absorbed, actor, reason, "merge_absorbed", merged_into=survivor, publication_status="withdrawn")
            change_object(db, survivor, actor, reason, "merge_survivor", publication_status="needs_changes")
            audit(db, "merge", identifier, "merge", actor, reason, absorbed, {"survivor": survivor, "sources": sources})
            return identifier

    def rollback_merge(self, identifier, actor, reason):
        self.moderator(actor)
        with self.edit() as db:
            row = db.execute("SELECT survivor, absorbed, snapshot, rolled_back FROM inventory_merges WHERE id=?",
                             (identifier,)).fetchone()
            if not row or row[3]:
                raise ValueError("No active merge to roll back")
            survivor, absorbed, snapshot, _ = row
            active(db, survivor)
            if object_row(db, absorbed)["merged_into"] != survivor:
                raise ValueError("Merge lineage changed")
            sources = json.loads(snapshot)
            for source in sources:
                if db.execute("SELECT inventory_id FROM inventory_members WHERE object_id=?", (source,)).fetchone() != (survivor,):
                    raise ValueError("Resolve subsequent source transfers before rollback")
            db.executemany("UPDATE inventory_members SET inventory_id=? WHERE object_id=?",
                           [(absorbed, source) for source in sources])
            db.execute("UPDATE inventory_merges SET rolled_back=1 WHERE id=?", (identifier,))
            change_object(db, absorbed, actor, reason, "restore", merged_into=None, publication_status="needs_changes")
            change_object(db, survivor, actor, reason, "rollback_merge", publication_status="needs_changes")
            audit(db, "merge", identifier, "rollback", actor, reason, survivor, absorbed)

    def section(self, identifier, label, actor, reason):
        key = str(uuid4())
        with self.edit() as db:
            active(db, identifier)
            db.execute("INSERT INTO inventory_roof_sections VALUES (?, ?, ?, ?)",
                       (key, identifier, text(label), timestamp()))
            audit(db, "section", key, "create", actor, reason, after=identifier)
            change_object(db, identifier, actor, reason, "add_section")
        return key

    def sections(self, identifier):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN")
            identifier = root(db, identifier)
            return [{"id": key, "label": label, "created_at": created, "original_inventory_id": owner,
                     "material_status": section_material(db, key)}
                    for key, label, created, owner in object_sections(db, identifier)]

    def evidence(self, identifier, kind, origin, author, observed_on, actor, reason, *,
                 section=None, path=None, visual_suspicion=False, evidence_id=None):
        if kind not in EVIDENCE or type(visual_suspicion) is not bool:
            raise ValueError("Invalid evidence")
        if visual_suspicion and (section is None or kind not in {"drone_annotation", "photograph", "field_observation"}):
            raise ValueError("A visual observation must refer to a specific section")
        if path is None and kind in {"drone_video", "photograph", "official_document", "laboratory_report"}:
            raise ValueError("This evidence type requires a private file")
        location, checksum = file_reference(path) if path is not None else (None, None)
        payload = {"origin": text(origin, 2000), "author": text(author), "observed_on": calendar_date(observed_on),
                   "private_path": location, "sha256": checksum, "visual_suspicion": visual_suspicion,
                   "recorded_at": timestamp(), "recorded_by": text(actor)}
        with self.edit() as db:
            active(db, identifier)
            if section is not None and root(db, section_owner(db, section)) != identifier:
                raise ValueError("Section belongs to a different inventory object")
            key = evidence_id or str(uuid4())
            prior = latest_evidence(db, key)
            before_material = evidence_material(db, key, section)
            if evidence_id:
                if not prior or (root(db, prior[1]), prior[2], prior[3]) != (identifier, section, kind):
                    raise ValueError("Evidence identity or scope changed")
            else:
                owner = section_owner(db, section) if section else identifier
                db.execute("INSERT INTO inventory_evidence VALUES (?, ?, ?, ?)", (key, owner, section, kind))
            revision = prior[0] + 1 if prior else 1
            db.execute("INSERT INTO inventory_evidence_versions VALUES (?, ?, ?, 'pending_review')",
                       (key, revision, encode(payload)))
            audit(db, "evidence", key, "version", actor, reason,
                  {"revision": prior[0], "status": prior[5]} if prior else None,
                  {"revision": revision, "status": "pending_review"})
            change_object(db, identifier, actor, reason, "evidence_version")
            audit_material(db, before_material, actor, reason)
            return key, revision

    def review_evidence(self, evidence_id, revision, status, actor, reason):
        actor = self.moderator(actor)
        if status not in {"accepted", "rejected", "needs_changes", "withdrawn"}:
            raise ValueError("Invalid evidence review")
        with self.edit() as db:
            current = latest_evidence(db, evidence_id)
            if not current or current[0] != revision:
                raise ValueError("Evidence revision changed")
            payload = json.loads(current[4])
            if status == "accepted" and payload["private_path"]:
                if file_reference(payload["private_path"])[1] != payload["sha256"]:
                    raise ValueError("Evidence file changed; record a new version")
            before_material = evidence_material(db, evidence_id, current[2])
            db.execute("UPDATE inventory_evidence_versions SET review_status=? WHERE evidence_id=? AND revision=?",
                       (status, evidence_id, revision))
            audit(db, "evidence", evidence_id, "review", actor, reason,
                  {"revision": revision, "status": current[5]}, {"revision": revision, "status": status})
            change_object(db, root(db, current[1]), actor, reason, "evidence_review")
            audit_material(db, before_material, actor, reason)

    def evidence_versions(self, identifier):
        with closing(self.storage.connect()) as db:
            return [{"revision": revision, "review_status": status, **json.loads(payload)}
                    for revision, payload, status in db.execute(
                        "SELECT revision, payload, review_status FROM inventory_evidence_versions "
                        "WHERE evidence_id=? ORDER BY revision", (identifier,)
                    )]

    def lab_sample(self, section, evidence_id, revision, *, sample_id, sampling_location, laboratory,
                   report_id, method, sampled_on, finding, actor, reason):
        actor = self.moderator(actor)
        if finding not in FINDINGS:
            raise ValueError("Invalid laboratory finding")
        data = {"sample_id": text(sample_id), "sampling_location": text(sampling_location, 2000),
                "laboratory": text(laboratory), "report_id": text(report_id), "method": text(method),
                "sampled_on": calendar_date(sampled_on), "finding": finding,
                "verified_by": actor, "verified_at": timestamp()}
        key = str(uuid4())
        with self.edit() as db:
            owner = section_owner(db, section)
            current = latest_evidence(db, evidence_id)
            if (not current or current[0] != revision or current[2] not in (None, section)
                    or current[1] != owner or current[3] != "laboratory_report" or current[5] != "accepted"):
                raise ValueError("A current, accepted laboratory report is required for this section")
            report = json.loads(current[4])
            if file_reference(report["private_path"])[1] != report["sha256"]:
                raise ValueError("Laboratory report file changed")
            earlier = db.execute("""SELECT payload FROM inventory_lab_samples WHERE section_id=?
                                  AND evidence_id=? AND evidence_revision=?""", (section, evidence_id, revision))
            if any(json.loads(row[0])["sample_id"] == data["sample_id"] for row in earlier):
                raise ValueError("This sample already has a finding for this report version")
            before_material = {section: section_material(db, section)}
            db.execute("INSERT INTO inventory_lab_samples VALUES (?, ?, ?, ?, ?)",
                       (key, section, evidence_id, revision, encode(data)))
            audit(db, "sample", key, "verify", actor, reason, after={"evidence_id": evidence_id, "revision": revision})
            change_object(db, root(db, owner), actor, reason, "sample_verified")
            audit_material(db, before_material, actor, reason)
        return key

    def samples(self, section):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN")
            section_owner(db, section)
            return [{"id": key, "evidence_id": evidence, "evidence_revision": revision, **json.loads(payload)}
                    for key, evidence, revision, payload in db.execute(
                        "SELECT id, evidence_id, evidence_revision, payload FROM inventory_lab_samples WHERE section_id=?",
                        (section,)
                    )]

    def attach_sample_evidence(self, sample, evidence_id, revision, actor, reason):
        with self.edit() as db:
            row = db.execute("SELECT section_id FROM inventory_lab_samples WHERE id=?", (sample,)).fetchone()
            evidence = latest_evidence(db, evidence_id)
            if (not row or not evidence or evidence[0] != revision or evidence[2] not in (None, row[0])
                    or evidence[1] != section_owner(db, row[0])):
                raise ValueError("Evidence does not belong to this sample's section or object")
            if db.execute("INSERT OR IGNORE INTO inventory_sample_evidence VALUES (?, ?, ?)",
                          (sample, evidence_id, revision)).rowcount:
                audit(db, "sample", sample, "attach_evidence", actor, reason,
                      after={"evidence_id": evidence_id, "revision": revision})

    def material(self, section):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN")
            section_owner(db, section)
            return section_material(db, section)

    def submit(self, submitter, content):
        submitter = text(submitter)
        if not isinstance(content, dict):
            raise ValueError("Submission must be an object")
        encoded = encode(content)
        if not 2 < len(encoded.encode()) <= 65536:
            raise ValueError("Submission size is outside the allowed range")
        fingerprint = sha256(encoded.encode()).hexdigest()
        identifier = str(uuid4())
        with self.edit() as db:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            if db.execute("SELECT COUNT(*) FROM inventory_citizen_submissions WHERE submitter=? AND created_at>=?",
                          (submitter, cutoff)).fetchone()[0] >= 10:
                raise ValueError("Submission limit reached")
            if db.execute("SELECT 1 FROM inventory_citizen_submissions WHERE submitter=? AND fingerprint=?",
                          (submitter, fingerprint)).fetchone():
                raise ValueError("Duplicate submission")
            db.execute("INSERT INTO inventory_citizen_submissions VALUES (?, ?, ?, 'pending_review', 0, ?, ?)",
                       (identifier, submitter, timestamp(), fingerprint, encoded))
            audit(db, "submission", identifier, "submit", submitter, "Received private submission",
                  after="pending_review")
        return identifier

    def review_submission(self, identifier, decision, actor, reason):
        actor = self.moderator(actor)
        transitions = {"pending_review": {"in_review"}, "in_review": {"approved", "needs_changes", "rejected"},
                       "approved": {"withdrawn"}}
        with self.edit() as db:
            row = db.execute("SELECT submitter, status FROM inventory_citizen_submissions WHERE id=?",
                             (identifier,)).fetchone()
            if not row or actor == row[0]:
                raise ValueError("A moderator independent of the submitter is required")
            if decision not in transitions.get(row[1], ()):
                raise ValueError("Invalid submission transition")
            db.execute("UPDATE inventory_citizen_submissions SET status=? WHERE id=?", (decision, identifier))
            db.execute("INSERT INTO inventory_review_decisions VALUES (?, ?, ?, ?, ?, ?)",
                       (str(uuid4()), identifier, actor, timestamp(), decision, text(reason, 2000)))
            audit(db, "submission", identifier, "moderate", actor, reason, row[1], decision)

    def revise_submission(self, identifier, submitter, content, reason):
        submitter = text(submitter)
        if not isinstance(content, dict):
            raise ValueError("Submission must be an object")
        encoded = encode(content)
        if not 2 < len(encoded.encode()) <= 65536:
            raise ValueError("Submission size is outside the allowed range")
        fingerprint = sha256(encoded.encode()).hexdigest()
        with self.edit() as db:
            row = db.execute("SELECT submitter, status, content FROM inventory_citizen_submissions WHERE id=?",
                             (identifier,)).fetchone()
            if not row or row[:2] != (submitter, "needs_changes"):
                raise ValueError("Only the submitter can revise a returned submission")
            if db.execute("SELECT 1 FROM inventory_citizen_submissions WHERE submitter=? AND fingerprint=?",
                          (submitter, fingerprint)).fetchone():
                raise ValueError("Duplicate submission")
            db.execute("""UPDATE inventory_citizen_submissions SET status='pending_review', content=?, fingerprint=?
                          WHERE id=?""", (encoded, fingerprint, identifier))
            audit(db, "submission", identifier, "revise", submitter, reason,
                  {"status": row[1], "content": json.loads(row[2])},
                  {"status": "pending_review", "content": content})

    def abuse_report(self, submission, actor, reason):
        key = str(uuid4())
        with self.edit() as db:
            if not db.execute("SELECT 1 FROM inventory_citizen_submissions WHERE id=?", (submission,)).fetchone():
                raise ValueError("Unknown submission")
            db.execute("INSERT INTO inventory_abuse_reports VALUES (?, ?, ?, ?, ?)",
                       (key, submission, text(actor), timestamp(), text(reason, 2000)))
            audit(db, "submission", submission, "report_abuse", actor, reason, after=key)
        return key

    def publication(self, identifier, status, actor, reason, *, visible=False, submission=None):
        transitions = {"draft": {"pending_review"}, "pending_review": {"approved", "needs_changes", "rejected"},
                       "approved": {"withdrawn", "needs_changes"}, "withdrawn": {"pending_review"},
                       "needs_changes": {"pending_review"}, "rejected": {"pending_review"}}
        if status != "pending_review":
            actor = self.moderator(actor)
        with self.edit() as db:
            current = active(db, identifier)
            if status not in transitions.get(current["publication_status"], ()):
                raise ValueError("Invalid publication transition")
            if status == "approved":
                if visible is not True or current["identity_status"] != "identified":
                    raise ValueError("Approval requires an identified object and an explicit visibility decision")
                if submission is not None and not approved_submission(db, submission):
                    raise ValueError("The referenced submission must have independent approval")
                if submission is not None and db.execute(
                    "SELECT submitter FROM inventory_citizen_submissions WHERE id=?", (submission,)
                ).fetchone() == (actor,):
                    raise ValueError("The publication moderator must be independent of the submitter")
                snapshot = public_row(db, current)
                db.execute("INSERT OR REPLACE INTO inventory_public_projection VALUES (?, ?, ?, ?, ?, ?)",
                           (identifier, encode(snapshot), timestamp(), actor, submission, current["revision"] + 1))
                audit(db, "publication", identifier, "approve_projection", actor, reason,
                      after={"submission_id": submission, "projection": snapshot})
            elif visible or submission:
                raise ValueError("Visibility applies only to a publication approval")
            change_object(db, identifier, actor, reason, "publication", publication_status=status)

    def public_projection(self):
        with closing(self.storage.connect()) as db, db:
            db.execute("BEGIN")
            result = []
            for identifier, snapshot, submission in db.execute("""
                SELECT p.inventory_id, p.snapshot, p.submission_id FROM inventory_public_projection p
                JOIN inventory_objects o ON p.inventory_id=o.id
                WHERE o.publication_status='approved' AND o.identity_status='identified' AND o.merged_into IS NULL
                      AND p.object_revision=o.revision
                ORDER BY p.inventory_id
            """):
                if submission is not None and not approved_submission(db, submission):
                    continue
                safe = public_row(db, object_row(db, identifier))
                if encode(safe) == snapshot:
                    result.append(safe)
            return {"objects": result}


def calendar_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        raise ValueError("Use an ISO calendar date") from None


def file_reference(path):
    try:
        location = Path(path).resolve(strict=True)
        if not location.is_file():
            raise ValueError("Evidence must reference a private local file")
        with location.open("rb") as source:
            checksum = file_digest(source, "sha256").hexdigest()
    except (OSError, TypeError):
        raise ValueError("Private evidence file is unavailable") from None
    return str(location), checksum


def section_owner(db, identifier):
    row = db.execute("SELECT inventory_id FROM inventory_roof_sections WHERE id=?", (identifier,)).fetchone()
    if not row:
        raise ValueError("Unknown roof section")
    return row[0]


def latest_evidence(db, identifier):
    return db.execute("""SELECT v.revision, e.inventory_id, e.section_id, e.kind, v.payload, v.review_status
                          FROM inventory_evidence e JOIN inventory_evidence_versions v ON e.id=v.evidence_id
                          WHERE e.id=? ORDER BY v.revision DESC LIMIT 1""", (identifier,)).fetchone()


def section_material(db, section):
    findings = set()
    for evidence, revision, payload in db.execute(
        "SELECT evidence_id, evidence_revision, payload FROM inventory_lab_samples WHERE section_id=?", (section,)
    ):
        current = latest_evidence(db, evidence)
        if current[:1] == (revision,) and current[5] == "accepted":
            findings.add(json.loads(payload)["finding"])
    for kind in ("positive", "inconclusive", "not_detected"):
        if kind in findings:
            return FINDINGS[kind]
    for (identifier,) in db.execute("SELECT id FROM inventory_evidence WHERE section_id=?", (section,)):
        current = latest_evidence(db, identifier)
        if current[5] == "accepted" and json.loads(current[4])["visual_suspicion"]:
            return "visually_suspected"
    return "unassessed"


def evidence_material(db, evidence, section):
    sections = {row[0] for row in db.execute("SELECT section_id FROM inventory_lab_samples WHERE evidence_id=?",
                                            (evidence,))}
    if section is not None:
        sections.add(section)
    return {key: section_material(db, key) for key in sections}


def audit_material(db, previous, actor, reason):
    for key, before in previous.items():
        after = section_material(db, key)
        if before != after:
            audit(db, "section", key, "material_status", actor, reason, before, after)


def approved_submission(db, submission):
    return db.execute("SELECT status FROM inventory_citizen_submissions WHERE id=?", (submission,)).fetchone() == ("approved",)


def object_sections(db, identifier):
    return db.execute("""
        WITH RECURSIVE lineage(id) AS (
            SELECT ? UNION ALL SELECT o.id FROM inventory_objects o JOIN lineage x ON o.merged_into=x.id
        ) SELECT s.id, s.label, s.created_at, s.inventory_id FROM inventory_roof_sections s
          JOIN lineage x ON s.inventory_id=x.id ORDER BY s.id
    """, (identifier,))


def public_row(db, obj):
    # Produce a structured allow-list. Private labels are arbitrary text.
    identifier = obj["id"]
    if not identifier.startswith("inventory:") or "inventory:" + str(UUID(identifier[10:])) != identifier:
        raise ValueError("Invalid public inventory identity")
    sections = [{"id": str(UUID(key)), "material_status": section_material(db, key)}
                for key, _, _, _ in object_sections(db, identifier)]
    return {"id": identifier, "object_type": obj["object_type"], "sections": sections}

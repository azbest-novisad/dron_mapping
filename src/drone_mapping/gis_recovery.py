"""Private recoverable GIS visibility and Google Earth batch history."""
from hashlib import sha256
import json
from uuid import uuid4

from . import national_inventory as national


def migrated(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='gis_recovery_v1'").fetchone()


def migrate(db):
    if migrated(db):
        return
    db.execute("""CREATE TABLE gis_import_batches (
        id TEXT PRIMARY KEY, source_key TEXT NOT NULL, sha256 TEXT NOT NULL, source_file TEXT NOT NULL,
        imported_at TEXT NOT NULL, operator TEXT NOT NULL, status TEXT NOT NULL, UNIQUE(source_key, sha256))""")
    db.execute("""CREATE TABLE gis_import_batch_items (
        batch_id TEXT REFERENCES gis_import_batches(id), source_id TEXT, revision INTEGER NOT NULL,
        introduced INTEGER NOT NULL, PRIMARY KEY(batch_id, source_id))""")
    db.execute("""CREATE TABLE gis_tombstones (
        source_id TEXT PRIMARY KEY, batch_id TEXT REFERENCES gis_import_batches(id),
        removed_at TEXT NOT NULL, operator TEXT NOT NULL)""")
    for key, checksum, filename, actor, when in db.execute(
        "SELECT source_key, sha256, source_file, operator, imported_at FROM earth_sources"
    ):
        identifier = str(uuid4())
        db.execute("INSERT INTO gis_import_batches VALUES (?, ?, ?, ?, ?, ?, 'active')",
                   (identifier, key, checksum, filename, when, actor))
        rows = db.execute("""SELECT id, revision FROM earth_object_revisions WHERE source_key=?
                             AND json_extract(record, '$.source_sha256')=?""", (key, checksum))
        db.executemany("INSERT INTO gis_import_batch_items VALUES (?, ?, ?, ?)",
                       [(identifier, source, revision, int(revision == 1)) for source, revision in rows])
    db.execute("CREATE TABLE gis_recovery_v1 (installed_at TEXT NOT NULL)")
    db.execute("INSERT INTO gis_recovery_v1 VALUES (?)", (national.timestamp(),))


def tombstones(db):
    return {row[0] for row in db.execute("SELECT source_id FROM gis_tombstones")}


def batch(db, key, checksum, filename, actor, when):
    identifier = str(uuid4())
    db.execute("INSERT INTO gis_import_batches VALUES (?, ?, ?, ?, ?, ?, 'active')",
               (identifier, key, checksum, filename, when, actor))
    return identifier


def history(db):
    return [dict(zip(("id", "source", "imported_at", "operator", "status", "count"), row)) for row in db.execute("""
        SELECT b.id, b.source_file, b.imported_at, b.operator, b.status, COUNT(i.source_id)
        FROM gis_import_batches b LEFT JOIN gis_import_batch_items i ON i.batch_id=b.id
        GROUP BY b.id ORDER BY b.imported_at DESC, b.id
    """)]


def video_links(db, *, confirmed_only=False):
    result = {}
    for recording, time, raw in db.execute("""
        SELECT f.recording_id, f.time_ms, a.value FROM frames f
        JOIN json_each(CASE WHEN json_valid(f.records) THEN f.records ELSE '[]' END) a
        WHERE a.type='object'
    """):
        row = json.loads(raw)
        if confirmed_only and row.get("link_status") != "confirmed":
            continue
        for key in {"gis_object_id", "gis_geometry_id"}:
            if isinstance(row.get(key), str):
                result.setdefault(row[key], []).append({
                    "recording": recording, "time_ms": time, "annotation": row.get("id"),
                })
    return result


def map_flags(db):
    links = video_links(db, confirmed_only=True)
    groups = {source: national.root(db, owner) for source, owner in db.execute(
        "SELECT object_id, inventory_id FROM inventory_members")}
    frames = {}
    for source, rows in links.items():
        frames.setdefault(groups.get(source, source), set()).update(
            (row["recording"], row["time_ms"]) for row in rows)
    for owner, recording, time in db.execute("""SELECT s.inventory_id, l.recording_id, l.time_ms
        FROM roof_frame_links_v1 l JOIN inventory_roof_sections s ON s.id=l.section_id"""):
        frames.setdefault(national.root(db, owner), set()).add((recording, time))
    verified = {national.root(db, row[0]) for row in db.execute("""
        SELECT DISTINCT e.inventory_id FROM inventory_evidence e JOIN inventory_evidence_versions v ON v.evidence_id=e.id
        WHERE v.review_status='accepted' AND v.revision=(
            SELECT MAX(revision) FROM inventory_evidence_versions WHERE evidence_id=e.id)
    """)}
    return {key: {"inventory_id": groups.get(key), "video_linked": bool(frames.get(groups.get(key, key))),
                  "frame_count": len(frames.get(groups.get(key, key), ())),
                  "verified": groups.get(key) in verified} for key in links.keys() | groups.keys()}


def source_info(db, identifier):
    if identifier.startswith("local:"):
        table = "gis_object_revisions"
    elif identifier.startswith("earth:"):
        table = "earth_object_revisions"
    else:
        raise ValueError("Choose a manual or imported GIS record")
    row = db.execute(f"SELECT revision, record FROM {table} WHERE id=? ORDER BY revision DESC LIMIT 1",
                     (identifier,)).fetchone()
    if not row:
        raise ValueError("Unknown GIS record")
    data = json.loads(row[1])
    return {"id": identifier, "revision": row[0],
            "label": data.get("working_edits", {}).get("label") or data.get("label") or data.get("source_name") or identifier,
            "source": data.get("source_file") or data.get("source", "Manual GIS")}


def impact(db, identifier, links, *, revision=None, introduced=True, own_batch=None):
    data = source_info(db, identifier)
    deleted = db.execute("SELECT batch_id FROM gis_tombstones WHERE source_id=?", (identifier,)).fetchone()
    membership = db.execute("SELECT inventory_id FROM inventory_members WHERE object_id=?", (identifier,)).fetchone()
    inventory = membership[0] if membership else None
    blockers = []
    if links.get(identifier):
        blockers.append("Video annotations reference this source. Unlink or change them first.")
    related = []
    evidence = []
    if inventory:
        related = [row[0] for row in db.execute("""
            SELECT m.object_id FROM inventory_members m LEFT JOIN gis_tombstones t ON t.source_id=m.object_id
            WHERE m.inventory_id=? AND m.object_id<>? AND t.source_id IS NULL
        """, (inventory, identifier))]
        evidence = [row[0] for row in db.execute("SELECT id, inventory_id FROM inventory_evidence")
                    if national.root(db, row[1]) == inventory]
        if related:
            blockers.append("Other active sources share this inventory object. Resolve the association in inventory first.")
        if evidence:
            blockers.append("The inventory object has evidence. Use a separate reviewed source revision.")
        if any(national.root(db, owner) == inventory for (owner,) in db.execute("""
            SELECT DISTINCT s.inventory_id FROM roof_frame_links_v1 f
            JOIN inventory_roof_sections s ON s.id=f.section_id
        """)):
            blockers.append("The inventory object has linked roof-section frames.")
    if revision is not None and (not introduced or data["revision"] != revision):
        blockers.append("This batch updated a source or a newer revision exists. Review a separate correction.")
    if deleted and (own_batch is None or deleted[0] != own_batch):
        blockers.append("This record is already archived separately.")
    return {**data, "inventory_id": inventory, "video_links": links.get(identifier, []), "other_sources": related,
            "evidence": evidence, "deleted": deleted is not None, "blockers": blockers}


def preview(db, kind, identifier, restore=False):
    links = video_links(db)
    if kind == "batch":
        row = db.execute("SELECT status FROM gis_import_batches WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise ValueError("Unknown import batch")
        if row[0] != ("undone" if restore else "active"):
            raise ValueError("The batch has already changed")
        rows = list(db.execute("""SELECT source_id, revision, introduced FROM gis_import_batch_items
                                 WHERE batch_id=? ORDER BY source_id""", (identifier,)))
        if restore:
            rows = [item for item in rows if db.execute(
                "SELECT 1 FROM gis_tombstones WHERE source_id=? AND batch_id=?", (item[0], identifier)).fetchone()]
        items = [impact(db, key, links, revision=revision, introduced=introduced,
                        own_batch=identifier) for key, revision, introduced in rows]
    elif kind == "source":
        items = [impact(db, identifier, links)]
        if items[0]["deleted"] != restore:
            raise ValueError("The record has already changed")
        if restore and db.execute("SELECT batch_id FROM gis_tombstones WHERE source_id=?", (identifier,)).fetchone()[0]:
            raise ValueError("Restore this record using its import batch")
    else:
        raise ValueError("Unknown recovery target")
    allowed = bool(items) and (restore or all(not item["blockers"] for item in items))
    token = sha256(national.encode([kind, identifier, restore, items]).encode()).hexdigest()
    return {"items": items, "allowed": allowed, "token": token}


def apply(db, kind, identifier, restore, token, operator):
    operator = national.text(operator, 120)
    reviewed = preview(db, kind, identifier, restore)
    if token != reviewed["token"] or not reviewed["allowed"]:
        raise ValueError("Recovery is blocked or the preview changed. Review the current dependencies.")
    action = "restore" if restore else "soft_delete"
    for item in reviewed["items"]:
        key = item["id"]
        if restore:
            db.execute("DELETE FROM gis_tombstones WHERE source_id=?", (key,))
        else:
            db.execute("INSERT INTO gis_tombstones VALUES (?, ?, ?, ?)",
                       (key, identifier if kind == "batch" else None, national.timestamp(), operator))
        national.audit(db, "gis_recovery", key, action, operator, "Confirmed local recovery preview",
                       {"deleted": restore}, {"deleted": not restore,
                                                  "batch": identifier if kind == "batch" else None})
    if kind == "batch":
        db.execute("UPDATE gis_import_batches SET status=? WHERE id=?", ("active" if restore else "undone", identifier))

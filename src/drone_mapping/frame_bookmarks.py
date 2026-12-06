"""Private playback bookmarks kept independently of annotations and inventory."""
from uuid import UUID

from .national_inventory import text, timestamp


def migrated(db):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE name='frame_bookmarks'").fetchone()


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS frame_bookmarks (
        recording_id TEXT NOT NULL, id TEXT NOT NULL, flight_id TEXT, time_ms INTEGER NOT NULL,
        creator TEXT NOT NULL, reason TEXT NOT NULL, note TEXT NOT NULL,
        created_at TEXT NOT NULL, deleted_at TEXT, PRIMARY KEY (recording_id, id)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS frame_bookmarks_time
                  ON frame_bookmarks(recording_id, time_ms)""")


def apply(db, recording, payload, duration_ms):
    fields = {"id", "action"}
    if not isinstance(payload, dict) or set(payload) not in (fields, fields | {"time_ms", "creator", "reason", "note"}):
        raise ValueError("Invalid frame bookmark")
    key = text(payload["id"], 36)
    if str(UUID(key)) != key:
        raise ValueError("Invalid bookmark ID")
    action = payload["action"]
    if action == "mark" and set(payload) != fields:
        time = payload["time_ms"]
        if type(time) is not int or not 0 <= time <= (duration_ms if duration_ms is not None else 2**53 - 1):
            raise ValueError("Bookmark time is outside the recording")
        creator = text(payload["creator"], 120)
        reason = text(payload["reason"], 200)
        note = payload["note"]
        if not isinstance(note, str) or len(note) > 1000:
            raise ValueError("Bookmark note is limited to 1000 characters")
        db.execute("""INSERT INTO frame_bookmarks
            SELECT ?, ?, (SELECT flight_id FROM roof_recording_flights WHERE recording_id=?),
                   ?, ?, ?, ?, ?, NULL ON CONFLICT(recording_id,id) DO NOTHING""",
                   (recording, key, recording, time, creator, reason, note.strip(), timestamp()))
    elif action in ("delete", "undo") and set(payload) == fields:
        result = db.execute("""UPDATE frame_bookmarks SET deleted_at=?
                               WHERE recording_id=? AND id=?""",
                            (timestamp() if action == "delete" else None, recording, key))
        if result.rowcount != 1:
            raise ValueError("Unknown bookmark")
    else:
        raise ValueError("Invalid bookmark action")


def list_for_recording(db, recording):
    fields = ("id", "recording_id", "flight_id", "time_ms", "creator", "reason", "note", "created_at")
    rows = db.execute("""SELECT id, recording_id, flight_id, time_ms, creator, reason, note, created_at
        FROM frame_bookmarks WHERE recording_id=? AND deleted_at IS NULL ORDER BY time_ms, id""", (recording,))
    deleted = db.execute("""SELECT id FROM frame_bookmarks WHERE recording_id=? AND deleted_at IS NOT NULL
                            ORDER BY deleted_at DESC, rowid DESC LIMIT 1""", (recording,)).fetchone()
    return {"bookmarks": [dict(zip(fields, row)) for row in rows], "undo": deleted[0] if deleted else None}

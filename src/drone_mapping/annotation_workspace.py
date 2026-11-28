"""Local annotation storage and validation for the camera GIS workspace."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import file_digest
import json
from pathlib import Path
import re
import sqlite3
from stat import FILE_ATTRIBUTE_REPARSE_POINT
from threading import Lock

from shapely.geometry import Polygon


MATERIALS = {"unknown", "visually_suspected_fibre_cement", "other"}
REVIEWS = {"draft", "submitted", "approved", "needs_changes"}
LINKS = {"unlinked", "proposed", "confirmed"}
ANNOTATION_ID = re.compile(r"[0-9a-f]{32}")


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


class AnnotationWorkspace:
    def __init__(self, directory: Path, video: Path, preview: dict):
        self.directory = directory.absolute()
        self.database = self.directory / "annotations.sqlite3"
        self.check_paths()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.objects = {obj["id"] for obj in preview["objects"]}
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
        self.lock = Lock()
        with closing(self.connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS frames (
                    recording_id TEXT, time_ms INTEGER, revision INTEGER, records TEXT,
                    PRIMARY KEY (recording_id, time_ms)
                )
            """)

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
        return sqlite3.connect(self.database, timeout=5)

    def frame(self, connection, index):
        row = connection.execute(
            "SELECT revision, records FROM frames WHERE recording_id=? AND time_ms=?",
            (self.recording_id, self.times[index]),
        ).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, [])

    def load(self, index):
        with closing(self.connect()) as connection:
            revision, annotations = self.frame(connection, index)
        return {"revision": revision, "annotations": annotations}

    def save(self, index, payload):
        if (not isinstance(payload, dict) or set(payload) != {"revision", "annotations"}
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
            records = [self.validate(index, dimensions, entry, old) for entry in payload["annotations"]]
            if len({record["id"] for record in records}) != len(records):
                raise ValueError("Duplicate annotation ID")
            revision += 1
            connection.execute("INSERT OR REPLACE INTO frames VALUES (?, ?, ?, ?)", (
                self.recording_id, self.times[index], revision, json.dumps(records, allow_nan=False),
            ))
        return {"revision": revision, "annotations": records}

    def validate(self, index, dimensions, entry, old):
        fields = {"id", "polygon", "material", "review_status", "gis_object_id", "link_status"}
        if not isinstance(entry, dict) or set(entry) != fields:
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
        if link == "unlinked":
            if obj is not None:
                raise ValueError("Unlinked annotations cannot select an object")
        elif not isinstance(obj, str) or (
            obj not in self.objects
            and (obj, link) != (prior.get("gis_object_id"), prior.get("link_status"))
        ):
            raise ValueError("Unknown GIS object")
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
        if prior and all(prior[field] == entry[field] for field in fields):
            return prior
        now = datetime.now(timezone.utc).isoformat()
        return {**entry, "recording_id": self.recording_id, "frame_time_ms": self.times[index],
                "original_resolution": list(dimensions), "roof_id": obj if link == "confirmed" else None,
                "created_at": prior.get("created_at", now), "updated_at": now,
                "edit_origin": "local_operator"}

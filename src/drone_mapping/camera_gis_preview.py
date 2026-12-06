"""Read-only, loopback GIS preview of a DJI telemetry manifest."""
from __future__ import annotations

import argparse
from functools import partial
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from urllib.parse import unquote

from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
from .annotation_workspace import AnnotationWorkspace, RevisionConflict, jpeg_size
from .orthophoto import Orthophoto
from .google_earth import MAX_SOURCE
from .inventory_sources import import_uploaded_source


FIELDS = ("latitude", "longitude", "relative_height", "aircraft_yaw",
          "gimbal_yaw", "gimbal_pitch", "gimbal_roll")
ASSETS = Path(__file__).with_name("gis_preview")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self'; connect-src 'self'; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


def read_v1(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError("Could not read valid UTF-8 JSON from the input file") from None
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise ValueError("Expected a schema_version 1 JSON object")
    return payload


def numeric(value: object) -> bool:
    return type(value) in (int, float) and -1e308 <= value <= 1e308


def load_objects(path: Path, source_crs: str | None = None, *, include_original=False) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
            raise ValueError("Expected a GeoJSON FeatureCollection")
        if source_crs is None and payload.get("crs") is not None:
            legacy = payload["crs"]
            if legacy["type"] != "name":
                raise ValueError("Expected a named CRS or an explicit --objects-crs")
            source_crs = legacy["properties"]["name"]
            if not isinstance(source_crs, str) or not source_crs:
                raise ValueError("Invalid named CRS")
        transform = Transformer.from_crs(
            CRS.from_user_input(source_crs or "OGC:CRS84"), "OGC:CRS84", always_xy=True,
        )
        features = payload["features"]
        if not isinstance(features, list):
            raise ValueError("Expected a features array")
        objects = []
        for index, feature in enumerate(features, 1):
            if feature["type"] != "Feature":
                raise ValueError("Expected a GeoJSON Feature")
            geometry = feature["geometry"]
            if geometry is None or geometry["type"] not in ("Polygon", "MultiPolygon"):
                continue
            polygons = geometry["coordinates"]
            if geometry["type"] == "Polygon":
                polygons = [polygons]
            if not isinstance(polygons, list) or not polygons:
                raise ValueError("Expected a nonempty polygon array")
            projected = []
            for polygon in polygons:
                if not isinstance(polygon, list) or not polygon:
                    raise ValueError("Expected a polygon exterior ring")
                rings = []
                for ring in polygon:
                    if not isinstance(ring, list) or len(ring) < 4 or ring[0] != ring[-1]:
                        raise ValueError("Expected a closed polygon ring")
                    locations = []
                    for position in ring:
                        if (not isinstance(position, list) or len(position) < 2
                                or not all(numeric(value) for value in position[:2])):
                            raise ValueError("Invalid polygon position")
                        lon, lat = transform.transform(*position[:2], errcheck=True)
                        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                            raise ValueError("Polygon position is outside geographic bounds")
                        locations.append([lon, lat])
                    rings.append(locations)
                projected.append(rings)
            properties = feature.get("properties")
            name = properties.get("name") if isinstance(properties, dict) else None
            feature_id = feature.get("id")
            label = name if isinstance(name, str) and name.strip() else None
            if label is None:
                label = str(feature_id) if isinstance(feature_id, str) or numeric(feature_id) else f"Object {index}"
            identity = feature_id if isinstance(feature_id, str) or numeric(feature_id) else geometry
            key = json.dumps([path.name, identity], sort_keys=True)
            obj = {"id": sha256(key.encode()).hexdigest(), "label": label,
                            "source": path.name,
                            "feature_id": feature_id if isinstance(feature_id, str) or numeric(feature_id) else None,
                            "polygons": projected}
            if include_original:
                obj.update(original_feature=json.dumps(feature, ensure_ascii=False), original_crs=source_crs or "OGC:CRS84")
            objects.append(obj)
        return objects
    except (OSError, ValueError, KeyError, TypeError, ProjError) as exc:
        raise ValueError(f"Invalid object layer {path.name}: {exc}") from None


def load_preview(manifest_path: Path, report_path: Path | None = None, *,
                 object_paths: tuple[Path, ...] = (), objects_crs: str | None = None,
                 video_path: Path | None = None, private_sources=False, report_layer_errors=False) -> dict:
    manifest = read_v1(manifest_path)
    if video_path is not None:
        source = manifest.get("source_filename")
        if source is not None and video_path.name != source:
            raise ValueError("MP4 filename does not match source_filename in the telemetry manifest")
    frames = manifest.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError("Telemetry manifest must contain a nonempty frames array")
    points = []
    for index, frame in enumerate(frames, 1):
        seconds = frame.get("requested_seek_seconds") if isinstance(frame, dict) else None
        if not numeric(seconds) or seconds < 0:
            raise ValueError(f"Invalid requested_seek_seconds in frame {index}")
        sample = frame.get("flight_sample")
        values = {} if sample is None else sample.get("values") if isinstance(sample, dict) else None
        if not isinstance(values, dict):
            raise ValueError(f"Invalid flight_sample.values in frame {index}")
        point = {key: values.get(key) if numeric(values.get(key)) else None for key in FIELDS}
        lat, lon = point["latitude"], point["longitude"]
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat, lon) == (0, 0):
            point["latitude"] = point["longitude"] = None
        points.append({"seconds": seconds, **point})
    points.sort(key=lambda point: point["seconds"])

    report = read_v1(report_path) if report_path is not None else None
    warnings = report.get("warnings") if report is not None else []
    if not isinstance(warnings, list) or any(not isinstance(item, str) for item in warnings):
        raise ValueError("Synchronization report must contain an array of warning codes")
    reversal_summary = None
    if "FLIGHT_TIMESTAMP_REVERSALS" in warnings:
        reversal_summary = describe_reversals(report)
    objects, layers = [], []
    for path in object_paths:
        try:
            records = load_objects(path, objects_crs, include_original=private_sources)
        except ValueError:
            if not report_layer_errors:
                raise
            layers.append({"name": path.name, "error": "Invalid or unreadable GeoJSON or CRS", "count": 0})
            continue
        layers.append({"name": path.name, "count": len(records)})
        objects.extend(records)
    return {"points": points, "objects": objects, "warnings": warnings, "report_available": report is not None,
            "reversal_summary": reversal_summary, "object_layers": layers}


def describe_reversals(report: dict) -> str:
    clock = report.get("flight_clock_source")
    summary = "Synchronization used the monotonic OSD.flyTime clock. " if clock == "OSD.flyTime" else ""
    details = report.get("timestamp_reversal_details")
    if not isinstance(details, list) or not details:
        return summary + "This report does not locate the reversals relative to the selected interval."
    relations = {"BEFORE": "before the interval", "AFTER": "after the interval",
                 "AT_START": "at the interval start", "WITHIN": "within the interval",
                 "NO_SELECTED_INTERVAL": "with no selected interval"}
    descriptions = []
    for detail in details:
        lines = detail.get("source_lines") if isinstance(detail, dict) else None
        relation = detail.get("selected_interval_relation") if isinstance(detail, dict) else None
        delta = detail.get("wall_clock_delta_seconds") if isinstance(detail, dict) else None
        if (not isinstance(lines, list) or len(lines) != 2 or not all(type(line) is int for line in lines)
                or not isinstance(relation, str) or relation not in relations or not numeric(delta)):
            raise ValueError("Invalid timestamp reversal detail in synchronization report")
        descriptions.append(f"CSV lines {lines[0]} to {lines[1]} ({delta:+g} s, {relations[relation]}).")
    return summary + " ".join(descriptions)


class PreviewHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, routes, video, media, workspace, orthophoto, **kwargs):
        self.routes = routes
        self.video = video
        self.media = media
        self.workspace = workspace
        self.orthophoto = orthophoto
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:
        if not self.local_request():
            self.send_error(403)
            return
        if self.path in self.media:
            self.send_media()
            return
        if self.path == "/gis-objects" and self.workspace is not None:
            self.gis_request()
            return
        if self.path in ("/gis-state", "/mapped-roofs", "/frame-bookmarks", "/annotation-audit",
                         "/inventory-reconciliation") and self.workspace is not None:
            self.gis_request()
            return
        audit_index = self.annotation_index("annotation-audit")
        if audit_index is not None:
            self.annotation_request(audit_index, audit=True)
            return
        index = self.annotation_index()
        if index is not None:
            self.annotation_request(index)
            return
        entry = self.routes.get(self.path)
        if entry is None and self.orthophoto is not None:
            match = re.fullmatch(r"/basemap/(0|[1-9][0-9]{0,8})/(0|[1-9][0-9]{0,8})/(0|[1-9][0-9]{0,8})\.png", self.path)
            if match:
                try:
                    tile = self.orthophoto.tile(*map(int, match.groups()))
                except (OSError, ValueError, RuntimeError):
                    self.send_error(500, "Local orthophoto tile unavailable")
                    return
                if tile is not None:
                    self.send_content("image/png", tile)
                    return
        if entry is None and self.video is not None:
            match = re.fullmatch(r"/frames/(0|[1-9][0-9]{0,8})\.jpg", self.path)
            if match:
                self.send_frame(int(match[1]))
                return
        if entry is None:
            self.send_error(404)
            return
        try:
            content = entry() if callable(entry) else entry
        except (OSError, sqlite3.Error):
            self.send_error(500, "Local GIS storage is unavailable")
            return
        self.send_content(*content)

    def do_HEAD(self):
        if not self.local_request():
            self.send_error(403)
        elif self.path in self.media:
            self.send_media(head=True)
        else:
            self.send_error(404)

    def send_media(self, head=False):
        try:
            source = self.media[self.path].open("rb")
        except OSError:
            self.send_error(404, "Local video is unavailable")
            return
        with source:
            size = os.fstat(source.fileno()).st_size
            headers = self.headers.get_all("Range") or []
            bounds = parse_range(headers, size)
            if bounds is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                remaining = 0
            else:
                start, end = bounds
                remaining = end - start + 1
                self.send_response(206 if headers else 200)
                self.send_header("Content-Type", "video/mp4")
                if headers:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                source.seek(start)
            self.send_header("Accept-Ranges", "bytes")
            self.content_headers(remaining)
            if not head:
                try:
                    while remaining:
                        chunk = source.read(min(remaining, 256 * 1024))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

    def local_request(self):
        return (self.headers.get_all("Host") == [f"127.0.0.1:{self.server.server_port}"]
                and self.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site"))

    def annotation_index(self, route="annotations"):
        match = re.fullmatch(rf"/{route}/(0|[1-9][0-9]{{0,8}})", self.path)
        if self.workspace is not None and match and int(match[1]) < len(self.workspace.times):
            return int(match[1])
        return None

    def do_POST(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        lengths = self.headers.get_all("Content-Length") or []
        transfer = self.headers.get("Transfer-Encoding")
        upload = self.workspace is not None and self.path in ("/earth-import/preview", "/earth-import/apply")
        limit = MAX_SOURCE if upload else 2_000_000
        bounded = len(lengths) == 1 and re.fullmatch(r"[0-9]{1,8}", lengths[0]) and int(lengths[0]) <= limit
        if not self.local_request() or self.headers.get_all("Origin") != [origin]:
            if not transfer and bounded and int(lengths[0]) <= 2_000_000:
                # Consume the bounded body before closing so Windows clients receive the rejection.
                self.connection.settimeout(0.5)
                try:
                    self.rfile.read(int(lengths[0]))
                except OSError:
                    pass
            self.send_error(403)
            return
        if transfer:
            self.send_error(415)
            return
        if not bounded:
            self.send_error(413)
            return
        self.connection.settimeout(10)
        try:
            body = self.rfile.read(int(lengths[0]))
        except TimeoutError:
            self.send_error(408)
            return
        if len(body) != int(lengths[0]):
            self.send_error(400)
            return
        if upload:
            if self.headers.get_all("Content-Type") != ["application/octet-stream"]:
                self.send_error(415)
            else:
                self.earth_import(body)
            return
        index = self.annotation_index()
        gis = self.workspace is not None and self.path in (
            "/gis-objects", "/inventory-associations", "/gis-recovery", "/frame-bookmarks", "/earth-record",
            "/inventory-reconciliation")
        if index is None and not gis:
            self.send_error(404)
        elif self.headers.get_all("Content-Type") != ["application/json"]:
            self.send_error(415)
        elif gis:
            self.gis_request(body)
        else:
            self.annotation_request(index, body)

    def earth_import(self, body):
        try:
            filename = unquote(self.headers.get("X-Import-Filename", ""), errors="strict")
            update = self.headers.get("X-Import-Update") == "true"
            apply = self.path.endswith("/apply")
            token = self.headers.get("X-Import-Token") if apply else None
            if apply and (not token or not re.fullmatch(r"[0-9a-f]{64}", token)):
                raise ValueError("Review the import preview before confirming")
            operator = unquote(self.headers.get("X-Import-Operator", ""), errors="strict") if apply else None
            data = import_uploaded_source(self.workspace, filename, body, operator=operator, update=update,
                                          expect=token, osm=self.workspace.osm.values())
            if apply:
                data["state"] = self.workspace.gis_state()
            status = 200
        except (ValueError, RecursionError) as exc:
            status, data = 400, {"error": str(exc)}
        except (OSError, sqlite3.Error):
            status, data = 500, {"error": "Private Google Earth storage is unavailable."}
        self.send_content("application/json", json.dumps(data).encode(), status)

    def gis_request(self, body=None):
        try:
            if self.path == "/inventory-associations":
                data = self.workspace.inventory_details(json.loads(body))
            elif self.path == "/gis-recovery":
                data = self.workspace.recovery_request(json.loads(body))
            elif self.path == "/gis-state":
                data = self.workspace.gis_state()
            elif self.path == "/mapped-roofs":
                data = self.workspace.mapped_roofs()
            elif self.path == "/annotation-audit":
                data = self.workspace.annotation_audit()
            elif self.path == "/inventory-reconciliation":
                data = self.workspace.reconcile() if body is None else self.workspace.reconcile(json.loads(body))
            elif self.path == "/frame-bookmarks":
                payload = json.loads(body) if body is not None else None
                if body is not None and not isinstance(payload, dict):
                    raise ValueError("Invalid frame bookmark")
                data = self.workspace.bookmarks(payload)
            elif self.path == "/earth-record":
                data = self.workspace.edit_earth(json.loads(body))
            else:
                data = self.workspace.load_objects() if body is None else self.workspace.save_object(json.loads(body))
            status = 200
        except RevisionConflict as exc:
            status, data = 409, {"error": str(exc)}
        except (ValueError, RecursionError) as exc:
            status, data = 400, {"error": str(exc)}
        except (OSError, sqlite3.Error):
            status, data = 500, {"error": "Local GIS storage is unavailable."}
        self.send_content("application/json", json.dumps(data).encode(), status)

    def annotation_request(self, index, body=None, *, audit=False):
        try:
            if audit:
                data = self.workspace.annotation_audit(index)
            elif body is None:
                data = self.workspace.load(index)
            else:
                frame_key = f"{self.workspace.recording_id}/{self.workspace.times[index]}"
                if self.headers.get_all("X-Workspace-Frame") != [frame_key]:
                    raise RevisionConflict("The active frame changed. Reopen the workspace.")
                data = self.workspace.save(index, json.loads(body))
            status = 200
        except RevisionConflict as exc:
            status, data = 409, {"error": str(exc)}
        except (ValueError, RecursionError) as exc:
            status, data = 400, {"error": str(exc)}
        except (OSError, sqlite3.Error):
            status, data = 500, {"error": "Local annotation storage is unavailable."}
        self.send_content("application/json", json.dumps(data).encode(), status)

    def send_frame(self, index: int) -> None:
        path, ffmpeg, seconds, slots = self.video
        if index >= len(seconds):
            self.send_error(404)
            return
        if not slots.acquire(blocking=False):
            self.send_error(503)
            return
        try:
            filters = [] if self.workspace else ["-vf", "scale='min(1280,iw)':-2"]
            rotation = ["-noautorotate"] if self.workspace else []
            result = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                 "-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0",
                 "-ss", f"{seconds[index]:.6f}", *rotation, "-i", str(path), "-map", "0:v:0",
                 "-frames:v", "1", *filters, "-q:v", "3",
                 "-c:v", "mjpeg", "-threads", "1", "-f", "image2pipe", "pipe:1"],
                capture_output=True, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            self.send_error(500)
            return
        finally:
            slots.release()
        if result.returncode or not result.stdout:
            self.send_error(404)
            return
        if self.workspace:
            try:
                self.workspace.dimensions[index] = jpeg_size(result.stdout)
            except ValueError:
                self.send_error(500)
                return
        self.send_content("image/jpeg", result.stdout)

    def send_content(self, content_type: str, content: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.content_headers(len(content))
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def content_headers(self, length):
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Length", str(length))
        self.end_headers()

    def log_message(self, format, *args) -> None:
        pass


def load_basemap(path: Path, bounds: list[float] | None = None, crs: str | None = None, *,
                 world_file: Path | None = None) -> Orthophoto:
    return Orthophoto(path, bounds=bounds, crs=crs, world_file=world_file)


def parse_range(headers, size):
    if not headers:
        return (0, size - 1)
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", headers[0], re.IGNORECASE)
    if len(headers) != 1 or not match or not size:
        return None
    left, right = match.groups()
    if not left:
        return (max(0, size - int(right)), size - 1) if right and int(right) else None
    start = int(left)
    end = min(size - 1, int(right)) if right else size - 1
    return (start, end) if start <= end else None


def media_metadata(path):
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            result = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
                                     "-enable_drefs", "0", "-select_streams", "v:0",
                                     "-show_entries", "stream=codec_name:stream_side_data=rotation:format=duration",
                                     "-of", "json", str(path)],
                                    capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                metadata = json.loads(result.stdout)
                stream = next(iter(metadata.get("streams", [])), {})
                duration = float(metadata.get("format", {}).get("duration", 0))
                rotation = next((side["rotation"] for side in stream.get("side_data_list", []) if "rotation" in side), None)
                return {"codec": stream.get("codec_name"), "duration": duration if 0 < duration < 2**43 else None,
                        "rotation_clockwise": -rotation % 360 if isinstance(rotation, (int, float)) else None}
        except (ValueError, OSError, subprocess.TimeoutExpired):
            pass
    return {"codec": None, "duration": None, "rotation_clockwise": None}


def create_server(preview: dict, port: int, video_path: Path | None = None, *,
                  workspace_directory: Path | None = None,
                  basemap: Orthophoto | None = None,
                  preview_video: Path | None = None) -> ThreadingHTTPServer:
    video = None
    workspace = None
    media = {}
    playback = None
    frame_rotation = None
    if workspace_directory is not None and video_path is None:
        raise ValueError("--workspace requires --video")
    if video_path is not None:
        path = video_path.resolve(strict=True)
        ffmpeg = shutil.which("ffmpeg")
        if path.suffix.lower() != ".mp4" or not path.is_file():
            raise ValueError("Expected a local MP4 file")
        if ffmpeg is None:
            raise ValueError("FFmpeg is required on PATH to preview MP4 frames")
        if workspace_directory is not None:
            workspace = AnnotationWorkspace(workspace_directory, path, preview, basemap)
        seconds = ([time / 1000 for time in workspace.times] if workspace
                   else [point["seconds"] for point in preview["points"]])
        video = (path, ffmpeg, seconds, BoundedSemaphore(2))
        media["/video.mp4"] = path
        playback = {"source": "/video.mp4", **media_metadata(path), "preview": False}
        frame_rotation = playback["rotation_clockwise"]
        if workspace and playback["duration"] is not None:
            workspace.duration_ms = round(playback["duration"] * 1000)
    if preview_video is not None:
        path = preview_video.resolve(strict=True)
        if video is None or path.suffix.lower() != ".mp4" or not path.is_file():
            raise ValueError("--preview-video requires the original --video and a local preview MP4")
        media["/preview-video.mp4"] = path
        playback = {"source": "/preview-video.mp4", **media_metadata(path), "preview": True}
    if playback:
        playback["bookmarks"] = workspace is not None
    page = (ASSETS / "index.html").read_text(encoding="utf-8")
    page = page.replace("__WORKSPACE_SCRIPT__", (
        '<script defer src="/workspace.js"></script><script defer src="/gis_editor.js"></script>'
         '<script defer src="/inventory.js"></script><script defer src="/mapped_roofs.js"></script>'
         '<script defer src="/reconciliation.js"></script>'
        if workspace else ""
    ) + ('<script defer src="/playback.js"></script>' if playback else ""))
    if workspace:
        page = page.replace("Drone Camera GIS Preview v2", "Drone Annotation Workspace v3.3")
        page = page.replace("<h1>Drone Camera GIS Preview</h1>", "<h1>Drone Annotation Workspace</h1>")

    def render_page():
        state = workspace.gis_state() if workspace else {"manual": [], "imported": [], "flags": {}}
        objects = [
            {**{key: value for key, value in obj.items() if key not in {"original_feature", "original_crs"}},
             "source": obj.get("source") if workspace else "Local GeoJSON"} for obj in preview["objects"]
        ]
        layers = preview.get("object_layers", [])
        if not workspace:
            layers = [{**layer, "name": f"GIS layer {index}"} for index, layer in enumerate(layers, 1)]
        data = json.dumps({**preview, "objects": objects, "object_layers": layers, "video_available": video is not None,
                           "playback": playback,
                           "frame_rotation": frame_rotation,
                           "workspace_enabled": workspace is not None,
                           "local_objects": state["manual"], "earth_objects": state["imported"], "gis_flags": state["flags"],
                           "basemap": basemap.metadata if basemap else None,
                           "recording_id": workspace.recording_id if workspace else None,
                           "frame_times_ms": workspace.times if workspace else None},
                          allow_nan=False).replace("<", r"\u003c")
        return "text/html; charset=utf-8", page.replace("__PREVIEW_DATA__", data).encode()

    routes = {
        "/": render_page if workspace else render_page(),
        "/preview.css": ("text/css; charset=utf-8", (ASSETS / "preview.css").read_bytes()),
        "/preview.js": ("text/javascript; charset=utf-8", (ASSETS / "preview.js").read_bytes()),
    }
    if workspace is not None:
        for script in ("workspace.js", "gis_editor.js", "inventory.js", "mapped_roofs.js", "reconciliation.js"):
            routes["/" + script] = ("text/javascript; charset=utf-8", (ASSETS / script).read_bytes())
    if playback:
        routes["/playback.js"] = ("text/javascript; charset=utf-8", (ASSETS / "playback.js").read_bytes())
    return ThreadingHTTPServer(
        ("127.0.0.1", port), partial(PreviewHandler, routes=routes, video=video, media=media, workspace=workspace,
                                      orthophoto=basemap),
    )


def serve_roof_demo(port: int) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise ValueError("--roof-demo requires FFmpeg")
    with TemporaryDirectory(prefix="guided-roof-demo-") as temporary:
        directory = Path(temporary)
        video = directory / "synthetic.mp4"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=0x53634a:s=640x360:r=2:d=3",
                        "-vf", "drawbox=x=160:y=85:w=240:h=120:color=0xc1aa8a:t=fill,"
                        "drawbox=x=410:y=130:w=95:h=75:color=0xa66e57:t=fill",
                        "-threads", "1", "-c:v", "mpeg4", str(video)], check=True, timeout=15)
        layer = directory / "synthetic-buildings.geojson"
        layer.write_text(json.dumps({"type": "FeatureCollection", "features": [{
            "type": "Feature", "id": "demo-building", "geometry": {
                "type": "Polygon", "coordinates": [[[1, 1], [1.001, 1], [1.001, 1.001], [1, 1.001], [1, 1]]],
            },
        }]}), encoding="utf-8")
        preview = {
            "points": [{**dict.fromkeys(FIELDS), "seconds": time, "latitude": 1.0005, "longitude": longitude}
                       for time, longitude in [(1, 1.0002), (2, 1.0008)]],
            "objects": load_objects(layer, include_original=True),
            "warnings": ["Synthetic roof mapping demo"], "report_available": False, "reversal_summary": None,
        }
        with create_server(preview, port, video, workspace_directory=directory / "workspace") as server:
            print(f"Synthetic roof mapping demo: http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Local DJI camera GIS preview and roof annotation workspace.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--manifest", type=Path)
    mode.add_argument("--roof-demo", action="store_true", help="Practice with a synthetic video and temporary SQLite")
    parser.add_argument("--report", type=Path, help="Defaults to adjacent sync_report.json when present")
    parser.add_argument("--objects", action="append", type=Path, default=[],
                        help="Local GeoJSON polygon layer (repeat for multiple layers)")
    parser.add_argument("--objects-crs", help="Override the input CRS for all object layers")
    parser.add_argument("--basemap", type=Path, help="Local GeoTIFF, PNG or JPEG")
    parser.add_argument("--basemap-bounds", type=float, nargs=4, metavar=("WEST", "SOUTH", "EAST", "NORTH"))
    parser.add_argument("--basemap-crs", help="PNG/JPEG CRS (longitude first for geographic coordinates)")
    parser.add_argument("--basemap-world-file", type=Path, help="Local six-line world file for PNG/JPEG")
    parser.add_argument("--video", type=Path, help="Original local MP4 (requires FFmpeg)")
    parser.add_argument("--preview-video", type=Path, help="Optional compatible local MP4 with the same timeline")
    parser.add_argument("--workspace", action="store_true", help="Enable local annotation and review")
    parser.add_argument("--flight-id", help="Private flight ID shared by recordings from the same flight")
    parser.add_argument("--port", type=int, default=8766, help="Loopback port (0 chooses a free port)")
    args = parser.parse_args()
    try:
        if args.roof_demo:
            serve_roof_demo(args.port)
            return
        report = args.report
        if report is None:
            adjacent = args.manifest.with_name("sync_report.json")
            if adjacent.is_file():
                report = adjacent
        if args.flight_id is not None and not args.workspace:
            raise ValueError("--flight-id requires --workspace")
        preview = load_preview(args.manifest, report, object_paths=args.objects,
                               objects_crs=args.objects_crs, video_path=args.video, private_sources=args.workspace,
                               report_layer_errors=True)
        if args.flight_id is not None:
            preview["flight_id"] = args.flight_id
        options = {"workspace_directory": Path("outputs/annotation_workspace")} if args.workspace else {}
        if args.preview_video is not None:
            options["preview_video"] = args.preview_video
        if args.basemap is not None:
            options["basemap"] = load_basemap(args.basemap, args.basemap_bounds, args.basemap_crs,
                                              world_file=args.basemap_world_file)
        elif any(value is not None for value in (args.basemap_bounds, args.basemap_crs, args.basemap_world_file)):
            raise ValueError("Raster georeference options require --basemap")
        with create_server(preview, args.port, args.video, **options) as server:
            print(f"Local GIS preview: http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, OverflowError, ProjError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

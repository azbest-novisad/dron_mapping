"""Read-only, loopback GIS preview of a DJI telemetry manifest."""
from __future__ import annotations

import argparse
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path


FIELDS = ("latitude", "longitude", "relative_height", "aircraft_yaw",
          "gimbal_yaw", "gimbal_pitch", "gimbal_roll")
ASSETS = Path(__file__).with_name("gis_preview")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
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


def load_preview(manifest_path: Path, report_path: Path | None = None) -> dict:
    manifest = read_v1(manifest_path)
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
    return {"points": points, "warnings": warnings, "report_available": report is not None,
            "reversal_summary": reversal_summary}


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
    def __init__(self, *args, routes, **kwargs):
        self.routes = routes
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:
        if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
            self.send_error(403)
            return
        entry = self.routes.get(self.path)
        if entry is None:
            self.send_error(404)
            return
        content_type, content = entry
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format, *args) -> None:
        pass


def create_server(preview: dict, port: int) -> ThreadingHTTPServer:
    data = json.dumps(preview, allow_nan=False).replace("<", r"\u003c")
    page = (ASSETS / "index.html").read_text(encoding="utf-8").replace("__PREVIEW_DATA__", data)
    routes = {
        "/": ("text/html; charset=utf-8", page.encode()),
        "/preview.css": ("text/css; charset=utf-8", (ASSETS / "preview.css").read_bytes()),
        "/preview.js": ("text/javascript; charset=utf-8", (ASSETS / "preview.js").read_bytes()),
    }
    return ThreadingHTTPServer(("127.0.0.1", port), partial(PreviewHandler, routes=routes))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--report", type=Path, help="Defaults to adjacent sync_report.json when present")
    parser.add_argument("--port", type=int, default=8766, help="Loopback port (0 chooses a free port)")
    args = parser.parse_args()
    report = args.report
    if report is None:
        adjacent = args.manifest.with_name("sync_report.json")
        if adjacent.is_file():
            report = adjacent
    try:
        with create_server(load_preview(args.manifest, report), args.port) as server:
            print(f"Local GIS preview: http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

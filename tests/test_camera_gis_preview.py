import http.client
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
from threading import Thread

import pytest
from pyproj import Transformer

from drone_mapping import camera_gis_preview as gis


def write_json(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.fixture
def bundle(tmp_path):
    folder = tmp_path / "folder with spaces"
    folder.mkdir()
    values = dict(latitude=12.5, longitude=25.5, relative_height=12,
                  aircraft_yaw=90, gimbal_yaw=-12, gimbal_pitch=-30, gimbal_roll=-90)
    frames = [
        {"requested_seek_seconds": 3.25, "flight_sample": {"values": {**values, "latitude": 12.6}}},
        {"requested_seek_seconds": 1, "flight_sample": {"values": values}},
        {"requested_seek_seconds": 2, "flight_sample": None},
        {"requested_seek_seconds": 4, "flight_sample": {"values": {
            "latitude": 999, "longitude": 25.6, "aircraft_yaw": False, "gimbal_roll": "invalid",
        }}},
    ]
    manifest = write_json(folder / "arbitrary manifest.json", {
        "schema_version": 1, "frames": frames, "source_filename": "private video.mp4",
        "serial": "PRIVATE_SERIAL", "api_key": "PRIVATE_KEY",
    })
    report = write_json(folder / "report with spaces.json", {
        "schema_version": 1, "warnings": ["FLIGHT_TIMESTAMP_REVERSALS", "</script><img src=x>"],
        "flight_clock_source": "OSD.flyTime",
        "timestamp_reversal_details": [{
            "source_lines": [9, 10], "wall_clock_delta_seconds": -1.2,
            "selected_interval_relation": "BEFORE",
        }],
    })
    return manifest, report


@pytest.mark.parametrize("payload", [
    [], {"schema_version": True, "frames": [{}]}, {"schema_version": 2, "frames": [{}]},
    {"schema_version": 1, "frames": []}, {"schema_version": 1, "frames": [None]},
    {"schema_version": 1, "frames": [{"requested_seek_seconds": True}]},
    {"schema_version": 1, "frames": [{"requested_seek_seconds": float("inf")}]},
    {"schema_version": 1, "frames": [{"requested_seek_seconds": 0, "flight_sample": []}]},
])
def test_invalid_manifest(tmp_path, payload):
    with pytest.raises(ValueError):
        gis.load_preview(write_json(tmp_path / "bad.json", payload))


def test_load_optional_and_missing_data(bundle):
    manifest, report = bundle
    preview = gis.load_preview(manifest, report)
    assert [point["seconds"] for point in preview["points"]] == [1, 2, 3.25, 4]
    for index in (1, 3):
        assert all(preview["points"][index][field] is None for field in gis.FIELDS)
    assert preview["points"][0]["gimbal_roll"] == -90
    assert preview["warnings"][0] == "FLIGHT_TIMESTAMP_REVERSALS"
    assert "CSV lines 9 to 10 (-1.2 s, before the interval)" in preview["reversal_summary"]
    assert gis.load_preview(manifest)["report_available"] is False
    legacy = write_json(report, {"schema_version": 1, "warnings": ["FLIGHT_TIMESTAMP_REVERSALS"]})
    assert "does not locate" in gis.load_preview(manifest, legacy)["reversal_summary"]


def test_cli_loads_companion_report(bundle, monkeypatch, capsys):
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace

    manifest, report = bundle
    report.rename(manifest.with_name("sync_report.json"))
    calls = []

    def fake_server(preview, port, video_path):
        calls.append((preview, port))
        return nullcontext(SimpleNamespace(server_port=port, serve_forever=lambda: None))

    monkeypatch.setattr(gis, "create_server", fake_server)
    monkeypatch.setattr(sys, "argv", ["camera_gis_preview", "--manifest", str(manifest)])
    gis.main()
    assert calls[0][0]["report_available"]
    assert "http://127.0.0.1:8766/" in capsys.readouterr().out


def test_private_loopback_http(bundle):
    preview = gis.load_preview(*bundle)
    with gis.create_server(preview, 0) as server:
        assert server.server_address[0] == "127.0.0.1"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with_request = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                with_request.request("GET", "/")
                response = with_request.getresponse()
                page = response.read().decode()
                assert response.status == 200
                assert response.getheader("Cache-Control") == "no-store"
                assert "default-src 'none'" in response.getheader("Content-Security-Policy")
                assert response.getheader("Referrer-Policy") == "no-referrer"
                assert "FLIGHT_TIMESTAMP_REVERSALS" in page
                for secret in ("PRIVATE_SERIAL", "PRIVATE_KEY", "private video.mp4", "</script><img"):
                    assert secret not in page
                for route in ("/preview.js", "/preview.css", "/telemetry_manifest.json", "/../pyproject.toml"):
                    with_request.request("GET", route)
                    response = with_request.getresponse()
                    assert response.status == (200 if route.startswith("/preview.") else 404)
                    response.read()
                with_request.request("GET", "/", headers={"Host": "untrusted.example"})
                assert with_request.getresponse().status == 403
            finally:
                with_request.close()
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_layer_diagnostics_keep_valid_layers(bundle):
    manifest, _ = bundle
    layer = write_json(manifest.with_name("valid.geojson"), {"type": "FeatureCollection", "features": [{
        "type": "Feature", "id": "synthetic", "geometry": {
            "type": "Polygon", "coordinates": [[[25, 12], [26, 12], [26, 13], [25, 12]]],
        },
    }]})
    broken = layer.with_name("bad.geojson")
    broken.write_text("not GeoJSON", encoding="utf-8")
    empty = layer.with_name("empty.geojson")
    empty.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    preview = gis.load_preview(manifest, object_paths=(broken, layer, empty), report_layer_errors=True)
    assert preview["objects"]
    assert [item["count"] for item in preview["object_layers"]] == [0, len(preview["objects"]), 0]
    assert "error" in preview["object_layers"][0] and "error" not in preview["object_layers"][2]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed for browser-script tests")
def test_timeline_and_map_events(bundle):
    preview = gis.load_preview(*bundle)
    preview["objects"] = gis.load_objects(write_json(bundle[0].with_name("buildings.geojson"), object_layer()))
    preview["video_available"] = True
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("gis_preview_events.cjs")), str(gis.ASSETS / "preview.js")],
        input=json.dumps(preview), text=True, capture_output=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


def object_layer(project=lambda lon, lat: [lon, lat]):
    shell = [[25.5, 12.51], [25.51, 12.51], [25.51, 12.52], [25.5, 12.51]]
    hole = [[25.505, 12.512], [25.508, 12.512], [25.508, 12.515], [25.505, 12.512]]
    other = [[25.51, 12.51], [25.52, 12.51], [25.52, 12.52], [25.51, 12.51]]
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "</script><Roof>", "private": "PRIVATE_ATTRIBUTE"},
         "geometry": {"type": "Polygon", "coordinates": [[project(*p) for p in ring] for ring in (shell, hole)]}},
        {"type": "Feature", "id": "B-2", "properties": None,
         "geometry": {"type": "MultiPolygon", "coordinates": [
             [[project(*p) for p in ring]] for ring in (other, shell)
         ]}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": project(25.5, 12.5)}},
    ]}


def test_object_layers_reproject_and_preserve_rings(bundle):
    manifest, _ = bundle
    layer = write_json(manifest.with_name("buildings.geojson"), object_layer())
    transformer = Transformer.from_crs("OGC:CRS84", "EPSG:3857", always_xy=True)
    projected = object_layer(lambda lon, lat: list(transformer.transform(lon, lat)))
    projected["crs"] = {"type": "name", "properties": {"name": "EPSG:3857"}}
    projected_path = write_json(manifest.with_name("projected.geojson"), projected)
    preview = gis.load_preview(manifest, object_paths=(layer, projected_path))
    assert [item["label"] for item in preview["objects"]] == ["</script><Roof>", "B-2"] * 2
    first, multi, transformed, _ = preview["objects"]
    assert len(first["polygons"][0]) == len(multi["polygons"]) == 2
    for expected, actual in zip(first["polygons"][0], transformed["polygons"][0]):
        for expected_position, actual_position in zip(expected, actual):
            assert actual_position == pytest.approx(expected_position)
    assert "PRIVATE_ATTRIBUTE" not in json.dumps(preview)
    projected.pop("crs")
    write_json(projected_path, projected)
    with pytest.raises(ValueError, match="outside geographic bounds"):
        gis.load_objects(projected_path)
    assert gis.load_objects(projected_path, "EPSG:3857") == preview["objects"][2:]
    projected["features"][0]["geometry"]["coordinates"][0].pop()
    with pytest.raises(ValueError, match="closed polygon ring"):
        gis.load_objects(write_json(projected_path, projected), "EPSG:3857")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg needed for MP4 integration test")
def test_local_video_frames_and_allowlisted_routes(bundle):
    manifest, report = bundle
    video = manifest.with_name("private video.mp4")
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=80x48:r=10:d=2",
        "-f", "lavfi", "-i", "color=blue:s=80x48:r=10:d=2", "-filter_complex", "concat=n=2:v=1:a=0",
        "-c:v", "mpeg4", str(video),
    ], check=True, capture_output=True, timeout=15)
    with pytest.raises(ValueError, match="filename does not match"):
        gis.load_preview(manifest, video_path=video.with_name("another.mp4"))
    preview = gis.load_preview(manifest, report, video_path=video)
    with gis.create_server(preview, 0, video) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection(*server.server_address, timeout=10)
            with closing(connection):
                for index, dominant in [(0, 0), (2, 2)]:
                    connection.request("GET", f"/frames/{index}.jpg")
                    response = connection.getresponse()
                    assert response.status == 200
                    assert response.getheader("Content-Type") == "image/jpeg"
                    assert response.getheader("Cache-Control") == "no-store"
                    jpeg = response.read()
                    pixels = subprocess.run([
                        "ffmpeg", "-v", "error", "-i", "pipe:0", "-frames:v", "1",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
                    ], input=jpeg, check=True, capture_output=True, timeout=10).stdout
                    assert pixels[dominant] > 200
                    assert pixels[2 - dominant] < 40
                for route in ("/frames/3.jpg", "/frames/4.jpg", "/frames/-1.jpg",
                              "/frames/%30.jpg", "/frames/0.jpg?file=C:/Windows/win.ini",
                              "/frames/../preview.js", "/private%20video.mp4", "/buildings.geojson",
                              "/frames/%2e%2e%2ftelemetry_manifest.json"):
                    connection.request("GET", route)
                    response = connection.getresponse()
                    assert response.status == 404, route
                    response.read()
                connection.request("GET", "/frames/0.jpg", headers={"Host": "untrusted.example"})
                assert connection.getresponse().status == 403
        finally:
            server.shutdown()
            thread.join(timeout=3)

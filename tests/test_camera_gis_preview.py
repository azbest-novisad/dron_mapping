import http.client
import json
from pathlib import Path
import shutil
import subprocess
from threading import Thread

import pytest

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

    def fake_server(preview, port):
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


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js needed for browser-script tests")
def test_timeline_and_map_events(bundle):
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("gis_preview_events.cjs")), str(gis.ASSETS / "preview.js")],
        input=json.dumps(gis.load_preview(*bundle)), text=True, capture_output=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr

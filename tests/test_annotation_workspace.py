from contextlib import closing, contextmanager
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from threading import Thread

import pytest

from drone_mapping import camera_gis_preview as gis


@contextmanager
def running(preview, video, directory, *, basemap=None):
    with gis.create_server(preview, 0, video, workspace_directory=directory, basemap=basemap) as server:
        recording = sha256(video.read_bytes()).hexdigest()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection(*server.server_address, timeout=10)
        try:
            def request(route, payload=None, **headers):
                if payload is None:
                    connection.request("GET", route, headers=headers)
                else:
                    time = 2000 if route.endswith("/1") else 1000
                    connection.request("POST", route, json.dumps(payload), {
                        "Origin": f"http://127.0.0.1:{server.server_port}",
                        "X-Workspace-Frame": f"{recording}/{time}",
                        "Content-Type": "application/json", **headers,
                    })
                response = connection.getresponse()
                body = response.read()
                if response.getheader("Content-Type") == "application/json":
                    body = json.loads(body)
                return response.status, body
            yield request, f"http://127.0.0.1:{server.server_port}/"
        finally:
            connection.close()
            server.shutdown()
            thread.join()


@pytest.fixture
def workspace_inputs(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("requires FFmpeg")
    video = tmp_path / "private.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=1440x64:r=2:d=3",
        "-c:v", "mpeg4", str(video),
    ], check=True, capture_output=True, timeout=15)
    layer = tmp_path / "buildings.geojson"
    layer.write_text(json.dumps({"type": "FeatureCollection", "features": [{
        "type": "Feature", "id": "building", "geometry": {
            "type": "Polygon", "coordinates": [[[1, 1], [2, 1], [2, 2], [1, 1]]],
        },
    }]}), encoding="utf-8")
    objects = gis.load_objects(layer)
    building = objects[0]["id"]
    points = [{**dict.fromkeys(gis.FIELDS), "seconds": time, "latitude": 1.2, "longitude": lon}
              for time, lon in [(1, 1.4), (2, 1.8)]]
    preview = {"points": points, "objects": objects, "warnings": ["FRAME_TELEMETRY_GAPS"],
               "report_available": True, "reversal_summary": None}
    return preview, video


def test_workspace_http_restart_and_shared_gis_id(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    building = preview["objects"][0]["id"]
    directory = tmp_path / "workspace"
    annotation = dict(id="a" * 32, polygon=[[5, 5], [1300, 5], [30, 40]], material="unknown",
                      review_status="draft", gis_object_id=None, link_status="unlinked")
    initial = {"revision": 0, "annotations": [annotation]}
    with running(preview, video, directory) as (request, _):
        assert request("/")[0] == request("/workspace.js")[0] == 200
        assert request("/annotations/0", initial)[0] == 400
        assert request("/frames/0.jpg")[0] == 200
        assert request("/annotations/0", initial, Origin="https://example.org")[0] == 403
        assert request("/annotations/0", initial, **{"X-Workspace-Frame": "wrong/1000"})[0] == 409
        assert request("/annotations/0", initial, **{"Content-Type": "text/plain"})[0] == 415
        assert request("/annotations/0", Host="example.org")[0] == 403
        assert request("/annotations/0", **{"Sec-Fetch-Site": "cross-site"})[0] == 403
        for route in ("/annotations/../annotations.sqlite3", "/annotations/%30", "/annotations/2",
                      "/workspace/annotations.sqlite3", "/private.mp4"):
            assert request(route)[0] == request(route, initial)[0] == 404
        assert request("/annotations/0", initial)[0] == 200
        assert request("/annotations/0", initial)[0] == 409
        for polygon in ([[1, 1], [20, 20], [20, 1], [1, 20]], [[1, 1], [1, 1], [30, 30]],
                        [[1, 1], [2000, 1], [30, 30]], [[1, 1], [2, 2], [3, 3]]):
            bad = dict(annotation, id="b" * 32, polygon=polygon)
            assert request("/annotations/0", {"revision": 1, "annotations": [annotation, bad]})[0] == 400
        assert request("/annotations/0")[1]["revision"] == 1
        linked = dict(annotation, gis_object_id=building, link_status="proposed", review_status="submitted")
        bad_link = dict(linked, gis_object_id="missing")
        assert request("/annotations/0", {"revision": 1, "annotations": [bad_link]})[0] == 400
        status, proposed = request("/annotations/0", {"revision": 1, "annotations": [linked]})
        assert status == 200
        record = proposed["annotations"][0]
        assert record["roof_id"] is None
        assert record["original_resolution"] == [1440, 64]
        assert record["frame_time_ms"] == 1000
        assert record["edit_origin"] == "local_operator"
    with running(preview, video, directory) as (request, _):
        assert request("/annotations/0") == (200, proposed)
        assert request("/frames/0.jpg")[0] == request("/frames/1.jpg")[0] == 200
        linked["link_status"] = "confirmed"
        _, first = request("/annotations/0", {"revision": 2, "annotations": [linked]})
        _, second = request("/annotations/1", {"revision": 0, "annotations": [dict(linked, id="c" * 32)]})
        a, b = first["annotations"][0], second["annotations"][0]
        assert a["id"] != b["id"]
        assert a["roof_id"] == b["roof_id"] == building
        assert a["recording_id"] == b["recording_id"]
        assert request("/annotations/0", {"revision": 3, "annotations": []})[0] == 200
        assert request("/annotations/0")[1]["annotations"] == []


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_editor_events():
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("workspace_events.cjs")), str(gis.ASSETS / "workspace.js")],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_operator_layout_in_chromium(workspace_inputs, tmp_path):
    pytest.importorskip("rasterio")
    pytest.importorskip("PIL.Image")
    browser = (os.getenv("WORKSPACE_CHROME") or shutil.which("chrome") or shutil.which("chromium")
               or shutil.which("google-chrome"))
    if not browser and os.name == "nt":
        browser = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
    if not browser or not Path(browser).is_file():
        pytest.skip("requires Chromium or WORKSPACE_CHROME")
    preview, video = workspace_inputs
    raster = tmp_path / "local-raster.png"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-frames:v", "1", "-threads", "1", str(raster)],
                   check=True, capture_output=True, timeout=15)
    bounds = [0.9, 0.9, 2.1, 2.1]
    basemap = gis.load_basemap(raster, bounds, "OGC:CRS84")
    with pytest.raises(ValueError, match="Explicit basemap bounds require"):
        gis.load_basemap(raster, bounds, "EPSG:3857")
    with pytest.raises(ValueError, match="bounds"):
        gis.load_basemap(raster, [170, 1, -170, 2], "OGC:CRS84")
    directory = tmp_path / "with-layer"
    with running(preview, video, directory, basemap=basemap) as (request, url):
        assert request("/basemap/0/0/0.png")[0] == 200
        assert request("/basemap")[0] == 404
        assert request("/local-raster.png")[0] == 404
        with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db, db:
            db.execute("""CREATE TRIGGER reject_other BEFORE INSERT ON frames
                          WHEN NEW.records LIKE '%"material": "other"%'
                          BEGIN SELECT RAISE(ABORT, 'simulated SQLite write error'); END""")
        with running({**preview, "objects": []}, video, tmp_path / "without-layer") as (request, no_layer):
            assert request("/basemap")[0] == 404
            result = subprocess.run(
                ["node", str(Path(__file__).with_name("workspace_browser.cjs")), str(browser),
                 str(tmp_path / "profile"), url, no_layer],
                capture_output=True, text=True, timeout=35,
            )
    assert result.returncode == 0, result.stderr
    with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db:
        rows = db.execute("SELECT time_ms, records FROM frames ORDER BY time_ms").fetchall()
    assert [time_ms for time_ms, _ in rows] == [1000, 2000]
    first, second = [json.loads(records) for _, records in rows]
    assert len(first) == len(second) == 1
    assert first[0]["polygon"] == [[500, 10], [550, 10], [550, 40]]
    assert first[0]["link_status"] == "confirmed"
    assert second[0]["review_status"] == "needs_changes"
    for actual, expected in zip(second[0]["polygon"], [[500, 10], [600, 10], [600, 50]], strict=True):
        assert actual == pytest.approx(expected, abs=4)

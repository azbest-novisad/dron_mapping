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
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import UUID
from zipfile import ZipFile

import pytest

from drone_mapping import camera_gis_preview as gis
from drone_mapping.annotation_workspace import WorkspaceStorage
from drone_mapping.inventory_sources import import_source
from drone_mapping.national_inventory import Inventory


@contextmanager
def running(preview, video, directory, *, basemap=None, preview_video=None):
    with gis.create_server(preview, 0, video, workspace_directory=directory, basemap=basemap,
                           preview_video=preview_video) as server:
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


def test_mp4_ranges_and_preview_route(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    content = video.read_bytes()
    with running(preview, video, tmp_path / "workspace", preview_video=video) as (_, url):
        for route in ("video.mp4", "preview-video.mp4"):
            with urlopen(Request(url + route, method="HEAD")) as response:
                assert response.status == 200 and response.headers["Accept-Ranges"] == "bytes"
                assert int(response.headers["Content-Length"]) == len(content)
                assert response.read() == b""
            for header, start, end in [("bytes=5-24", 5, 24), ("bytes=200-", 200, len(content) - 1),
                                       ("bytes=-32", len(content) - 32, len(content) - 1)]:
                with urlopen(Request(url + route, headers={"Range": header})) as response:
                    assert response.status == 206
                    assert response.headers["Content-Range"] == f"bytes {start}-{end}/{len(content)}"
                    assert response.read() == content[start:end + 1]
            with pytest.raises(HTTPError) as invalid:
                urlopen(Request(url + route, headers={"Range": f"bytes={len(content)}-"}))
            assert invalid.value.code == 416
            assert invalid.value.headers["Content-Range"] == f"bytes */{len(content)}"


def test_canonical_link_confirmation_is_atomic_audited_and_private(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "workspace"
    source = preview["objects"][0]["id"]
    outline = dict(id="a" * 32, polygon=[[5, 5], [100, 5], [100, 40]],
                   material="visually_suspected_fibre_cement", review_status="draft",
                   gis_object_id=None, link_status="unlinked")
    action = dict(annotation=outline["id"], source=source, geometry=None,
                  expected_inventory=None, create=True, operator="Reviewer")
    with running(preview, video, directory) as (request, _):
        assert request("/frames/0.jpg")[0] == 200
        assert request("/annotations/0", {"revision": 0, "annotations": [outline]})[0] == 200
        assert request("/annotations/0", {
            "revision": 1, "annotations": [dict(outline, polygon=[])], "link_action": action,
        })[0] == 400
        assert request("/inventory-associations", {"id": source})[1]["inventory_id"] is None
        assert request("/annotations/0", {
            "revision": 0, "annotations": [outline], "link_action": action,
        })[0] == 409
        status, linked = request("/annotations/0", {
            "revision": 1, "annotations": [outline], "link_action": action,
        })
        assert status == 200
        record = linked["annotations"][0]
        canonical = record["gis_reference"]["inventory_id"]
        assert canonical.startswith("inventory:") and record["gis_reference"]["feature_id"] == "building"
        assert record["material"] == outline["material"]
    with running(preview, video, directory) as (request, _):
        assert request("/annotations/0") == (200, linked)
        assert request("/frames/0.jpg")[0] == 200
        status, result = request("/annotations/0", {
            "revision": 2, "annotations": [outline], "link_action": dict(action, source=None, create=False),
        })
        assert status == 200 and result["annotations"][0]["gis_reference"] is None
        assert request("/inventory-associations", {"id": source})[1]["inventory_id"] == canonical
    with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db:
        assert db.execute("SELECT action, actor FROM inventory_audit WHERE entity='annotation_link' ORDER BY sequence"
                          ).fetchall() == [("link", "Reviewer"), ("unlink", "Reviewer")]
        assert db.execute("SELECT publication_status FROM inventory_objects").fetchall() == [("draft",)]
        assert db.execute("SELECT COUNT(*) FROM inventory_public_projection").fetchone() == (0,)


def test_private_gis_revisions_and_links(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "workspace"
    layer = tmp_path / "buildings.geojson"
    original = layer.read_bytes()
    operator = "O'Brien <script> DROP TABLE frames"
    entry = dict(id=None, revision=0, object_type="auxiliary", geometry_status="approximate",
                 ring=[[1.5, 1.6], [1.51, 1.6], [1.51, 1.61]], operator=operator, evidence="")
    with running(preview, video, directory) as (request, _):
        for headers in ({"Origin": "https://example.org"}, {"Host": "example.org"},
                        {"Sec-Fetch-Site": "cross-site"}):
            assert request("/gis-objects", entry, **headers)[0] == 403
        assert request("/gis-objects", entry, **{"Content-Type": "text/plain"})[0] == 415
        assert request("/gis-objects", dict(entry, geometry_status="orthophoto_traced"))[0] == 400
        assert request("/gis-objects", dict(entry, geometry_status="independently_verified",
                                            evidence="site survey"))[0] == 400
        assert request("/gis-objects", dict(entry, ring=[[1, 1], [2, 1], [2, 2]]))[0] == 400
        assert request("/gis-objects")[1] == []
        pending_status, pending = request("/gis-objects", dict(entry, ring=None))
        assert pending_status == 200 and pending["polygons"] == [] and pending["crs"] is None
        status, created = request("/gis-objects", entry)
        assert status == 200 and UUID(created["id"].removeprefix("local:")).version == 4
        assert "feature_id" not in created
        assert created["operator"] == operator
        assert created["geometry_source"] == "operator_estimate"
        assert created["crs"] == "OGC:CRS84"
        assert created["polygons"][0][0] == entry["ring"] + entry["ring"][:1]
        assert request("/gis-objects", dict(entry, ring=entry["ring"][::-1]))[0] == 400
        change = dict(entry, id=created["id"], revision=1, object_type="garage")
        status, edited = request("/gis-objects", change)
        assert status == 200 and edited["revision"] == 2 and edited["id"] == created["id"]
        assert request("/gis-objects", change)[0] == 409
        assert request("/annotations.sqlite3")[0] == 404
        assert b"<script> DROP TABLE" not in request("/")[1]
        annotation = dict(id="a" * 32, polygon=[[5, 5], [100, 5], [100, 40]],
                          material="visually_suspected_fibre_cement", review_status="draft",
                          gis_object_id=preview["objects"][0]["id"], link_status="confirmed")
        assert request("/frames/0.jpg")[0] == 200
        assert request("/annotations/0", {"revision": 0, "annotations": [annotation]})[0] == 200
        relink = dict(annotation, gis_object_id=edited["id"])
        assert request("/annotations/0", {"revision": 1, "annotations": [relink, dict(relink, id="b" * 32)]})[0] == 400
        status, saved = request("/annotations/0", {"revision": 1, "annotations": [relink]})
        assert status == 200
        assert saved["annotations"][0]["material"] == annotation["material"]
        assert saved["annotations"][0]["gis_reference"] == {"id": edited["id"], "source": "local GIS"}
    with running(preview, video, directory) as (request, _):
        assert {obj["id"]: obj for obj in request("/gis-objects")[1]} == {
            edited["id"]: edited, pending["id"]: pending,
        }
        assert request("/annotations/0")[1] == saved
    assert layer.read_bytes() == original and gis.load_objects(layer) == preview["objects"]
    database = directory / "annotations.sqlite3"
    if os.name != "nt":
        assert database.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(database)) as db, db:
        changes = db.execute("SELECT record FROM gis_object_revisions WHERE id=? ORDER BY revision",
                             (edited["id"],)).fetchall()
        assert [json.loads(row[0]) for row in changes] == [created, edited]
        _, change = [json.loads(row[0]) for row in db.execute("SELECT record FROM gis_link_revisions ORDER BY revision")]
        assert change["before"]["reference"]["feature_id"] == "building"
        assert change["after"]["reference"]["id"] == edited["id"]
    os.link(database, directory / "alias.sqlite3")
    with pytest.raises(ValueError, match="regular local files"):
        gis.create_server(preview, 0, video, workspace_directory=directory)


def test_gis_geotiff_native_crs_and_verification(workspace_inputs, tmp_path):
    rio = pytest.importorskip("rasterio")
    np = pytest.importorskip("numpy")
    from pyproj import Transformer

    preview, video = workspace_inputs
    raster = tmp_path / "local.tif"
    to_lonlat = Transformer.from_crs("EPSG:32634", "OGC:CRS84", always_xy=True)
    with rio.open(raster, "w", driver="GTiff", width=20, height=20, count=1, dtype="uint8",
                  crs="EPSG:32634", transform=rio.transform.from_origin(400000, 5000100, 5, 5)) as dataset:
        dataset.write(np.full((20, 20), 100, dtype="uint8"), 1)
    basemap = gis.load_basemap(raster)
    native = [(400010, 5000090), (400090, 5000090), (400090, 5000010)]
    entry = dict(id=None, revision=0, object_type="canopy", geometry_status="orthophoto_traced",
                 ring=[to_lonlat.transform(*point) for point in native], operator="Tester", evidence="")
    with running(preview, video, tmp_path / "workspace", basemap=basemap) as (request, _):
        assert request("/basemap/0/0/0.png")[0] == 200
        assert request("/gis-objects", dict(entry, ring=[[5, 5], [6, 5], [6, 6]]))[0] == 400
        status, record = request("/gis-objects", entry)
        assert status == 200
        assert record["crs"] == "EPSG:32634" and record["geometry_source"] == "local.tif"
        for actual, expected in zip(record["native_ring"], [*native, native[0]], strict=True):
            assert actual == pytest.approx(expected, abs=1e-6)
        update = dict(entry, id=record["id"], revision=1, geometry_status="independently_verified")
        assert request("/gis-objects", update)[0] == 400
        status, verified = request("/gis-objects", dict(update, evidence="Independent survey 2026-11"))
        assert status == 200 and verified["geometry_status"] == "independently_verified"


def import_pin(directory, path, preview):
    path.write_text("""<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
      <Placemark id="pin"><name>Imported pin</name><description>Unverified note</description>
      <Point><coordinates>1.62,1.39,0</coordinates></Point></Placemark>
    </Document></kml>""", encoding="utf-8")
    storage = WorkspaceStorage(directory)
    previewed = import_source(storage, path, osm=preview["objects"])
    return import_source(storage, path, expect=previewed["token"], operator="Survey operator",
                         osm=preview["objects"])


def test_recovery_stale_preview_batch_restore_and_active_video_blocker(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "recovery"
    result = import_pin(directory, tmp_path / "recover.kml", preview)
    batch = result["batch_id"]
    with running(preview, video, directory) as (request, _):
        state = request("/gis-state")[1]
        source = state["imported"][0]["id"]
        record = {"kind": "source", "id": source, "restore": False}
        undo = {"kind": "batch", "id": batch, "restore": False}
        status, candidate = request("/gis-recovery", undo)
        assert status == 200 and candidate["allowed"]
        assert [item["id"] for item in candidate["items"]] == [source]
        annotation = dict(id="a" * 32, polygon=[[5, 5], [100, 5], [100, 40]], material="unknown",
                          review_status="draft", gis_object_id=source, link_status="confirmed")
        assert request("/frames/0.jpg")[0] == 200
        assert request("/annotations/0", {"revision": 0, "annotations": [annotation]})[0] == 200
        blocked = request("/gis-recovery", record)[1]
        assert blocked["allowed"] is False and blocked["items"][0]["video_links"][0]["annotation"] == annotation["id"]
        assert request("/gis-recovery", dict(undo, operator="Operator", token=candidate["token"]))[0] == 400
        unlink = {"annotation": annotation["id"], "source": None, "geometry": None,
                  "expected_inventory": None, "create": False, "operator": "Operator"}
        assert request("/annotations/0", {"revision": 1, "annotations": [annotation], "link_action": unlink})[0] == 200
        candidate = request("/gis-recovery", undo)[1]
        assert request("/gis-recovery", dict(undo, operator="Operator", token=candidate["token"]))[0] == 200
        assert request("/gis-state")[1]["imported"] == []
        assert request("/gis-recovery", {})[1]["batches"][0]["status"] == "undone"
    with running(preview, video, directory) as (request, _):
        assert request("/gis-state")[1]["imported"] == []
        restore = dict(undo, restore=True)
        candidate = request("/gis-recovery", restore)[1]
        assert request("/gis-recovery", dict(restore, operator="Operator", token=candidate["token"]))[0] == 200
        assert request("/gis-state")[1]["imported"][0]["id"] == source
        assert request("/annotations/0")[1]["annotations"][0]["gis_object_id"] is None
    with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM earth_sources").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM earth_object_revisions").fetchone() == (1,)
        assert db.execute("SELECT action FROM inventory_audit WHERE entity='gis_recovery' ORDER BY sequence"
                          ).fetchall() == [("soft_delete",), ("restore",)]


def test_recovery_blocks_evidence_other_sources_and_updated_batches(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "recovery"
    path = tmp_path / "evidence.kml"
    original = import_pin(directory, path, preview)
    model = Inventory(WorkspaceStorage(directory))
    with running(preview, video, directory) as (request, _):
        pin = request("/gis-state")[1]["imported"][0]["id"]
        identifier = model.create("other", "Operator", "Reviewed source")
        model.attach(identifier, pin, "Operator", "Attach Earth source")
        other = model.source("field_survey", "test", {}, "Operator", "Record observation")
        model.attach(identifier, other, "Operator", "Retain separate survey")
        evidence = model.evidence(identifier, "field_observation", "test", "Operator", "2026-01-01",
                                  "Operator", "Attach observation")
        item = request("/gis-recovery", {"kind": "source", "id": pin, "restore": False})[1]
        assert not item["allowed"]
        assert item["items"][0]["other_sources"] == [other] and item["items"][0]["evidence"] == [evidence[0]]
        path.write_text(path.read_text(encoding="utf-8").replace("1.62", "1.63"), encoding="utf-8")
        summary = import_source(model.storage, path, update=True)
        applied = import_source(model.storage, path, update=True, operator="Operator", expect=summary["token"])
        for batch in (original["batch_id"], applied["batch_id"]):
            impact = request("/gis-recovery", {"kind": "batch", "id": batch, "restore": False})[1]
            assert not impact["allowed"] and any("revision" in reason for reason in impact["items"][0]["blockers"])


def test_earth_canonical_associations_and_legacy_migration(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    osm = preview["objects"][0]["id"]
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    db_path = workspace / "annotations.sqlite3"
    frame = dict(id="a" * 32, polygon=[[5, 5], [100, 5], [100, 40]], material="unknown",
                 review_status="draft", gis_object_id=osm, link_status="confirmed", roof_id=osm)
    original = json.dumps([frame])
    manual = {"id": "local:00000000-0000-4000-8000-000000000001", "label": "Legacy manual",
              "polygons": [[[[1.60, 1.38], [1.64, 1.38], [1.64, 1.42], [1.60, 1.38]]]],
              "source": "local GIS"}
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE frames (recording_id TEXT, time_ms INTEGER, revision INTEGER, records TEXT, "
                   "PRIMARY KEY (recording_id, time_ms))")
        db.execute("CREATE TABLE gis_object_revisions (id TEXT, revision INTEGER, record TEXT NOT NULL, "
                   "PRIMARY KEY (id, revision))")
        db.execute("INSERT INTO frames VALUES (?, ?, ?, ?)", (sha256(video.read_bytes()).hexdigest(), 1000, 3, original))
        db.execute("INSERT INTO gis_object_revisions VALUES (?, ?, ?)", (manual["id"], 1, json.dumps(manual)))
    first = import_pin(workspace, tmp_path / "first.kml", preview)
    assert first["duplicate_candidates"][0]["loaded_matches"] == {"OSM": 1, "MANUAL": 1}
    second = import_pin(workspace, tmp_path / "second.kml", preview)
    assert second["duplicate_candidates"][0]["loaded_matches"] == {"OSM": 1, "MANUAL": 1, "IMPORTED": 1}
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT records FROM frames").fetchone() == (original,)
        assert db.execute("SELECT COUNT(*) FROM inventory_members").fetchone() == (0,)
        earth = db.execute("SELECT id FROM earth_object_revisions WHERE source_key='first.kml'").fetchone()[0]
    with running(preview, video, workspace) as (request, _):
        assert request("/annotations/0") == (200, {"revision": 3, "annotations": [frame]})
        assert request("/gis-objects") == (200, [manual])
        assert request("/inventory-associations", {"id": earth}, Origin="https://example.org")[0] == 403
        status, details = request("/inventory-associations", {"id": earth})
        assert status == 200 and details["inventory_id"] is None and len(details["candidates"]) == 3
        pair = {"id": earth, "target": osm, "operator": "Reviewer", "expected": {earth: None, osm: None}}
        status, details = request("/inventory-associations", pair)
        canonical = details["inventory_id"]
        assert status == 200 and canonical.startswith("inventory:") and details["related"][0]["id"] == osm
        assert request("/inventory-associations", pair)[0] == 409
        pair.update(target=manual["id"], expected={earth: canonical, manual["id"]: None})
        status, details = request("/inventory-associations", pair)
        assert status == 200 and {item["id"] for item in details["related"]} == {osm, manual["id"]}
        assert request("/frames/0.jpg")[0] == 200
        imported_frame = {key: value for key, value in frame.items() if key != "roof_id"}
        imported_frame["gis_object_id"] = earth
        imported_frame["gis_geometry_id"] = earth
        assert request("/annotations/0", {"revision": 3, "annotations": [imported_frame]})[0] == 400
        imported_frame["gis_geometry_id"] = manual["id"]
        status, saved = request("/annotations/0", {"revision": 3, "annotations": [imported_frame]})
        assert status == 200 and saved["annotations"][0]["gis_reference"]["inventory_id"] == canonical
        assert saved["annotations"][0]["gis_reference"]["geometry_reference"]["id"] == manual["id"]
        assert saved["annotations"][0]["roof_id"] == earth
    with running(preview, video, workspace) as (request, _):
        assert request("/annotations/0") == (200, saved)
        assert request("/inventory-associations", {"id": earth})[1]["inventory_id"] == canonical
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT operator FROM inventory_link_audit ORDER BY sequence").fetchall() == [
            ("Reviewer",), ("Reviewer",),
        ]
        audit = db.execute("SELECT record FROM gis_link_revisions").fetchone()[0]
        assert json.loads(audit)["before"]["reference"]["id"] == osm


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
    compatible = tmp_path / "preview.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-an", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(compatible)],
                   check=True, capture_output=True, timeout=15)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-frames:v", "1", "-threads", "1", str(raster)],
                   check=True, capture_output=True, timeout=15)
    bounds = [0.9, 0.9, 2.1, 2.1]
    basemap = gis.load_basemap(raster, bounds, "OGC:CRS84")
    with pytest.raises(ValueError, match="Explicit basemap bounds require"):
        gis.load_basemap(raster, bounds, "EPSG:3857")
    with pytest.raises(ValueError, match="bounds"):
        gis.load_basemap(raster, [170, 1, -170, 2], "OGC:CRS84")
    directory = tmp_path / "with-layer"
    import_pin(directory, tmp_path / "test-import.kml", preview)
    model = Inventory(WorkspaceStorage(directory), moderators={"Reviewer"})
    canonical = model.create("building", "Operator", "Synthetic evidence fixture")
    osm = preview["objects"][0]
    source = model.source("osm", osm["feature_id"], osm, "Operator", "Register footprint", identifier=osm["id"])
    model.attach(canonical, source, "Operator", "Attach footprint")
    item = model.evidence(canonical, "field_observation", "synthetic", "Operator", "2026-01-01",
                          "Operator", "Fixture evidence")
    model.review_evidence(*item, "accepted", "Reviewer", "Verified fixture observation")
    kml = tmp_path / "picked.kml"
    kml.write_text("""<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
      <Placemark id="picker-point"><Point><coordinates>1.8,1.2</coordinates></Point></Placemark>
      <Placemark id="picker-polygon"><Polygon><outerBoundaryIs><LinearRing>
       <coordinates>1.7,1.1 1.74,1.1 1.74,1.14 1.7,1.1</coordinates>
      </LinearRing></outerBoundaryIs></Polygon></Placemark>
    </Document></kml>""", encoding="utf-8")
    kmz = tmp_path / "picked.kmz"
    with ZipFile(kmz, "w") as archive:
        archive.writestr("doc.kml", """<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark id="kmz-line">
        <LineString><coordinates>1.72,1.1 1.74,1.15</coordinates></LineString></Placemark></kml>""")
    with running(preview, video, directory, basemap=basemap, preview_video=compatible) as (request, url):
        assert request("/basemap/0/0/0.png")[0] == 200
        assert request("/basemap")[0] == 404
        assert request("/local-raster.png")[0] == 404
        with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db, db:
            db.execute("""CREATE TRIGGER reject_other BEFORE INSERT ON frames
                          WHEN NEW.records LIKE '%"material": "other"%'
                          BEGIN SELECT RAISE(ABORT, 'simulated SQLite write error'); END""")
        without_map = {**preview, "objects": [], "points": [
            {**point, "latitude": None, "longitude": None} for point in preview["points"]
        ]}
        with running(without_map, video, tmp_path / "without-layer") as (request, no_layer):
            assert request("/basemap")[0] == 404
            result = subprocess.run(
                ["node", str(Path(__file__).with_name("workspace_browser.cjs")), str(browser),
                 str(tmp_path / "profile"), url, no_layer, str(kml), str(kmz)],
                capture_output=True, text=True, timeout=60,
            )
    assert result.returncode == 0, result.stderr
    with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db:
        rows = db.execute("SELECT time_ms, records FROM frames ORDER BY time_ms").fetchall()
    assert [time_ms for time_ms, _ in rows] == [1000, 2000]
    first, second = [json.loads(records) for _, records in rows]
    assert len(first) == len(second) == 1
    for actual, expected in zip(first[0]["polygon"], [[510, 12], [550, 10], [550, 40]], strict=True):
        assert actual == pytest.approx(expected, abs=3)
    assert first[0]["link_status"] == "confirmed"
    assert second[0]["review_status"] == "needs_changes"
    for actual, expected in zip(second[0]["polygon"], [[500, 10], [600, 10], [600, 50]], strict=True):
        assert actual == pytest.approx(expected, abs=4)

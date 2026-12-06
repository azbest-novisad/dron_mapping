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
from types import SimpleNamespace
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


def test_guided_roof_demo_uses_temporary_workspace(monkeypatch, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("requires FFmpeg")
    monkeypatch.chdir(tmp_path)
    workspaces = []
    create_server = gis.create_server

    @contextmanager
    def inspect(preview, port, video, *, workspace_directory):
        assert port == 0
        assert video.parent == workspace_directory.parent
        assert preview["objects"][0]["feature_id"] == "demo-building"
        workspaces.append(workspace_directory)
        with monkeypatch.context() as real:
            real.setattr(gis, "create_server", create_server)
            with running(preview, video, workspace_directory) as (request, _):
                assert (workspace_directory / "annotations.sqlite3").is_file()
                assert b"Help / How to map roofs" in request("/")[1]
                assert request("/mapped-roofs") == (200, [])
                assert request("/frames/0.jpg")[0] == request("/frames/1.jpg")[0] == 200
        yield SimpleNamespace(server_port=0, serve_forever=lambda: None)

    monkeypatch.setattr(gis, "create_server", inspect)
    monkeypatch.setattr("sys.argv", ["camera_gis_preview", "--roof-demo", "--port", "0"])
    gis.main()
    (workspace,) = workspaces
    assert not workspace.parent.exists()
    assert not (tmp_path / "outputs").exists()
def test_annotation_audit_counts_saved_polygons_per_recording(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "audit"
    workspace = gis.AnnotationWorkspace(directory, video, preview)
    model = Inventory(workspace)
    osm = preview["objects"][0]
    building = model.create("building", "Tester", "Synthetic building")
    source = model.source("osm", osm["feature_id"], osm, "Tester", "Synthetic footprint", identifier=osm["id"])
    model.attach(building, source, "Tester", "Synthetic assignment")
    section = model.section(building, "Main roof", "Tester", "Synthetic section")

    def polygon(key, status="unlinked"):
        return dict(id=key * 32, polygon=[[5, 5], [100, 5], [30, 40]], material="unknown",
                    review_status="draft", gis_object_id=osm["id"] if status != "unlinked" else None,
                    link_status=status)

    for index, key, other in [(0, "a", polygon("c", "proposed")), (1, "b", polygon("d"))]:
        workspace.dimensions[index] = (1440, 64)
        annotations = [polygon(key, "confirmed"), other]
        workspace.save(index, {"revision": 0, "annotations": annotations})
        workspace.save(index, {"revision": 1, "annotations": annotations, "roof_action": {
            "annotation": key * 32, "inventory": building, "section": section, "label": None, "operator": "Tester",
        }})
    second_video = tmp_path / "other.mp4"
    second_video.write_bytes(video.read_bytes() + b"other recording")
    other = gis.AnnotationWorkspace(directory, second_video, preview)
    other.dimensions[0] = (1440, 64)
    other.save(0, {"revision": 0, "annotations": [polygon("e", "confirmed")]})
    before = [workspace.load(index) for index in range(2)]
    with running(preview, video, directory) as (request, _):
        status, result = request("/annotation-audit")
        assert status == 200
        assert result["counts"] == {
            "total": 4, "confirmed": 2, "proposed": 1, "unlinked": 1,
            "inventory_assigned": 2, "inventory_unassigned": 2, "section_assigned": 2, "section_unassigned": 2,
            "distinct_frames": 2, "distinct_buildings": 1, "distinct_sections": 1,
        }
        assert result["outstanding"] == [
            {"index": 0, "time_ms": 1000, "number": 2, "annotation": "c" * 32,
             "gis": "proposed", "inventory": False, "section": False},
            {"index": 1, "time_ms": 2000, "number": 2, "annotation": "d" * 32,
             "gis": "unlinked", "inventory": False, "section": False},
        ]
        assert [entry["annotation"] for entry in result["incomplete"]] == [key * 32 for key in "acbd"]
        assert all(entry["material_review"] for entry in result["incomplete"])
        status, current = request("/annotation-audit/0")
        assert status == 200 and (current["index"], current["timepoints"]) == (0, 2)
        assert current["counts"] == {
            "total": 2, "confirmed": 1, "proposed": 1, "unlinked": 0,
            "inventory_assigned": 1, "inventory_unassigned": 1, "section_assigned": 1,
            "section_unassigned": 1, "distinct_frames": 1, "distinct_buildings": 1, "distinct_sections": 1,
        }
        assert current["observations"] == [
            {"index": 0, "time_ms": 1000, "number": 1, "annotation": "a" * 32,
             "gis": "confirmed", "inventory": True, "section": True},
            result["outstanding"][0],
        ]
        assert request("/annotation-audit/1")[1]["counts"]["unlinked"] == 1
        assert request("/annotation-audit/2")[0] == 404
    assert [workspace.load(index) for index in range(2)] == before
    assert other.annotation_audit()["outstanding"][0]["annotation"] == "e" * 32
    assert other.annotation_audit(1)["observations"] == []
    assert other.annotation_audit(1)["counts"]["total"] == 0


def test_multiframe_roof_identity_and_migration(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "multiframe"
    workspace = gis.AnnotationWorkspace(directory, video, dict(preview, flight_id="test-flight-one"))
    with closing(workspace.connect()) as db, db:
        db.execute("DROP TABLE roof_frame_links_v1")
        db.execute("DROP TABLE roof_recording_flights")
    workspace = gis.AnnotationWorkspace(directory, video, dict(preview, flight_id="test-flight-one"))
    (backup,) = (directory / "backups").glob("*.sqlite3")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='roof_frame_links_v1'").fetchone()
    model = Inventory(workspace)
    identifier = model.create("building", "Tester", "Synthetic object")
    section = model.section(identifier, "Main roof", "Tester", "Synthetic roof")
    alternate = model.section(identifier, "Rear roof", "Tester", "Synthetic roof")
    prior = model.get(identifier)
    second_video = tmp_path / "different-recording.mp4"
    second_video.write_bytes(video.read_bytes() + b"distinct recording")
    second = gis.AnnotationWorkspace(directory, second_video, dict(preview, flight_id="test-flight-two"))
    with pytest.raises(ValueError, match="different local flight ID"):
        gis.AnnotationWorkspace(directory, second_video, dict(preview, flight_id="test-flight-one"))
    cases = [(workspace, 0, "a" * 32), (workspace, 1, "b" * 32), (second, 0, "c" * 32)]
    for storage, index, key in cases:
        storage.dimensions[index] = (1440, 64)
        annotation = dict(id=key, polygon=[[5, 5], [100, 5], [30, 40]], material="unknown",
                          review_status="draft", gis_object_id=None, link_status="unlinked")
        storage.save(index, {"revision": 0, "annotations": [annotation]})
        action = dict(annotation=key, inventory=identifier, section=section, label=None, operator="Tester")
        body = {"revision": 1, "annotations": [annotation], "roof_action": action}
        assert storage.save(index, body)["roof_links"][key] == {"object": identifier, "section": section}
        storage.save(index, dict(body, revision=2))

    (roof,) = workspace.mapped_roofs()
    assert roof["id"] == identifier and roof["frame_count"] == 3 and roof["flight_count"] == 2
    assert roof["unassigned_recordings"] == 0
    mapped = next(item for item in roof["sections"] if item["id"] == section)
    assert [row["number"] for row in mapped["frames"]] == [1, 1, 1]
    assert {row["annotation"] for row in mapped["frames"]} == {case[2] for case in cases}
    assert mapped["evidence_status"] == "unreviewed frame references"
    key = cases[0][2]
    original = workspace.load(0)
    editable = ("id", "polygon", "material", "review_status", "gis_object_id", "link_status")
    body = {"revision": original["revision"],
            "annotations": [{field: original["annotations"][0][field] for field in editable}]}
    with pytest.raises(ValueError, match="already exists"):
        workspace.save(0, dict(body, roof_action=dict(action, annotation=key, section=None, label="MAIN ROOF")))
    with pytest.raises(ValueError, match="Unlink"):
        workspace.save(0, dict(body, annotations=[]))
    extra = dict(body["annotations"][0], id="d" * 32)
    workspace.save(0, dict(body, annotations=[*body["annotations"], extra]))
    with pytest.raises(ValueError, match="already has evidence from this frame"):
        workspace.save(0, dict(body, revision=body["revision"] + 1, annotations=[*body["annotations"], extra],
                               roof_action=dict(action, annotation=extra["id"])))
    assert workspace.load(0)["revision"] == body["revision"] + 1
    body["revision"] += 1
    workspace.save(0, dict(body, roof_action=dict(action, annotation=key, section=alternate)))
    restarted = gis.AnnotationWorkspace(directory, video, preview)
    assert restarted.load(0)["roof_links"][key]["section"] == alternate
    restarted.dimensions[0] = (1440, 64)
    restarted.save(0, dict(body, revision=body["revision"] + 1,
                           roof_action=dict(action, annotation=key, inventory=None, section=None)))
    with closing(restarted.connect()) as db:
        assert db.execute("SELECT action FROM inventory_audit WHERE entity='roof_frame_link' AND entity_id=? "
                          "ORDER BY sequence", (key,)).fetchall() == [("link",), ("change",), ("unlink",)]
        assert db.execute("SELECT count(*) FROM roof_frame_links_v1").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM inventory_evidence").fetchone() == (0,)
    assert model.get(identifier) == prior
    assert model.public_projection() == {"objects": []}
    assert "roof_links" not in restarted.load(0)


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
        status, saved = request("/annotations/0", {"revision": 1, "annotations": [relink, dict(relink, id="b" * 32)]})
        assert status == 200
        assert saved["annotations"][0]["material"] == annotation["material"]
        assert saved["annotations"][0]["gis_reference"] == {"id": edited["id"], "source": "local GIS"}
        model = Inventory(WorkspaceStorage(directory))
        canonical = model.create("building", "Tester", "Synthetic canonical object")
        model.attach(canonical, edited["id"], "Tester", "Test frame counter")
        assert request("/gis-state")[1]["flags"][edited["id"]]["frame_count"] == 1
        (mapped,) = request("/mapped-roofs")[1]
        assert mapped["frame_count"] == 1 and len(mapped["legacy_annotations"]) == 2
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
        _, change = [json.loads(row[0]) for row in db.execute(
            "SELECT record FROM gis_link_revisions WHERE annotation_id=? ORDER BY revision", (annotation["id"],))]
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


def test_bookmarks_migrate_restart_and_undo(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "bookmarks"
    workspace = WorkspaceStorage(directory)
    with closing(workspace.connect()) as db, db:
        db.execute("DROP TABLE frame_bookmarks")
    preview = dict(preview, flight_id="test-flight")
    key = "ff20132d-0374-4a13-adfc-c4d2b2c3b91f"
    mark = dict(id=key, action="mark", time_ms=1234, creator="Reviewer", reason="Clear roof", note="North edge")
    with running(preview, video, directory) as (request, _):
        status, result = request("/frame-bookmarks", mark)
        assert status == 200
        (saved,) = result["bookmarks"]
        assert saved["flight_id"] == "test-flight" and saved["time_ms"] == 1234
        assert saved["creator"] == mark["creator"] and saved["note"] == mark["note"]
        assert request("/frame-bookmarks", mark)[1] == result
        assert request("/frame-bookmarks", dict(id=key, action="delete"))[1] == {"bookmarks": [], "undo": key}
    with running(preview, video, directory) as (request, _):
        assert request("/frame-bookmarks")[1] == {"bookmarks": [], "undo": key}
        assert request("/frame-bookmarks", dict(id=key, action="undo"))[1] == result
        assert request("/annotations/0")[1]["annotations"] == []
        assert request("/mapped-roofs")[1] == []
    (backup,) = (directory / "backups").glob("*.sqlite3")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='frame_bookmarks'").fetchone()


def test_earth_working_revision_and_single_feature_deactivation(workspace_inputs, tmp_path):
    preview, video = workspace_inputs
    directory = tmp_path / "earth-edit"
    result = import_pin(directory, tmp_path / "editable.kml", preview)
    with running(preview, video, directory) as (request, _):
        original = request("/gis-state")[1]["imported"][0]
        key = original["id"]
        storage = WorkspaceStorage(directory)
        model = Inventory(storage)
        canonical = model.create("other", "Reviewer", "Synthetic published object")
        model.attach(canonical, key, "Reviewer", "Attach import")
        with closing(storage.connect()) as db, db:
            db.execute("UPDATE inventory_objects SET publication_status='approved' WHERE id=?", (canonical,))
        before = model.get(canonical)
        edit = dict(id=key, revision=original["revision"], label="Working name", description="Working note",
                    coordinates=[1.61, 1.38], operator="Reviewer")
        status, response = request("/earth-record", edit)
        assert status == 200
        (updated,) = response["state"]["imported"]
        assert updated["id"] == key and updated["label"] == edit["label"]
        assert updated["geometry"]["coordinates"] == edit["coordinates"]
        assert updated["source_description"] == original["source_description"]
        assert request("/inventory-associations", {"id": key})[0] == 200
        assert model.get(canonical) == before
        assert request("/earth-record", edit)[0] == 409
        for restoring in (False, True):
            action = dict(kind="source", id=key, restore=restoring)
            review = request("/gis-recovery", action)[1]
            assert review["allowed"] and [item["id"] for item in review["items"]] == [key]
            assert request("/gis-recovery", dict(action, token=review["token"], operator="Reviewer"))[0] == 200
            assert request("/gis-state")[1]["imported"] == ([updated] if restoring else [])
            (batch,) = request("/gis-recovery", {})[1]["batches"]
            assert batch["id"] == result["batch_id"] and batch["status"] == "active"
    with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db:
        prior, current = [json.loads(row[0]) for row in db.execute(
            "SELECT record FROM earth_object_revisions WHERE id=? ORDER BY revision", (key,))]
        assert current["original_geometry"] == prior["original_geometry"]
        assert current["normalized_geometry"] == prior["normalized_geometry"]
        assert db.execute("SELECT COUNT(*) FROM earth_sources").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM inventory_source_versions WHERE source_id=?", (key,)).fetchone() == (1,)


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
    if not shutil.which("ffprobe"):
        pytest.skip("requires FFprobe for display rotation metadata")
    browser = (os.getenv("WORKSPACE_CHROME") or shutil.which("chrome") or shutil.which("chromium")
               or shutil.which("google-chrome"))
    if not browser and os.name == "nt":
        browser = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
    if not browser or not Path(browser).is_file():
        pytest.skip("requires Chromium or WORKSPACE_CHROME")
    preview, video = workspace_inputs
    raster = tmp_path / "local-raster.png"
    compatible = tmp_path / "preview.mp4"
    tagged = tmp_path / "tagged.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i", str(video),
                    "-c", "copy", str(tagged)], check=True, capture_output=True, timeout=15)
    assert gis.media_metadata(tagged)["rotation_clockwise"] == 270
    video = tagged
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
                ["node", "--max-old-space-size=192", str(Path(__file__).with_name("workspace_browser.cjs")), str(browser),
                 str(tmp_path / "profile"), url, no_layer, str(kml), str(kmz)],
                capture_output=True, text=True, timeout=60,
            )
    assert result.returncode == 0, result.stderr
    storage = WorkspaceStorage(directory)
    import_review = import_source(storage, kml)
    import_source(storage, kml, expect=import_review["token"], operator="Browser reviewer")
    orientation_preview = {**preview, "points": [
        {**preview["points"][0], "seconds": time_ms / 1000, "longitude": 1.2 + time_ms / 4000, "gimbal_yaw": yaw,
         "gimbal_pitch": -90, "gimbal_roll": 0}
        for time_ms, yaw in [(500, 315), (750, 270), (1000, 180), (1500, 90), (2000, 359), (2250, 0), (2500, None)]
    ]}
    with running(orientation_preview, video, directory, basemap=basemap, preview_video=compatible) as (_, url):
        result = subprocess.run(
            ["node", "--max-old-space-size=192", str(Path(__file__).with_name("workspace_browser.cjs")),
             str(browser), str(tmp_path / "restart-profile"), url, "--verify-restart"],
            capture_output=True, text=True, timeout=60,
        )
    assert result.returncode == 0, result.stderr
    with closing(sqlite3.connect(directory / "annotations.sqlite3")) as db:
        rows = db.execute("SELECT time_ms, records FROM frames ORDER BY time_ms").fetchall()
    assert [time_ms for time_ms, _ in rows] == [1000, 2000]
    first, second = [json.loads(records) for _, records in rows]
    assert len(first) == 1 and len(second) == 3
    for actual, expected in zip(first[0]["polygon"], [[510, 12], [550, 10], [550, 40]], strict=True):
        assert actual == pytest.approx(expected, abs=3)
    assert first[0]["link_status"] == "confirmed"
    assert second[0]["review_status"] == "needs_changes"
    for actual, expected in zip(second[0]["polygon"], [[500, 10], [600, 10], [600, 50]], strict=True):
        assert actual == pytest.approx(expected, abs=4)


@pytest.fixture
def reconciliation_inputs(workspace_inputs, tmp_path):
    from drone_mapping.annotation_workspace import AnnotationWorkspace

    preview, video = workspace_inputs
    preview["points"].append({**preview["points"][-1], "seconds": 2.5})
    directory = tmp_path / "reconciliation"
    workspace = AnnotationWorkspace(directory, video, preview)
    source = preview["objects"][0]["id"]

    def seed(target, counts, *, first=1, proposed=False):
        assignments = {}
        with closing(target.connect()) as db, db:
            for index, (time, count) in enumerate(zip(target.times, counts)):
                records = []
                for offset in range(count):
                    key = f"{first + 10 * index + offset:032x}"
                    records.append({"id": key, "gis_object_id": source, "link_status": "confirmed",
                                    "material": "unknown"})
                    assignments[key] = {"label": "Roof 1"}
                if proposed and index == 0:
                    records.append({"id": "f" * 32, "gis_object_id": source, "link_status": "proposed"})
                db.execute("INSERT INTO frames VALUES (?, ?, 1, ?)",
                           (target.recording_id, time, json.dumps(records)))
        return dict(source=source, kind="auxiliary", operator="Synthetic reviewer", assignments=assignments)

    return workspace, preview, video, directory, seed


def test_reconciliation_preview_commit_retry_and_second_recording(reconciliation_inputs, tmp_path):
    from drone_mapping.annotation_workspace import AnnotationWorkspace

    workspace, preview, video, directory, seed = reconciliation_inputs
    payload = seed(workspace, [1, 1, 1], proposed=True)
    route = "/inventory-reconciliation"
    with running(preview, video, directory) as (request, _):
        status, data = request(route)
        assert status == 200
        group, = data["groups"]
        assert (group["distinct_frames"], group["maximum"], group["kind"]) == (3, 1, "auxiliary")
        assert len(group["observations"]) == 3
        status, reviewed = request(route, payload)
        assert status == 200 and reviewed["inventory"] is None
        assert request(route)[1]["groups"] == data["groups"]
        confirmation = dict(payload, token=reviewed["token"])
        status, result = request(route, confirmation)
        assert status == 200 and result["assigned"] == 3
        assert request(route, confirmation) == (200, result)
        counts = request("/annotation-audit")[1]["counts"]
        assert (counts["total"], counts["confirmed"], counts["proposed"], counts["distinct_frames"],
                counts["distinct_buildings"], counts["distinct_sections"], counts["section_assigned"]) == (4, 3, 1, 3, 1, 1, 3)

    second_video = tmp_path / "second-reconciliation.mp4"
    second_video.write_bytes(video.read_bytes() + b"second recording")
    second = AnnotationWorkspace(directory, second_video, preview)
    payload = seed(second, [1], first=100)
    group, = second.reconcile()["groups"]
    assert group["inventory"] == result["inventory"]
    section, = group["sections"]
    payload["assignments"] = {key: {"section": section["id"]} for key in payload["assignments"]}
    reviewed = second.reconcile(payload)
    assert second.reconcile(dict(payload, token=reviewed["token"]))["inventory"] == result["inventory"]
    with closing(workspace.connect()) as db:
        assert db.execute("SELECT count(*) FROM inventory_objects").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM inventory_roof_sections").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM roof_frame_links_v1").fetchone() == (4,)
        assert db.execute("SELECT count(*) FROM inventory_audit WHERE entity='inventory_reconciliation'").fetchone() == (2,)


@pytest.mark.parametrize("counts", [(4, 0), (1, 1)])
def test_reconciliation_classification_conflicts_and_rollback(reconciliation_inputs, monkeypatch, counts):
    from drone_mapping.annotation_workspace import RevisionConflict
    from drone_mapping import roof_identity

    workspace, _, _, _, seed = reconciliation_inputs
    payload = seed(workspace, counts)
    group, = workspace.reconcile()["groups"]
    assert group["maximum"] == max(counts)
    if max(counts) > 1:
        with pytest.raises(RevisionConflict, match="same frame"):
            workspace.reconcile(payload)
    payload["assignments"] = {key: {"label": f"Roof {i}"}
                              for i, key in enumerate(payload["assignments"], 1)}
    confirmation = dict(payload, token=workspace.reconcile(payload)["token"])
    with closing(workspace.connect()) as db, db:
        db.execute("UPDATE frames SET revision=2 WHERE recording_id=?", (workspace.recording_id,))
    with pytest.raises(RevisionConflict, match="group changed"):
        workspace.reconcile(confirmation)

    original = roof_identity.apply

    def fail_after_write(*args):
        original(*args)
        raise ValueError("injected write failure")

    confirmation["token"] = workspace.reconcile(payload)["token"]
    with monkeypatch.context() as patch:
        patch.setattr(roof_identity, "apply", fail_after_write)
        with pytest.raises(ValueError, match="injected"):
            workspace.reconcile(confirmation)
    with closing(workspace.connect()) as db:
        for table in ("inventory_objects", "inventory_roof_sections", "roof_frame_links_v1",
                      "inventory_audit", "inventory_members"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)

    result = workspace.reconcile(confirmation)
    assert result["assigned"] == sum(counts)
    group, = workspace.reconcile()["groups"]
    assert len(group["sections"]) == sum(counts)
    row = group["observations"][0]
    with pytest.raises(RevisionConflict, match="different roof"):
        workspace.reconcile(dict(payload, assignments={row["annotation"]: {"label": "Different roof"}}))

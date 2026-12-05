from contextlib import closing
import json
import sqlite3

import pytest

from drone_mapping.annotation_workspace import WorkspaceStorage
from drone_mapping.inventory_sources import import_source, link_members, visible_earth, earth_objects
from drone_mapping.camera_gis_preview import load_objects
from drone_mapping.national_inventory import Inventory


@pytest.fixture
def model(tmp_path):
    storage = WorkspaceStorage(tmp_path / "private")
    return Inventory(storage, moderators={"reviewer", "submitter"})


def test_additive_migration_preserves_frames_membership_and_committed_wal(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir()
    path = directory / "annotations.sqlite3"
    identifier = "inventory:10000000-0000-4000-8000-000000000002"
    original = '[{"id":"legacy", "gis_object_id":"legacy-osm"}]'
    with closing(sqlite3.connect(path)) as old:
        old.execute("PRAGMA journal_mode=WAL")
        old.execute("PRAGMA wal_autocheckpoint=0")
        with old:
            old.execute("CREATE TABLE frames (recording_id TEXT, time_ms INTEGER, revision INTEGER, records TEXT)")
            old.execute("INSERT INTO frames VALUES ('flight', 1000, 7, ?)", (original,))
            old.execute("CREATE TABLE inventory_members (object_id TEXT PRIMARY KEY, inventory_id TEXT, reference TEXT)")
            old.execute("INSERT INTO inventory_members VALUES ('legacy-osm', ?, ?)",
                        (identifier, '{"id":"legacy-osm","feature_id":"way/123"}'))
        storage = WorkspaceStorage(directory)
        registry = Inventory(storage)
        assert registry.get(identifier)["active_id"] == identifier
        assert registry.source_records(identifier)[0]["external_id"] == "way/123"
        drone = registry.attach_drone_annotation(identifier, "flight", 1000, "legacy", "operator", "Reviewed drone source")
        assert registry.source_versions(drone)[0]["data"]["frame_revision"] == 7
        with closing(storage.connect()) as live:
            assert live.execute("SELECT records FROM frames").fetchall() == [(original,)]
        WorkspaceStorage(directory)
        backups = list((directory / "backups").glob("*.sqlite3"))
        assert len(backups) == 1
        with closing(sqlite3.connect(backups[0])) as backup:
            assert backup.execute("PRAGMA quick_check").fetchone() == ("ok",)
            assert backup.execute("SELECT records FROM frames").fetchall() == [(original,)]
            assert backup.execute("SELECT 1 FROM sqlite_master WHERE name='inventory_objects'").fetchone() is None


def test_migration_stops_when_backup_fails(tmp_path, monkeypatch):
    path = tmp_path / "annotations.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE frames (legacy TEXT)")
        db.execute("INSERT INTO frames VALUES ('legacy')")

    def fail(_):
        raise OSError("simulated backup failure")

    monkeypatch.setattr(WorkspaceStorage, "backup", fail)
    with pytest.raises(OSError, match="backup failure"):
        WorkspaceStorage(tmp_path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM frames").fetchall() == [("legacy",)]
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [("frames",)]


def test_point_polygon_native_preservation_and_reversible_merge(model, tmp_path):
    osm = tmp_path / "layer.geojson"
    shape = {"type": "Polygon", "coordinates": [[[1, 1], [3, 1], [3, 3], [1, 1]]]}
    feature = {"type": "Feature", "geometry": shape, "id": "way/42", "properties": {"source_tag": "private"}}
    osm.write_text(json.dumps({"type": "FeatureCollection", "features": [feature]}), encoding="utf-8")
    building = load_objects(osm, include_original=True)[0]
    source = tmp_path / "survey.kml"
    source.write_text("""<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark id="p">
        <Point><coordinates>2,1.5,44</coordinates></Point></Placemark></kml>""", encoding="utf-8")
    report = import_source(model.storage, source, osm=[building])
    import_source(model.storage, source, osm=[building], operator="operator", expect=report["token"])
    with model.edit() as db:
        earth = earth_objects(db)[0]
    assert model.review_queue() == [tuple(sorted((earth["id"], building["id"])))]
    with model.edit() as db:
        first = link_members(db, visible_earth(earth), building, "operator")
    assert model.review_queue() == []
    assert {item["source_type"] for item in model.source_records(first)} == {"osm", "google_earth"}
    assert model.source_versions(earth["id"])[-1]["data"]["original_geometry"]["parsed"]["coordinates"] == [2, 1.5, 44]
    assert json.loads(model.source_versions(building["id"])[-1]["data"]["original_feature"]) == feature
    second = model.create("garage", "operator", "Separate survey identity")
    survey = model.source("field_survey", "sample field reference", {"field": "private"}, "operator", "Record survey")
    model.attach(second, survey, "operator", "Survey matches garage")
    model.suggest_duplicate(earth["id"], survey, "operator", "Review possible duplicate")
    assert model.get(second)["active_id"] == second
    with pytest.raises(ValueError, match="trusted"):
        model.merge(first, second, "unverified", "Potential duplicate")
    merge = model.merge(first, second, "reviewer", "Reviewed same physical object")
    assert model.get(second)["active_id"] == first
    assert len(model.source_records(second)) == 3
    model.rollback_merge(merge, "reviewer", "Correct mistaken association")
    assert Inventory(WorkspaceStorage(model.storage.directory)).get(second)["active_id"] == second
    assert len(model.source_records(first)) == 2
    model.detach(second, survey, "operator", "Disputed association")
    assert model.source_versions(survey)[0]["data"]["field"] == "private"
    model.attach(second, survey, "operator", "Association restored")
    with closing(model.storage.connect()) as db:
        assert db.execute("SELECT action FROM inventory_audit WHERE entity='merge' ORDER BY sequence").fetchall() == [
            ("merge",), ("rollback",),
        ]


def report(model, obj, section, path):
    return model.evidence(obj, "laboratory_report", "private document key", "Laboratory", "2026-11-01",
                          "operator", "Attach private report", section=section, path=path)


def verify(model, section, evidence, finding, **extra):
    return model.lab_sample(section, *evidence, sample_id="sample", sampling_location="private coordinates",
                            laboratory="Laboratory", report_id="report-123", method="lab method",
                            sampled_on="2026-11-01", finding=finding, actor=extra.get("actor", "reviewer"),
                            reason="Checked report and sample identifiers")


def test_material_derived_per_section_from_verified_report_versions(model, tmp_path):
    obj = model.create("building", "operator", "Register building")
    positive, negative, unclear, visual = [
        model.section(obj, label, "operator", "Separate roof scope") for label in ("A", "B", "C", "D")
    ]
    document = tmp_path / "private-report.pdf"
    document.write_bytes(b"synthetic private report")
    yes, no, uncertain = [report(model, obj, section, document) for section in (positive, negative, unclear)]
    with pytest.raises(ValueError, match="accepted laboratory report"):
        verify(model, positive, yes, "positive")
    for item in (yes, no, uncertain):
        model.review_evidence(*item, "accepted", "reviewer", "Checked private report")
    with pytest.raises(ValueError, match="trusted"):
        verify(model, positive, yes, "positive", actor="operator")
    with pytest.raises(ValueError, match="for this section"):
        verify(model, negative, yes, "positive")
    sample = verify(model, positive, yes, "positive")
    verify(model, negative, no, "not_detected")
    verify(model, unclear, uncertain, "inconclusive")
    observation = model.evidence(obj, "drone_annotation", "frame", "operator", "2026-11-01",
                                 "operator", "Visual clue", section=visual, visual_suspicion=True)
    model.review_evidence(*observation, "accepted", "reviewer", "Visual review")
    with pytest.raises(ValueError, match="accepted laboratory report"):
        verify(model, visual, observation, "positive")
    supporting = model.evidence(obj, "field_observation", "site", "operator", "2026-11-01",
                                "operator", "Sample collection observation", section=positive)
    model.attach_sample_evidence(sample, *supporting, "operator", "Collection notes for this sample")
    assert [model.material(section) for section in (positive, negative, unclear, visual)] == [
        "laboratory_confirmed", "not_detected_in_sample", "inconclusive", "visually_suspected",
    ]
    model.identify(obj, "identified", "operator", "Confirmed inventory identity")
    model.publication(obj, "pending_review", "operator", "Prepare projection")
    model.publication(obj, "approved", "reviewer", "Approve section-level statuses", visible=True)
    statuses = {row["id"]: row["material_status"] for row in model.public_projection()["objects"][0]["sections"]}
    assert statuses[positive] == "laboratory_confirmed" and statuses[visual] == "visually_suspected"
    assert model.evidence_versions(yes[0])[0]["sha256"]
    document.write_bytes(b"changed synthetic report")
    with pytest.raises(ValueError, match="file changed"):
        model.review_evidence(*yes, "accepted", "reviewer", "Confirm updated file")
    revised = model.evidence(obj, "laboratory_report", "private document key", "Laboratory", "2026-11-02",
                             "operator", "Replace report version", section=positive, path=document, evidence_id=yes[0])
    assert revised == (yes[0], 2) and len(model.evidence_versions(yes[0])) == 2
    assert model.material(positive) == "unassessed"
    assert model.material(negative) == "not_detected_in_sample"
    assert model.public_projection() == {"objects": []}
    with closing(model.storage.connect()) as db:
        assert db.execute("""SELECT before, after FROM inventory_audit WHERE entity_id=? AND action='material_status'
                             ORDER BY sequence""", (positive,)).fetchall() == [
            ('"unassessed"', '"laboratory_confirmed"'), ('"laboratory_confirmed"', '"unassessed"'),
        ]


def test_private_submission_moderation_and_allowlisted_projection(model, tmp_path):
    obj = model.create("building", "operator", "Register building")
    model.identify(obj, "identified", "operator", "Checked identity")
    section = model.section(obj, "private: latitude=1.2345", "operator", "Locate scope")
    payload = {"role": "moderator", "material_status": "laboratory_confirmed", "token": "PRIVATE_TOKEN",
               "coordinates": [1.2345, 2.3456], "contact": "PRIVATE_CONTACT", "photo": "PRIVATE_PATH"}
    pending = model.submit("submitter", payload)
    with pytest.raises(ValueError, match="Duplicate submission"):
        model.submit("submitter", payload)
    rejected = model.submit("somebody", payload)
    model.review_submission(rejected, "in_review", "reviewer", "Inspect report")
    model.review_submission(rejected, "rejected", "reviewer", "Evidence insufficient")
    with pytest.raises(ValueError, match="trusted"):
        model.review_submission(pending, "in_review", "moderator", "Untrusted caller")
    with pytest.raises(ValueError, match="independent"):
        model.review_submission(pending, "in_review", " submitter ", "Attempt self review")
    model.publication(obj, "pending_review", "operator", "Submit for publication")
    for submission in (pending, rejected):
        with pytest.raises(ValueError, match="independent approval"):
            model.publication(obj, "approved", "reviewer", "Consider request", visible=True, submission=submission)
    assert model.public_projection() == {"objects": []}
    model.review_submission(pending, "in_review", "reviewer", "Inspect report")
    model.review_submission(pending, "needs_changes", "reviewer", "Return for correction")
    model.revise_submission(pending, "submitter", {**payload, "updated": True}, "Correct report")
    model.review_submission(pending, "in_review", "reviewer", "Review correction")
    model.review_submission(pending, "approved", "reviewer", "Accept received report")
    assert model.public_projection() == {"objects": []} and model.material(section) == "unassessed"
    with pytest.raises(ValueError, match="visibility"):
        model.publication(obj, "approved", "reviewer", "Review", submission=pending)
    model.publication(obj, "approved", "reviewer", "Approve restricted projection", visible=True, submission=pending)
    projection = model.public_projection()
    assert projection == {"objects": [{"id": obj, "object_type": "building",
                                       "sections": [{"id": section, "material_status": "unassessed"}]}]}
    assert not any(secret in json.dumps(projection) for secret in ("PRIVATE", "1.2345", "laboratory_confirmed"))
    model.abuse_report(pending, "reader", "New concern")
    model.review_submission(pending, "withdrawn", "reviewer", "Correct approved record")
    assert model.public_projection() == {"objects": []}
    model.publication(obj, "withdrawn", "reviewer", "Withdraw derivative")
    model.publication(obj, "pending_review", "operator", "Submit corrected projection")
    model.publication(obj, "approved", "reviewer", "Approve correction", visible=True)
    model.identify(obj, "disputed", "operator", "Identity questioned")
    model.identify(obj, "identified", "operator", "Rechecked identity")
    assert model.public_projection() == {"objects": []}
    with closing(model.storage.connect()) as db:
        assert db.execute("SELECT DISTINCT public_visibility FROM inventory_citizen_submissions").fetchall() == [(0,)]
        assert db.execute("SELECT COUNT(*) FROM inventory_review_decisions WHERE submission_id=?", (pending,)).fetchone() == (5,)


def test_submission_rate_limit_is_private_and_per_submitter(model):
    for index in range(10):
        model.submit("one", {"observation": index})
    with pytest.raises(ValueError, match="limit"):
        model.submit("one", {"observation": 11})
    assert model.submit("other", {"observation": 11})

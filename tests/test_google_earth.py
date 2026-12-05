from contextlib import closing
import json
import sqlite3
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from drone_mapping.annotation_workspace import WorkspaceStorage
from drone_mapping.google_earth import read_source
from drone_mapping.inventory_sources import earth_objects, import_source


def kml(*records):
    return ("<kml xmlns='http://www.opengis.net/kml/2.2'><Document><Folder><name>Survey</name>"
            + "".join(records) + "</Folder></Document></kml>").encode()


def point(id_attribute="", x="1.6", description="Field note"):
    return (f"<Placemark {id_attribute}><name>Reference</name>"
            f"<description><![CDATA[{description}]]></description>"
            f"<ExtendedData><Data name='tag'><value>unverified</value></Data></ExtendedData>"
            f"<Point><coordinates>{x},1.3,120</coordinates></Point></Placemark>")


MIXED = """<Placemark id="mixed"><name>Structures</name><MultiGeometry>
  <LineString><coordinates>1,1 2,2,0</coordinates></LineString>
  <Polygon><outerBoundaryIs><LinearRing><coordinates>3,3 4,3 4,4 3,3</coordinates>
  </LinearRing></outerBoundaryIs></Polygon>
  <MultiGeometry><Point><coordinates>5,5</coordinates></Point></MultiGeometry>
</MultiGeometry></Placemark>"""


def apply(storage, path, *, update=False):
    preview = import_source(storage, path, update=update)
    return import_source(storage, path, update=update, expect=preview["token"], operator="Survey operator")


@pytest.mark.parametrize("suffix", ["kml", "kmz"])
def test_import_original_normalized_and_invalid_records(tmp_path, suffix):
    source = tmp_path / f"source.{suffix}"
    raw = kml(point("id='pin'"), MIXED, point("id='broken'", x="invalid"))
    if suffix == "kmz":
        with ZipFile(source, "w", ZIP_DEFLATED) as archive:
            archive.writestr("doc.kml", raw)
    else:
        source.write_bytes(raw)
    storage = WorkspaceStorage(tmp_path / "private")
    preview = import_source(storage, source)
    assert [preview[key] for key in ("points", "lines", "polygons", "valid", "invalid")] == [3, 1, 1, 2, 1]
    assert preview["invalid_records"] == [{"placemark": 3, "issue": "Malformed coordinate"}]
    with closing(storage.connect()) as db:
        assert earth_objects(db) == []
    apply(storage, source)
    assert apply(storage, source)["unchanged"] == 3
    with closing(storage.connect()) as db:
        old = {obj["source_feature_id"]: obj for obj in earth_objects(db)}
        assert db.execute("SELECT original_file, operator FROM earth_sources").fetchall() == [
            (source.read_bytes(), "Survey operator"),
        ]
        assert db.execute("SELECT COUNT(*) FROM earth_object_revisions").fetchone() == (3,)
    pin = old["pin"]
    assert pin["original_geometry"]["parsed"]["coordinates"] == [1.6, 1.3, 120]
    assert pin["normalized_geometry"] == {"type": "Point", "coordinates": [1.6, 1.3]}
    assert pin["source_type"] == "google_earth" and pin["origin"] == "imported"
    assert pin["source_description"] == "Field note"
    assert "ExtendedData" in pin["metadata"]["placemark_xml"]
    assert pin["metadata"]["evidence_status"] == "UNVERIFIED_USER_ANNOTATION"
    assert old["mixed"]["normalized_geometry"]["type"] == "GeometryCollection"
    assert old["broken"]["review_status"] == "invalid" and old["broken"]["normalized_geometry"] is None
    assert "invalid,1.3" in old["broken"]["original_geometry"]["xml"][0]


@pytest.mark.parametrize("member", ["../doc.kml", "/doc.kml", "C:/doc.kml", "nested\\..\\doc.kml"])
def test_kmz_rejects_unsafe_members(tmp_path, member):
    path = tmp_path / "attack.kmz"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr(member, kml(point()))
    with pytest.raises(ValueError, match="unsafe member"):
        read_source(path)


def test_kmz_expansion_and_xml_entities_are_rejected(tmp_path):
    path = tmp_path / "attack.kmz"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("doc.kml", b" " * 500_000)
    with pytest.raises(ValueError, match="expansion"):
        read_source(path)
    xml = tmp_path / "attack.kml"
    xml.write_bytes(b"<!DOCTYPE kml [<!ENTITY example 'test'>]>" + kml(point()))
    with pytest.raises(ValueError, match="entities"):
        read_source(xml)


def test_update_conflict_and_rollback(tmp_path):
    path = tmp_path / "source.kml"
    path.write_bytes(kml(point("id='pin'"), point(x="1.7")))
    storage = WorkspaceStorage(tmp_path / "private")
    apply(storage, path)
    with closing(storage.connect()) as db:
        originals = {obj["source_feature_id"]: obj for obj in earth_objects(db)}
    path.write_bytes(kml(point(x="1.8"), point("id='pin'", x="1.9")))
    preview = import_source(storage, path)
    assert preview["requires_update"] and preview["updated"] == 2
    with pytest.raises(ValueError, match="--update"):
        import_source(storage, path, expect=preview["token"], operator="Operator")
    stale = import_source(storage, path, update=True)["token"]
    path.write_bytes(kml(point(x="1.8"), point("id='pin'", x="2")))
    with pytest.raises(ValueError, match="stale"):
        import_source(storage, path, expect=stale, operator="Operator", update=True)
    with closing(storage.connect()) as db, db:
        db.execute("""CREATE TRIGGER reject_import BEFORE INSERT ON earth_object_revisions WHEN NEW.revision=2
                      BEGIN SELECT RAISE(ABORT, 'simulated database failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        apply(storage, path, update=True)
    with closing(storage.connect()) as db, db:
        assert db.execute("SELECT COUNT(*) FROM earth_sources").fetchone() == (1,)
        db.execute("DROP TRIGGER reject_import")
    apply(storage, path, update=True)
    with closing(storage.connect()) as db:
        for obj in earth_objects(db):
            assert obj["revision"] == 2 and obj["id"] == originals[obj["source_feature_id"]]["id"]
    path.write_bytes(kml(point("id='pin'"), point("id='pin'", x="1.9")))
    with pytest.raises(ValueError, match="Duplicate explicit"):
        import_source(storage, path, update=True)


def test_cli_preview_confirmation_and_private_output(tmp_path):
    private = tmp_path / "private"
    private.mkdir()
    source = private / "example.kml"
    label = "PRIVATE LABEL"
    source.write_bytes(kml(point(description=label)))
    command = [sys.executable, "-m", "drone_mapping.inventory_sources", str(source)]
    preview = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=True)
    token = json.loads(preview.stdout)["token"]
    result = subprocess.run([*command, "--operator", "Operator", "--apply", token],
                            cwd=tmp_path, capture_output=True, text=True, check=True)
    assert label not in result.stdout + result.stderr and str(private) not in result.stdout + result.stderr
    assert (tmp_path / "outputs/annotation_workspace/annotations.sqlite3").is_file()

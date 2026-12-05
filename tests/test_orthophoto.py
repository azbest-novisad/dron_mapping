from contextlib import closing, nullcontext
from hashlib import sha256
import http.client
from io import BytesIO
import json
from math import floor
import sys
from threading import Thread
from types import SimpleNamespace

import pytest
from pyproj import Transformer

from drone_mapping import camera_gis_preview as gis
from drone_mapping.orthophoto import Orthophoto


rio = pytest.importorskip("rasterio")
Image = pytest.importorskip("PIL.Image")
np = pytest.importorskip("numpy")


def test_local_projected_tiles_align_with_building_and_hide_paths(tmp_path):
    raster_path = tmp_path / "private-source.tif"
    transform = rio.transform.from_origin(400000, 5000000, 0.25, 0.25)
    # Distinct northern and southern regions reveal tile-axis and projection errors.
    pixels = np.zeros((3, 720, 1200), dtype="uint8")
    pixels[0, :360] = 240
    pixels[2, 360:] = 240
    with rio.open(raster_path, "w", driver="GTiff", count=3, width=1200, height=720,
                  crs="EPSG:32634", transform=transform, dtype="uint8", tiled=True) as dataset:
        dataset.write(pixels)
    ring = [[400050, 4999960], [400060, 4999960], [400060, 4999950], [400050, 4999960]]
    feature_id = "way/101"
    layer_path = tmp_path / "private-buildings.geojson"
    layer_path.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "id": feature_id, "geometry": {"type": "Polygon", "coordinates": [ring]}},
    ]}), encoding="utf-8")
    objects = gis.load_objects(layer_path, "EPSG:32634")
    assert objects[0]["feature_id"] == feature_id
    assert objects[0]["id"] == sha256(json.dumps([layer_path.name, feature_id]).encode()).hexdigest()
    orthophoto = Orthophoto(raster_path)
    west, south, east, north = orthophoto.metadata["bounds"]
    level = len(orthophoto.levels) - 1
    width, height = (orthophoto.levels[level][key] for key in ("width", "height"))
    preview = {"objects": objects, "points": [{"latitude": None}], "warnings": []}
    with gis.create_server(preview, 0, basemap=orthophoto) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with closing(http.client.HTTPConnection(*server.server_address, timeout=10)) as client:
                def get(path, headers=None):
                    client.request("GET", path, headers=headers or {})
                    response = client.getresponse()
                    return response.status, response.read()

                def raster_pixel(lon, lat):
                    x = floor((lon - west) / (east - west) * width)
                    y = floor((north - lat) / (north - south) * height)
                    status, body = get(f"/basemap/{level}/{x // 256}/{y // 256}.png")
                    assert status == 200
                    tile = Image.open(BytesIO(body))
                    assert tile.width <= 256 and tile.height <= 256
                    return tile.getpixel((x % 256, y % 256))

                assert raster_pixel(*objects[0]["polygons"][0][0][0]) == (240, 0, 0, 255)
                to_map = Transformer.from_crs("EPSG:32634", "OGC:CRS84", always_xy=True)
                assert raster_pixel(*to_map.transform(400050, 4999850)) == (0, 0, 240, 255)
                overview = Image.open(BytesIO(get("/basemap/0/0/0.png")[1]))
                assert max(overview.size) <= 256
                status, page = get("/")
                assert status == 200
                assert raster_path.name.encode() not in page and layer_path.name.encode() not in page
                for path in ("/basemap", "/basemap/99/0/0.png", "/basemap/0/3/0.png",
                             "/basemap/0/-1/0.png", "/basemap/../private-source.tif",
                             "/basemap/%2e%2e/private-source.tif", "/private-source.tif",
                             "/private-buildings.geojson", "/basemap/0/0/0.png?path=private-source.tif"):
                    assert get(path)[0] == 404
                assert get("/basemap/0/0/0.png", {"Host": "example.test"})[0] == 403
                assert get("/basemap/0/0/0.png", {"Sec-Fetch-Site": "cross-site"})[0] == 403
        finally:
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize("extension", ["png", "jpg"])
def test_world_file_and_explicit_bounds_agree(tmp_path, extension):
    image = tmp_path / f"map.{extension}"
    Image.new("RGB", (40, 30), (35, 80, 100)).save(image)
    world = tmp_path / "map.wld"
    world.write_text("0.001\n0\n0\n-0.001\n20.0005\n44.9995\n")
    with pytest.warns(rio.errors.NotGeoreferencedWarning):
        from_world = Orthophoto(image, world_file=world, crs="EPSG:4326")
    with pytest.warns(rio.errors.NotGeoreferencedWarning):
        explicit = Orthophoto(image, bounds=[20, 44.97, 20.04, 45], crs="OGC:CRS84")
    assert from_world.metadata["bounds"] == pytest.approx(explicit.metadata["bounds"])
    assert from_world.metadata["bounds"] == pytest.approx([20, 44.97, 20.04, 45])
    for orthophoto in (from_world, explicit):
        with pytest.warns(rio.errors.NotGeoreferencedWarning):
            tile = Image.open(BytesIO(orthophoto.tile(0, 0, 0)))
        assert tile.size == (40, 30)
        assert tile.getpixel((20, 15)) == pytest.approx((35, 80, 100, 255), abs=2)
    with pytest.raises(ValueError, match="requires --basemap-crs"):
        Orthophoto(image, world_file=world)
    with pytest.raises(ValueError, match="Expected geographic basemap bounds"):
        Orthophoto(image, bounds=[170, 44, -170, 45], crs="EPSG:4326")
    world.write_text("0\n0\n0\n0\n20\n45\n")
    with pytest.raises(ValueError, match="valid affine"):
        Orthophoto(image, world_file=world, crs="OGC:CRS84")
    with pytest.raises(ValueError, match="Unknown basemap CRS"):
        Orthophoto(image, world_file=world, crs="EPSG:999999")


def test_geotiff_requires_embedded_crs_and_rejects_wrong_driver(tmp_path):
    raster = tmp_path / "no-crs.tif"
    with rio.open(raster, "w", driver="GTiff", count=1, width=8, height=8, dtype="uint8",
                  transform=rio.transform.from_origin(20, 45, 0.01, 0.01)):
        pass
    with pytest.raises(ValueError, match="known geographic or projected CRS"):
        Orthophoto(raster)
    disguised = tmp_path / "not-a-tiff.tif"
    disguised.write_text('<VRTDataset rasterXSize="8" rasterYSize="8" />', encoding="utf-8")
    with pytest.raises(ValueError, match="local orthophoto"):
        Orthophoto(disguised)


def test_cli_accepts_embedded_geotiff_georeference(tmp_path, monkeypatch, capsys):
    raster = tmp_path / "ortho.tif"
    with rio.open(raster, "w", driver="GTiff", count=1, width=8, height=8, dtype="uint8",
                  crs="EPSG:4326", transform=rio.transform.from_origin(20, 45, 0.01, 0.01)):
        pass
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"schema_version":1,"frames":[{"requested_seek_seconds":0}]}')
    seen = []

    def open_test_server(preview, port, video, *, basemap):
        seen.append(basemap.metadata["bounds"])
        return nullcontext(SimpleNamespace(server_port=8766, serve_forever=lambda: None))

    monkeypatch.setattr(gis, "create_server", open_test_server)
    args = ["camera_gis_preview", "--manifest", str(manifest)]
    monkeypatch.setattr(sys, "argv", [*args, "--basemap", str(raster)])
    gis.main()
    assert seen[0] == pytest.approx([20, 44.92, 20.08, 45])
    monkeypatch.setattr(sys, "argv", [*args, "--basemap-crs", "EPSG:4326"])
    with pytest.raises(SystemExit) as parser_error:
        gis.main()
    assert parser_error.value.code == 2
    assert "Raster georeference options require --basemap" in capsys.readouterr().err

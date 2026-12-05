"""Serve fixed-size, raster-relative tiles from a local georeferenced image."""
from collections import OrderedDict
from contextlib import contextmanager
from io import BytesIO
from math import ceil, isfinite
from pathlib import Path
from threading import Lock

from pyproj import CRS
from pyproj.exceptions import CRSError


TILE_SIZE = 256
DRIVERS = {".tif": "GTiff", ".tiff": "GTiff", ".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}


def geographic_bounds(bounds):
    west, south, east, north = bounds
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90 and east - west < 180):
        raise ValueError("Expected geographic basemap bounds WEST SOUTH EAST NORTH without antimeridian crossing")
    return list(bounds)


class Orthophoto:
    def __init__(self, path: Path, *, bounds=None, crs=None, world_file: Path | None = None):
        try:
            import rasterio
            import rasterio.vrt
            import rasterio.warp
            from PIL import Image, ImageChops
        except ImportError:
            raise ValueError("Install the orthophoto extra to use --basemap") from None
        self.rasterio = rasterio
        self.image = Image
        self.image_chops = ImageChops
        self.path = path.resolve(strict=True)
        self.driver = DRIVERS.get(path.suffix.lower())
        if not self.driver or not self.path.is_file():
            raise ValueError("Expected a local GeoTIFF, PNG or JPEG")
        if self.driver == "GTiff":
            if any(value is not None for value in (bounds, crs, world_file)):
                raise ValueError("GeoTIFF must supply its own affine georeference and CRS")
        elif crs is None or (bounds is None) == (world_file is None):
            raise ValueError("PNG/JPEG requires --basemap-crs and either --basemap-bounds or --basemap-world-file")
        with self.open_source() as src:
            if src.driver != self.driver or src.count not in (1, 2, 3, 4) or set(src.dtypes) != {"uint8"}:
                raise ValueError("Expected an 8-bit grayscale, indexed, RGB or RGBA image")
            try:
                reference = CRS.from_user_input(crs or src.crs) if crs or src.crs else None
            except CRSError as exc:
                raise ValueError(f"Unknown basemap CRS: {exc}") from None
            if reference is None or not (reference.is_geographic or reference.is_projected):
                raise ValueError("Basemap requires a known geographic or projected CRS")
            affine = src.transform
            if bounds is not None:
                if not reference.equals(CRS.from_epsg(4326), ignore_axis_order=True):
                    raise ValueError("Explicit basemap bounds require OGC:CRS84 or EPSG:4326")
                affine = rasterio.transform.from_bounds(*geographic_bounds(bounds), src.width, src.height)
            if world_file is not None:
                if not world_file.is_file():
                    raise ValueError("Expected a local world file")
                with world_file.open("rb") as stream:
                    raw = stream.read(1025)
                if len(raw) > 1024:
                    raise ValueError("World file must contain six numeric lines")
                try:
                    a, d, b, e, c, f = map(float, raw.decode("utf-8-sig").splitlines())
                except ValueError:
                    raise ValueError("World file must contain six numeric lines") from None
                affine = rasterio.Affine(a, b, c - (a + b) / 2, d, e, f - (d + e) / 2)
            if (not all(map(isfinite, affine[:6])) or not isfinite(affine.determinant)
                    or affine.determinant == 0 or (self.driver == "GTiff" and affine.is_identity)):
                raise ValueError("Expected a valid affine georeference")
            self.options = {"src_crs": reference.to_wkt(), "src_transform": affine}
            colors = [item.name for item in src.colorinterp]
            alpha = colors.index("alpha") + 1 if "alpha" in colors else None
            self.bands = tuple(colors.index(color) + 1 for color in ("red", "green", "blue")
                               if color in colors)
            if not self.bands:
                self.bands = (1,)
            if len(self.bands) == 2 or (len(self.bands) == 1 and colors[0] not in {"gray", "palette"}):
                raise ValueError("Expected grayscale, indexed or RGB orthophoto color bands")
            self.palette = src.colormap(1) if colors[0] == "palette" else None
            self.resampling = rasterio.enums.Resampling.nearest if self.palette else rasterio.enums.Resampling.bilinear
            self.alpha = alpha or src.count + 1
            self.options.update(crs="EPSG:4326", add_alpha=alpha is None,
                                resampling=self.resampling, warp_mem_limit=32)
            xs, ys = rasterio.transform.xy(affine, [0, 0, src.height, src.height],
                                          [0, src.width, 0, src.width], offset="ul")
            source_bounds = min(xs), min(ys), max(xs), max(ys)
            width, height = src.width, src.height
            self.source_size = (width, height)
            self.source_to_pixel = ~affine
            if reference.equals(CRS.from_epsg(4326), ignore_axis_order=True):
                extent = geographic_bounds(source_bounds)
            else:
                destination, width, height = rasterio.warp.calculate_default_transform(
                    self.options["src_crs"], self.options["crs"], width, height, *source_bounds,
                )
                extent = geographic_bounds(rasterio.transform.array_bounds(height, width, destination))
            if width <= 0 or height <= 0:
                raise ValueError("Basemap has no usable geographic extent")
        dimensions = [(width, height)]
        while max(dimensions[-1]) > TILE_SIZE:
            w, h = dimensions[-1]
            dimensions.append(((w + 1) // 2, (h + 1) // 2))
        self.levels = [dict(width=w, height=h) for w, h in reversed(dimensions)]
        self.metadata = {"bounds": extent, "crs": "OGC:CRS84", "source_crs": reference.to_string(),
                         "tile_size": TILE_SIZE, "levels": self.levels}
        self.cache = OrderedDict()
        self.lock = Lock()

    @contextmanager
    def open_source(self):
        rio = self.rasterio
        options = {"GEOREF_SOURCES": "INTERNAL"} if self.driver == "GTiff" else {}
        try:
            with rio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED=False,
                         GDAL_CACHEMAX=32 * 1024 * 1024, PROJ_NETWORK="OFF"):
                with rio.open(self.path, driver=self.driver, **options) as source:
                    yield source
        except (rio.errors.RasterioError, rio.errors.RasterioIOError) as exc:
            raise ValueError(f"Could not read or reproject local orthophoto: {exc}") from None

    def tile(self, level, column, row):
        if not 0 <= level < len(self.levels):
            return None
        dimension = self.levels[level]
        width, height = dimension["width"], dimension["height"]
        x, y = column * TILE_SIZE, row * TILE_SIZE
        if not (0 <= x < width and 0 <= y < height):
            return None
        key = level, column, row
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            tile_width, tile_height = min(TILE_SIZE, width - x), min(TILE_SIZE, height - y)
            rio = self.rasterio
            transform = rio.transform.from_bounds(*self.metadata["bounds"], width, height)
            window = rio.windows.Window(x, y, tile_width, tile_height)
            with self.open_source() as source:
                with rio.vrt.WarpedVRT(source, **self.options, transform=transform,
                                       width=width, height=height) as warped:
                    bands = warped.read((*self.bands, self.alpha), window=window)
            size = (tile_width, tile_height)
            channels = [self.image.frombytes("L", size, band.tobytes()) for band in bands]
            alpha = channels.pop()
            if self.palette:
                indexed = channels[0].convert("P")
                palette = [self.palette.get(i, (0, 0, 0, 0)) for i in range(256)]
                indexed.putpalette([channel for color in palette for channel in color[:3]])
                image = indexed.convert("RGB")
                # Preserve palette transparency in addition to the warp coverage mask.
                alpha = self.image_chops.multiply(alpha, channels[0].point([color[3] for color in palette]))
            else:
                image = self.image.merge("RGB", channels) if len(channels) == 3 else channels[0]
            image.putalpha(alpha)
            buffer = BytesIO()
            image.save(buffer, format="PNG", compress_level=3)
            content = buffer.getvalue()
            self.cache[key] = content
            if len(self.cache) > 64:
                self.cache.popitem(last=False)
            return content

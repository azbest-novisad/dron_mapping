"""Read bounded, local Google Earth documents without fetching linked resources."""
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path, PurePosixPath
from stat import S_ISLNK
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
import xml.etree.ElementTree as ET
import zlib

from shapely import normalize
from shapely.errors import GEOSException
from shapely.geometry import mapping, shape


MAX_SOURCE = 32 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
NS = "{http://www.opengis.net/kml/2.2}"
KINDS = {"Point", "LineString", "Polygon", "MultiGeometry"}
CRS = "OGC:CRS84"


class NoDTD(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.nodes = 0

    def doctype(self, name, public_id, system_id):
        raise ValueError("KML document types and XML entities are prohibited")

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        if self.depth > 96 or self.nodes > 250000:
            raise ValueError("KML exceeds XML complexity limits")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


class GeometryIssue(ValueError):
    pass


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(value):
    return sha256(canonical_json(value).encode()).hexdigest()


def documents(raw, suffix):
    if suffix == ".kml":
        yield "", raw
        return
    try:
        with ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) > 256 or sum(item.file_size for item in members) > MAX_EXPANDED:
                raise ValueError("KMZ exceeds archive expansion limits")
            names = set()
            for item in members:
                name = item.orig_filename
                path = PurePosixPath(name)
                if (not path.parts or path.is_absolute() or ".." in path.parts or
                        any(char in name for char in ("\\", ":", "\0")) or S_ISLNK(item.external_attr >> 16) or
                        item.flag_bits & 1 or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
                    raise ValueError("KMZ contains an unsafe member")
                key = path.as_posix().casefold()
                if key in names:
                    raise ValueError("KMZ contains duplicate member names")
                names.add(key)
                if item.file_size > MAX_SOURCE or item.file_size > 200 * max(item.compress_size, 1) + 65536:
                    raise ValueError("KMZ exceeds member expansion limits")
            kml = [item for item in members if not item.is_dir() and item.filename.lower().endswith(".kml")]
            if not kml:
                raise ValueError("KMZ has no local KML document")
            for item in sorted(kml, key=lambda member: member.filename):
                with archive.open(item) as stream:
                    data = stream.read(MAX_SOURCE + 1)
                if len(data) != item.file_size or len(data) > MAX_SOURCE:
                    raise ValueError("KMZ member size is invalid")
                yield ("" if len(kml) == 1 else PurePosixPath(item.filename).as_posix()), data
    except (BadZipFile, RuntimeError, EOFError, zlib.error):
        raise ValueError("Invalid or unsupported KMZ archive") from None


def read_source(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".kml", ".kmz") or not path.is_file():
        raise ValueError("Expected a local KML or KMZ file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_SOURCE + 1)
    return raw, parse_source(raw, suffix)


def parse_source(raw, suffix):
    if suffix not in (".kml", ".kmz"):
        raise ValueError("Expected a local KML or KMZ file")
    if len(raw) > MAX_SOURCE:
        raise ValueError("Source exceeds 32 MiB")
    records = []
    for member, data in documents(raw, suffix):
        try:
            root = ET.fromstring(data, parser=ET.XMLParser(target=NoDTD()))
        except (ET.ParseError, LookupError, RecursionError):
            raise ValueError("Invalid KML XML") from None
        if root.tag != NS + "kml":
            raise ValueError("Expected a KML 2.2 document")
        records.extend(placemarks(root, member, len(records)))
        if len(records) > 10000:
            raise ValueError("Source exceeds 10,000 Placemarks")
    if not records:
        raise ValueError("Source contains no local Placemarks")
    return records


def coordinates(node):
    text = node.findtext(NS + "coordinates") or ""
    result = []
    for token in text.split():
        try:
            point = [float(value) for value in token.split(",")]
        except ValueError:
            raise GeometryIssue("Malformed coordinate") from None
        if (len(point) not in (2, 3) or not all(map(isfinite, point)) or
                not -180 <= point[0] <= 180 or not -90 <= point[1] <= 90):
            raise GeometryIssue("Coordinate is outside the supported KML range")
        result.append(point)
    if not result:
        raise GeometryIssue("Missing coordinates")
    return result


def geometry(node, depth=0):
    kind = node.tag.removeprefix(NS)
    if depth > 32:
        raise GeometryIssue("Geometry nesting limit exceeded")
    if kind == "MultiGeometry":
        children = list(node)
        if not children or any(child.tag.removeprefix(NS) not in KINDS for child in children):
            raise GeometryIssue("MultiGeometry has missing or unsupported components")
        return {"type": "GeometryCollection", "geometries": [geometry(child, depth + 1) for child in children]}
    if kind == "Polygon":
        nodes = node.findall(NS + "outerBoundaryIs/" + NS + "LinearRing")
        if len(nodes) != 1:
            raise GeometryIssue("Polygon requires one exterior ring")
        nodes += node.findall(NS + "innerBoundaryIs/" + NS + "LinearRing")
        points = [coordinates(ring) for ring in nodes]
        if any(len(ring) < 4 or ring[0] != ring[-1] for ring in points):
            raise GeometryIssue("Polygon rings must close and contain at least four coordinates")
    elif kind in {"Point", "LineString"}:
        points = coordinates(node)
        if kind == "Point":
            if len(points) != 1:
                raise GeometryIssue("Point must contain one coordinate")
            points = points[0]
        elif len(points) < 2:
            raise GeometryIssue("LineString requires at least two coordinates")
    else:
        raise GeometryIssue("Unsupported geometry")
    return {"type": kind, "coordinates": points}


def two_dimensions(geom):
    kind = geom["type"]
    if kind == "GeometryCollection":
        return {"type": kind, "geometries": [two_dimensions(item) for item in geom["geometries"]]}
    points = geom["coordinates"]
    if kind == "Point":
        points = points[:2]
    elif kind == "LineString":
        points = [point[:2] for point in points]
    else:
        points = [[point[:2] for point in ring] for ring in points]
    return {"type": kind, "coordinates": points}


def placemarks(root, member, offset):
    stack = [(root, (), 0)]
    while stack:
        node, folders, depth = stack.pop()
        if depth > 64:
            raise ValueError("KML folder nesting limit exceeded")
        if node.tag != NS + "Placemark":
            if node.tag in (NS + "Document", NS + "Folder"):
                folders = (*folders, node.findtext(NS + "name") or "")
            stack.extend((child, folders, depth + 1) for child in reversed(list(node))
                         if child.tag in (NS + "Document", NS + "Folder", NS + "Placemark"))
            continue
        offset += 1
        if offset > 10000:
            raise ValueError("Source exceeds 10,000 Placemarks")
        nodes = [child for child in node if child.tag.removeprefix(NS) in KINDS]
        kind = nodes[0].tag.removeprefix(NS) if len(nodes) == 1 else None
        original = normalized = issue = None
        counts = Counter(child.tag.removeprefix(NS) for item in nodes for child in item.iter()
                         if child.tag in (NS + "Point", NS + "LineString", NS + "Polygon"))
        try:
            if len(nodes) != 1:
                raise GeometryIssue("Placemark requires one supported geometry")
            original = geometry(nodes[0])
            obj = shape(two_dimensions(original))
            if obj.is_empty or not obj.is_valid:
                raise GeometryIssue("Geometry is empty or topologically invalid")
            normalized = mapping(normalize(obj))
        except GeometryIssue as exc:
            issue = str(exc)
        except (ValueError, TypeError, GEOSException):
            issue = "Malformed geometry"
        yield {
            "source_feature_id": node.get("id"), "source_name": node.findtext(NS + "name") or "",
            "source_description": node.findtext(NS + "description") or "",
            "geometry_type": kind or "unsupported",
            "original_geometry": {"parsed": original, "xml": [ET.tostring(item, encoding="unicode") for item in nodes]},
            "normalized_geometry": normalized, "crs": CRS, "review_status": "unreviewed" if normalized else "invalid",
            "metadata": {"member": member, "folders": folders, "placemark_index": offset,
                         "attributes": node.attrib, "geometry_issue": issue, "geometry_counts": dict(counts),
                         "placemark_xml": ET.tostring(node, encoding="unicode"),
                         "evidence_status": "UNVERIFIED_USER_ANNOTATION"},
        }

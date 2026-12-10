from __future__ import annotations

import json
import logging
import tempfile
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import osmnx as ox
import pyogrio

PLACE = "Dakahlia Governorate, Egypt"
SOURCE_URL = "https://download.geofabrik.de/africa/egypt/egypt-latest-free.gpkg.zip"
OUT = Path("output")
GPKG = OUT / "dakahlia_offline.gpkg"
REPORT = OUT / "quality_report.json"
CRS = "EPSG:4326"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dakahlia-maps")


def normalize(frame: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if frame.crs is None:
        frame = frame.set_crs(CRS)
    else:
        frame = frame.to_crs(CRS)
    frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty].copy()
    return frame


def download_source(destination: Path) -> Path:
    archive = destination / "egypt-latest-free.gpkg.zip"
    log.info("Downloading the prepared Egypt GeoPackage from Geofabrik.")
    request = urllib.request.Request(
        SOURCE_URL,
        headers={"User-Agent": "Dakahlia-Offline-Maps/1.0"}
    )
    with urllib.request.urlopen(request, timeout=90) as response, archive.open("wb") as output:
        total = response.headers.get("Content-Length")
        downloaded = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            output.write(chunk)
            downloaded += len(chunk)
            if total:
                log.info("Downloaded %.1f / %.1f MB", downloaded / 1048576, int(total) / 1048576)

    log.info("Download complete: %.1f MB", archive.stat().st_size / 1048576)
    with zipfile.ZipFile(archive) as zipped:
        gpkg_names = [n for n in zipped.namelist() if n.lower().endswith(".gpkg")]
        if not gpkg_names:
            raise RuntimeError("ملف Geofabrik المضغوط لا يحتوي على GeoPackage.")
        # Extract only the database, not any accompanying documentation.
        selected = max(gpkg_names, key=lambda n: zipped.getinfo(n).file_size)
        target = destination / Path(selected).name
        with zipped.open(selected) as source, target.open("wb") as output:
            while chunk := source.read(1024 * 1024):
                output.write(chunk)
    return target


def find_layer(layers, keyword: str) -> str:
    names = [str(row[0]) for row in layers]
    matches = [name for name in names if keyword in name.lower()]
    if not matches:
        raise RuntimeError(
            f"لم يتم العثور على طبقة {keyword} في ملف Geofabrik. "
            f"الطبقات المتاحة: {', '.join(names)}"
        )
    # Prefer the expected free Geofabrik layer name.
    matches.sort(key=lambda name: (("free" not in name.lower()), len(name)))
    return matches[0]


def read_and_clip(source: Path, layer: str, boundary: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    minx, miny, maxx, maxy = boundary.total_bounds
    log.info("Reading layer '%s' inside Dakahlia bounding box.", layer)
    frame = gpd.read_file(
        source,
        layer=layer,
        bbox=(minx, miny, maxx, maxy),
        engine="pyogrio"
    )
    frame = normalize(frame)
    if frame.empty:
        return frame
    clipped = gpd.clip(frame, boundary.geometry.union_all())
    return normalize(clipped)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    ox.settings.use_cache = True
    ox.settings.requests_timeout = 90

    log.info("Finding the administrative boundary: %s", PLACE)
    boundary = normalize(ox.geocode_to_gdf(PLACE))
    if boundary.empty:
        raise RuntimeError("لم يتم العثور على الحد الإداري المطلوب.")
    polygon = boundary.geometry.union_all()
    boundary = gpd.GeoDataFrame(
        {"name": ["Dakahlia Governorate"], "source": ["OpenStreetMap / Nominatim"]},
        geometry=[polygon],
        crs=CRS
    )

    with tempfile.TemporaryDirectory(prefix="dakahlia-source-") as temp:
        source = download_source(Path(temp))
        layers = pyogrio.list_layers(source)
        roads_layer = find_layer(layers, "roads")
        buildings_layer = find_layer(layers, "buildings")
        roads = read_and_clip(source, roads_layer, boundary)
        buildings = read_and_clip(source, buildings_layer, boundary)

    if roads.empty:
        raise RuntimeError("طبقة الطرق فارغة بعد قصها على حدود الدقهلية.")
    if buildings.empty:
        raise RuntimeError("طبقة المباني فارغة بعد قصها على حدود الدقهلية.")

    if GPKG.exists():
        GPKG.unlink()
    boundary.to_file(GPKG, layer="boundary", driver="GPKG", engine="pyogrio")
    roads.to_file(GPKG, layer="roads", driver="GPKG", engine="pyogrio")
    buildings.to_file(GPKG, layer="buildings", driver="GPKG", engine="pyogrio")

    report = {
        "project": "Dakahlia Offline Maps",
        "boundary_query": PLACE,
        "source": "Geofabrik Egypt free GeoPackage (OpenStreetMap)",
        "source_url": SOURCE_URL,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "crs": CRS,
        "output": GPKG.name,
        "source_layers": {"roads": roads_layer, "buildings": buildings_layer},
        "layers": {
            "boundary": {"features": int(len(boundary))},
            "roads": {"features": int(len(roads))},
            "buildings": {"features": int(len(buildings))}
        },
        "warnings": [
            "OpenStreetMap coverage may be incomplete or outdated.",
            "Feature counts are not a completeness percentage.",
            "Review the administrative boundary before operational use.",
            "This is not an official cadastral or property-boundary dataset."
        ]
    }
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("Created %s and %s", GPKG, REPORT)
    log.info("Features: boundary=%d roads=%d buildings=%d",
             len(boundary), len(roads), len(buildings))


if __name__ == "__main__":
    main()

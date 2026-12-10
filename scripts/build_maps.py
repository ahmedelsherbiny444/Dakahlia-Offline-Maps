from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import osmnx as ox

PLACE = "Dakahlia Governorate, Egypt"
OUT = Path("output")
GPKG = OUT / "dakahlia_offline.gpkg"
REPORT = OUT / "quality_report.json"
CRS = "EPSG:4326"

# Public Overpass instances. If one is busy, try the next one.
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api",
    "https://overpass.kumi.systems/api",
    "https://overpass.nchc.org.tw/api",
]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dakahlia-maps")


def normalize(frame: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if frame.crs is None:
        frame = frame.set_crs(CRS)
    else:
        frame = frame.to_crs(CRS)
    frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty].copy()
    for col in frame.columns:
        if col != frame.geometry.name and frame[col].dtype == "object":
            frame[col] = frame[col].map(
                lambda v: json.dumps(v, ensure_ascii=False)
                if isinstance(v, (list, dict)) else v
            )
    return frame


def download_features(polygon, tags: dict, label: str) -> gpd.GeoDataFrame:
    failures = []
    for endpoint in OVERPASS_ENDPOINTS:
        ox.settings.overpass_url = endpoint
        for attempt in range(1, 4):
            try:
                log.info(
                    "Downloading %s from %s (attempt %d/3)",
                    label, endpoint, attempt
                )
                result = ox.features_from_polygon(polygon, tags=tags)
                log.info("Downloaded %d %s features", len(result), label)
                return normalize(result)
            except Exception as exc:
                failures.append(f"{endpoint} attempt {attempt}: {exc}")
                wait = 10 * (2 ** (attempt - 1))
                log.warning(
                    "%s failed on %s: %s. Waiting %d seconds before retry.",
                    label, endpoint, exc, wait
                )
                if attempt < 3:
                    time.sleep(wait)
    details = "\\n".join(failures[-6:])
    raise RuntimeError(
        f"تعذر تنزيل طبقة {label} من جميع خوادم Overpass المتاحة.\\n{details}"
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    ox.settings.use_cache = True
    ox.settings.log_console = True
    ox.settings.requests_timeout = 240

    log.info("Finding administrative boundary: %s", PLACE)
    boundary = normalize(ox.geocode_to_gdf(PLACE))
    if boundary.empty:
        raise RuntimeError("لم يتم العثور على الحد الإداري المطلوب.")
    polygon = boundary.geometry.union_all()

    roads = download_features(polygon, {"highway": True}, "roads")
    buildings = download_features(polygon, {"building": True}, "buildings")

    if GPKG.exists():
        GPKG.unlink()
    boundary.to_file(GPKG, layer="boundary", driver="GPKG")
    if not roads.empty:
        roads.to_file(GPKG, layer="roads", driver="GPKG")
    if not buildings.empty:
        buildings.to_file(GPKG, layer="buildings", driver="GPKG")

    report = {
        "project": "Dakahlia Offline Maps",
        "place_query": PLACE,
        "source": "OpenStreetMap via OSMnx (Nominatim/Overpass)",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "crs": CRS,
        "output": GPKG.name,
        "layers": {
            "boundary": {"features": int(len(boundary))},
            "roads": {"features": int(len(roads))},
            "buildings": {"features": int(len(buildings))},
        },
        "warnings": [
            "OSM coverage may be incomplete or outdated.",
            "Feature counts are not a completeness percentage.",
            "Review the administrative boundary before operational use.",
            "This is not an official cadastral or property-boundary dataset.",
        ],
    }
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("Created %s and %s", GPKG, REPORT)
    log.info("Features: boundary=%d roads=%d buildings=%d",
             len(boundary), len(roads), len(buildings))


if __name__ == "__main__":
    main()

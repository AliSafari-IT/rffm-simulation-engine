"""Download the public data of the pilot: ground, land cover and gauge records.

python fetch.py data
"""

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import rasterio
from rasterio.warp import Resampling, reproject
from rasterio.windows import from_bounds

EPSG = 26915
WEST, SOUTH, EAST, NORTH = 354600, 3995000, 363600, 4001500
CELL = 2  # m, for the ground; the maps have 1 m

DEM = "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1m/Projects/"
# The first one counts. It was flown in March 2018, before the flood, and covers all but the
# Arkansas end of the stretch. The others are from 2015.
PROJECTS = {
    "OK_3County_2017": ["x35y400", "x35y401", "x36y400", "x36y401"],
    "AR_R6_WashingtonCO_2015": ["x36y400"],
    "AR_BentonCoBAA_2015": ["x36y400", "x36y401"],
}
COVER = (
    "https://esa-worldcover.s3.amazonaws.com/v200/2021/map/"
    "ESA_WorldCover_10m_2021_v200_N36W096_Map.tif"
)
USGS = "https://api.waterdata.usgs.gov/ogcapi/v0/collections/continuous/items?"
GAUGES = {"siloam": "07195430", "frances": "07195495", "watts": "07195500"}
# Start and end of the simulation in UTC. The first day fills the river and is not judged.
FLOODS = {
    "2022-05": (datetime(2022, 5, 4), datetime(2022, 5, 7, 12)),
    "2025-04": (datetime(2025, 4, 4), datetime(2025, 4, 7, 12)),
}


def ground() -> np.ndarray:
    result = np.full(((NORTH - SOUTH) // CELL, (EAST - WEST) // CELL), np.nan, "f4")
    for project, tiles in PROJECTS.items():
        for tile in tiles:
            name = f"{project}/TIFF/USGS_one_meter_{tile}_{project}.tif"
            with rasterio.open("/vsicurl/" + DEM + name) as source:
                assert source.crs.to_epsg() == EPSG
                box = source.bounds
                west, east = max(int(box.left) + 1, WEST), min(int(box.right) - 1, EAST)
                south, north = max(int(box.bottom) + 1, SOUTH), min(int(box.top) - 1, NORTH)
                west, east, south, north = (v // CELL * CELL for v in (west, east, south, north))
                values = source.read(
                    1,
                    window=from_bounds(west, south, east, north, source.transform),
                    out_shape=((north - south) // CELL, (east - west) // CELL),
                    boundless=True,
                    fill_value=source.nodata,
                )
            values[values == source.nodata] = np.nan
            top, left = (NORTH - north) // CELL, (west - WEST) // CELL
            part = result[top : top + values.shape[0], left : left + values.shape[1]]
            part[:] = np.where(np.isnan(part), values, part)
    if np.isnan(result).any():
        raise SystemExit("The elevation maps leave holes.")
    return result


def land_cover(shape: tuple[int, int]) -> np.ndarray:
    result = np.zeros(shape, "u1")
    with rasterio.open("/vsicurl/" + COVER) as source:
        window = from_bounds(-94.70, 36.05, -94.45, 36.20, source.transform)
        reproject(
            source.read(1, window=window),
            result,
            src_transform=source.window_transform(window),
            src_crs=source.crs,
            dst_transform=rasterio.transform.from_origin(WEST, NORTH, CELL, CELL),
            dst_crs=f"EPSG:{EPSG}",
            resampling=Resampling.nearest,
        )
    return result


def record(site: str, parameter: str, flood: str) -> list:
    """Times in UTC, and values in the feet of USGS, from 2 days before to 2 days after."""
    start, stop = FLOODS[flood]
    days = timedelta(days=2)
    query = {
        "f": "json",
        "monitoring_location_id": f"USGS-{site}",
        "parameter_code": parameter,
        "time": f"{start - days:%Y-%m-%dT%H:%M:%SZ}/{stop + days:%Y-%m-%dT%H:%M:%SZ}",
        "limit": 10000,
    }
    with urllib.request.urlopen(USGS + urllib.parse.urlencode(query), timeout=60) as answer:
        rows = [item["properties"] for item in json.load(answer)["features"]]
    return sorted([row["time"], float(row["value"])] for row in rows if row["value"])


def main() -> None:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    os.environ["GDAL_DISABLE_READDIR_ON_OPEN"] = "EMPTY_DIR"
    elevation = ground()
    np.save(folder / "ground.npy", elevation)
    np.save(folder / "cover.npy", land_cover(elevation.shape))
    records = {
        flood: {
            name: {
                "flow_ft3s": record(site, "00060", flood),
                "stage_ft": record(site, "00065", flood),
            }
            for name, site in GAUGES.items()
        }
        for flood in FLOODS
    }
    (folder / "gauges.json").write_text(json.dumps(records))


if __name__ == "__main__":
    main()

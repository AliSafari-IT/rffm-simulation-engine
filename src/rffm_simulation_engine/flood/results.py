"""Reads the output of SFINCS, and makes the flood map that the website shows.

Needs the extra "sfincs": numpy, netCDF4 and pyproj. Nothing else imports this module at the start,
so that the runner works without them.
"""

import base64
import csv
import json
import math
import struct
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from netCDF4 import Dataset, chartostring
from pyproj import Transformer

STEP = 0.05  # m of depth per grey value; 255 stands for 12.75 m and more
LOWEST = 0.1  # m, thinner water is left out of the map and of the flooded area
MAX_PIXELS = 2000  # along the longer side of the picture
MERCATOR = "EPSG:3857"


class Results:
    """A finished run. Arrays of the grid have the southern row first, as in SFINCS."""

    def __init__(self, folder: Path, settings: dict[str, str], start: datetime) -> None:
        def number(key: str, default: float = 0) -> float:
            return float(settings.get(key, default))

        self.settings = settings
        self.crs = f"EPSG:{int(number('epsg'))}"
        self.size = number("dx"), number("dy")
        self.corner = number("x0"), number("y0")
        self.angle = math.radians(number("rotation"))
        with Dataset(folder / "sfincs_map.nc") as file:
            self.depth = _highest(file["hmax"])
            self.velocity = _highest(file["vmax"]) if "vmax" in file.variables else None
            self.level = _highest(file["zsmax"])
        self.depth[~np.isfinite(self.depth)] = 0
        self.gauges: list[str] = []
        self.sections: list[str] = []
        history = folder / "sfincs_his.nc"
        if not history.is_file():
            return
        with Dataset(history) as file:
            seconds = _values(file["time"])
            self.times = [start + timedelta(seconds=round(s - seconds[0])) for s in seconds]
            if "point_zs" in file.variables:
                self.gauges = _names(file["station_name"])
                self.places = list(
                    zip(_values(file["point_x"]), _values(file["point_y"]), strict=True)
                )
                self.levels = _values(file["point_zs"])  # not a number while the cell is dry
            if "crosssection_discharge" in file.variables:
                self.sections = _names(file["crosssection_name"])
                self.flows = _values(file["crosssection_discharge"])

    # -- single values --------------------------------------------------------------------

    def summary(self) -> dict[str, float]:
        wet = self.depth >= LOWEST
        area = float(wet.sum()) * self.size[0] * self.size[1] / 1e6
        values = {
            "flooded_area_km2": round(area, 3),
            "max_depth_m": round(float(self.depth.max()), 2),
        }
        for number, name in enumerate(self.sections):
            flow = np.abs(self.flows[:, number])  # the sign only tells how the line was drawn
            if np.isfinite(flow).any():
                values[f"max_q_{name}_m3s"] = round(float(np.nanmax(flow)), 1)
        return values

    # -- files ----------------------------------------------------------------------------

    def write_levels(self, file: Path) -> None:
        self._write_table(file, [f"{name}_level_m" for name in self.gauges], self.levels)

    def write_flows(self, file: Path) -> None:
        self._write_table(file, [f"{name}_q_m3s" for name in self.sections], self.flows)

    def _write_table(self, file: Path, names: list[str], values: np.ndarray) -> None:
        with file.open("w", newline="", encoding="utf-8") as stream:
            rows = csv.writer(stream)
            rows.writerow(["time", *names])
            for time, row in zip(self.times, values, strict=True):
                texts = ("" if math.isnan(value) else f"{value:.3f}" for value in row)
                rows.writerow([time.isoformat(timespec="seconds"), *texts])

    def write_grid(self, values: np.ndarray, file: Path) -> None:
        """An ESRI ASCII grid, the form of the maps of WetSpa."""
        rows, columns = values.shape
        header = (
            f"ncols {columns}\nnrows {rows}\nxllcorner {self.corner[0]}\n"
            f"yllcorner {self.corner[1]}\ncellsize {self.size[0]}\nNODATA_value -9999\n"
        )
        filled = np.where(np.isfinite(values), values, -9999)[::-1]
        with file.open("w", encoding="ascii") as stream:
            stream.write(header)
            np.savetxt(stream, filled, fmt="%.4g")

    # -- the website ----------------------------------------------------------------------

    def flood_map(self) -> dict[str, Any]:
        """The depths as a grey picture in web mercator, and the levels at the gauges."""
        to_degrees = Transformer.from_crs(MERCATOR, "EPSG:4326", always_xy=True)
        picture, (west, south, east, north) = self._picture()
        lon_west, lat_south = to_degrees.transform(west, south)
        lon_east, lat_north = to_degrees.transform(east, north)
        return {
            "depth": {
                "image": "data:image/png;base64," + base64.b64encode(png(picture)).decode(),
                "step_m": STEP,
                "lowest_m": LOWEST,
                "west": round(lon_west, 7),
                "east": round(lon_east, 7),
                "north": round(lat_north, 7),
                "south": round(lat_south, 7),
            },
            "gauges": self._gauges(),
        }

    def _picture(self) -> tuple[np.ndarray, tuple[float, float, float, float]]:
        rows, columns = self.depth.shape
        wet = np.argwhere(self.depth >= LOWEST)
        # Only the part with water. Without any, the whole area, so that there is a map at all.
        low, high = (wet.min(0), wet.max(0) + 1) if len(wet) else ((0, 0), (rows, columns))
        # Points all along the edge, because it is not straight in the other projection.
        along = np.linspace(0, 1, 21)
        side_y, side_x = low[0] + along * (high[0] - low[0]), low[1] + along * (high[1] - low[1])
        column = np.concatenate([side_x, side_x, np.full(21, low[1]), np.full(21, high[1])])
        row = np.concatenate([np.full(21, low[0]), np.full(21, high[0]), side_y, side_y])
        x, y = Transformer.from_crs(self.crs, MERCATOR, always_xy=True).transform(
            *self._place(column, row)
        )
        west, east, south, north = x.min(), x.max(), y.min(), y.max()
        # Half a cell, so that each cell is seen with its own shape.
        pixel = np.hypot(np.ptp(x), np.ptp(y)) / math.hypot(high[0] - low[0], high[1] - low[1]) / 2
        pixel = max(pixel, (east - west) / MAX_PIXELS, (north - south) / MAX_PIXELS)
        width, height = math.ceil((east - west) / pixel), math.ceil((north - south) / pixel)
        east, south = west + width * pixel, north - height * pixel
        back = Transformer.from_crs(MERCATOR, self.crs, always_xy=True)
        x, y = np.meshgrid(
            west + (np.arange(width) + 0.5) * pixel, north - (np.arange(height) + 0.5) * pixel
        )
        column, row = self._cell(*back.transform(x, y))
        inside = (column >= 0) & (column < columns) & (row >= 0) & (row < rows)
        depth = np.zeros((height, width))
        depth[inside] = self.depth[row[inside], column[inside]]
        depth[depth < LOWEST] = 0
        values = np.clip(np.round(depth / STEP), 0, 255).astype("u1")
        return values, (west, south, east, north)

    def _place(self, column: np.ndarray, row: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        along, across = column * self.size[0], row * self.size[1]
        cos, sin = math.cos(self.angle), math.sin(self.angle)
        return self.corner[0] + cos * along - sin * across, self.corner[1] + (
            sin * along + cos * across
        )

    def _cell(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        east, north = x - self.corner[0], y - self.corner[1]
        cos, sin = math.cos(self.angle), math.sin(self.angle)
        column = np.floor((cos * east + sin * north) / self.size[0])
        row = np.floor((cos * north - sin * east) / self.size[1])
        return column.astype(int), row.astype(int)

    def _gauges(self) -> list[dict[str, Any]]:
        to_degrees = Transformer.from_crs(self.crs, "EPSG:4326", always_xy=True)
        found = []
        for number, name in enumerate(self.gauges):
            lon, lat = to_degrees.transform(*self.places[number])
            levels = self.levels[:, number]
            wet = levels[np.isfinite(levels)]
            if not (math.isfinite(lon) and math.isfinite(lat)):
                continue  # a point outside the grid, which SFINCS leaves out too
            found.append(
                {
                    "name": name,
                    "lon": round(lon, 6),
                    "lat": round(lat, 6),
                    "peak_measured_m": None,
                    "peak_simulated_m": round(float(wet.max()), 2) if len(wet) else None,
                }
            )
        return found


def _values(variable: Any) -> np.ndarray:
    return np.ma.filled(variable[:].astype("f8"), np.nan)


def _names(variable: Any) -> list[str]:
    return [str(name).strip() for name in chartostring(variable[:])]


def _highest(variable: Any) -> np.ndarray:
    """The highest value of each cell over all periods that SFINCS wrote."""
    return np.fmax.reduce(_values(variable), axis=0)


def png(values: np.ndarray) -> bytes:
    """A grey picture with 8 bits per pixel."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    height, width = values.shape
    lines = np.hstack([np.zeros((height, 1), "u1"), values]).tobytes()  # 0: no filter
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(lines, 9))
        + chunk(b"IEND", b"")
    )


def dump(data: dict[str, Any], file: Path) -> None:
    text = json.dumps(data, separators=(",", ":"), allow_nan=False)
    file.write_text(text + "\n", encoding="utf-8")

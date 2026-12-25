"""The inflow file: river flow at points, for any flood model."""

import csv
import json
import math
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

FORMAT = "rffm-inflow"
SCHEMA = 1


class FloodError(Exception):
    """A problem that the user can solve. The text says how."""


@dataclass(frozen=True)
class Point:
    """Where a river enters the flood model, with the mean flow of every time step."""

    name: str
    x: float
    y: float
    area_km2: float
    q_m3s: list[float]


@dataclass(frozen=True)
class Inflow:
    title: str
    model: str
    crs: str
    start: datetime
    """Start of the first time step. WetSpa itself names a step by its end."""
    dt_hours: int
    points: list[Point]

    @property
    def end(self) -> datetime:
        return self.start + timedelta(hours=self.dt_hours) * len(self.points[0].q_m3s)

    def save(self, path: Path) -> None:
        data = {"format": FORMAT, "schema": SCHEMA, **asdict(self)}
        data["start"] = self.start.isoformat(timespec="minutes")
        path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Inflow":
        data = _read_json(path)
        if data.get("format") != FORMAT or data.get("schema") != SCHEMA:
            raise FloodError(f"{path.name} is not an inflow file that this version can read.")
        try:
            inflow = cls(
                title=str(data["title"]),
                model=str(data["model"]),
                crs=epsg(data["crs"]),
                start=datetime.fromisoformat(data["start"]),
                dt_hours=int(data["dt_hours"]),
                points=[
                    Point(
                        name=str(point["name"]),
                        x=float(point["x"]),
                        y=float(point["y"]),
                        area_km2=float(point["area_km2"]),
                        q_m3s=[float(value) for value in point["q_m3s"]],
                    )
                    for point in data["points"]
                ],
            )
        except (KeyError, TypeError, ValueError) as problem:
            raise FloodError(f"{path.name} is damaged: {problem!r}.") from None
        _check(inflow)
        return inflow


def epsg(text: object) -> str:
    """The coordinate system in one spelling, such as EPSG:32615."""
    match = re.fullmatch(r"(?:EPSG:)?([0-9]{4,6})", str(text).strip(), re.IGNORECASE)
    if match is None:
        raise FloodError(
            f'"{text}" is not a coordinate system. Give its EPSG code, such as EPSG:32615.'
        )
    return f"EPSG:{match[1]}"


def from_wetspa(
    output: Path, crs: str, gauges: Iterable[str] = (), grids: Path | None = None
) -> Inflow:
    """The simulated flow at gauges of a finished run. ``output`` is the output folder of WetSpa.

    The grids of WetSpa do not name their coordinate system, so ``crs`` has to. ``grids`` is
    only needed when the grids were moved after the run.
    """
    run = _read_json(output / "run.json")
    if run.get("flow_possible") is False:
        raise FloodError(
            "In this run far more water left the basin than fell as rain. "
            "Correct the parameters of the model and run it again."
        )
    known = {gauge["name"]: gauge for gauge in run.get("gauges", [])}
    if not known:
        raise FloodError(
            "This run has no gauges. Add a gauge to the settings of the basin for each river that "
            "enters the flood model, and run WetSpa again."
        )
    names = list(dict.fromkeys(gauges)) or list(known)
    for name in names:
        if name not in known:
            raise FloodError(f'There is no gauge "{name}". This run has: {", ".join(known)}.')
    chosen = [known[name] for name in names]
    _refuse_nested(chosen)

    times, flows = _read_flows(output / "gauges.csv", names)
    step = timedelta(hours=run["dt_hours"])
    if len(times) != run["time_steps"]:
        raise FloodError("gauges.csv and run.json are not from the same run. Run WetSpa again.")
    if any(later - earlier != step for earlier, later in zip(times, times[1:], strict=False)):
        raise FloodError("The time steps in gauges.csv do not follow each other.")

    places = _outlets(grids or _grid_folder(output), [gauge["subbasin"] for gauge in chosen])
    inflow = Inflow(
        title=run["title"],
        model=f"WetSpa {run['version']} ({run['variant']})",
        crs=epsg(crs),
        start=times[0] - step,
        dt_hours=run["dt_hours"],
        points=[
            Point(gauge["name"], *places[gauge["subbasin"]], gauge["area_km2"], flow)
            for gauge, flow in zip(chosen, flows, strict=True)
        ],
    )
    _check(inflow)
    return inflow


def _check(inflow: Inflow) -> None:
    if not inflow.points or not inflow.points[0].q_m3s or inflow.dt_hours < 1:
        raise FloodError("The inflow has no points or no time steps.")
    if len({point.name for point in inflow.points}) != len(inflow.points):
        raise FloodError("Two points have the same name.")
    for point in inflow.points:
        if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", point.name):
            raise FloodError(f'The name "{point.name}" may only have letters, digits and _.')
        if len(point.q_m3s) != len(inflow.points[0].q_m3s):
            raise FloodError(f"{point.name} has another number of time steps than the first point.")
        if not all(math.isfinite(value) and value >= 0 for value in point.q_m3s):
            raise FloodError(f"The flow at {point.name} has missing or negative values.")
        if not (math.isfinite(point.x) and math.isfinite(point.y)):
            raise FloodError(f"{point.name} has no position.")


def _refuse_nested(gauges: list[dict]) -> None:
    """A gauge measures all water from upstream, so nested gauges would count water twice."""
    for upper in gauges:
        for lower in gauges:
            if upper is not lower and upper["subbasin"] in lower["upstream_subbasins"]:
                raise FloodError(
                    f"The flow at {lower['name']} already holds the flow at {upper['name']}, so "
                    "that water would enter the flood model twice. Choose the gauges where water "
                    "enters it with --gauge."
                )


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as problem:
        raise FloodError(f"Cannot read {path}: {problem.strerror}.") from None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise FloodError(f"{path} is damaged.")
    return data


def _read_flows(path: Path, names: list[str]) -> tuple[list[datetime], list[list[float]]]:
    try:
        with path.open(newline="", encoding="utf-8") as file:
            rows = csv.reader(file)
            header = [name.strip() for name in next(rows)]
            columns = [header.index(f"{name}_q_m3s") for name in names]
            times, flows = [], [[] for _ in names]
            for row in rows:
                times.append(datetime.fromisoformat(row[0].strip()))
                for flow, column in zip(flows, columns, strict=True):
                    flow.append(float(row[column]))
    except OSError as problem:
        raise FloodError(f"Cannot read {path}: {problem.strerror}.") from None
    except (StopIteration, IndexError, ValueError):
        raise FloodError(f"{path} is damaged, or not from the same run as run.json.") from None
    return times, flows


def _grid_folder(output: Path) -> Path:
    """WetSpa keeps the exact settings of a run, with full paths, in config.nml."""
    try:
        text = (output / "config.nml").read_text(encoding="utf-8")
    except OSError:
        text = ""
    match = re.search(r"^\s*grid_dir\s*=\s*'([^']+)'", text, re.MULTILINE)
    if match is None:
        raise FloodError("config.nml of the run does not name the grids. Give them with --grids.")
    return Path(match[1])


def _outlets(folder: Path, subbasins: list[int]) -> dict[int, tuple[float, float]]:
    """Centre of the cell where each subbasin ends, found as WetSpa finds it.

    That is the river cell with the shortest travel time to the outlet of the basin
    (build_network in wetspa_network.f90). Of equal cells, the first by column counts.
    """
    header, links = _read_grid(folder, "link.asc")
    other, hours = _read_grid(folder, "t0_h.asc")
    if other != header:
        raise FloodError("link.asc and t0_h.asc do not have the same size and place.")
    columns, rows = int(header["ncols"]), int(header["nrows"])
    size = header["cellsize"]
    left = header["xllcorner"] if "xllcorner" in header else header["xllcenter"] - size / 2
    low = header["yllcorner"] if "yllcorner" in header else header["yllcenter"] - size / 2

    best: dict[int, tuple[float, int, int]] = {}
    for index, text in enumerate(links):
        link = int(float(text))
        if link in subbasins:
            row, column = divmod(index, columns)
            cell = (float(hours[index]), column, row)
            best[link] = min(best.get(link, cell), cell)
    for subbasin in subbasins:
        if subbasin not in best:
            raise FloodError(
                f"link.asc has no river in subbasin {subbasin}. Give the grids of this run with "
                "--grids."
            )
    return {
        link: (left + (column + 0.5) * size, low + (rows - row - 0.5) * size)
        for link, (_, column, row) in best.items()
    }


def _read_grid(folder: Path, name: str) -> tuple[dict[str, float], list[str]]:
    """Header and cells of an ESRI ASCII grid, from the north. Some old names have capitals."""
    try:
        path = next(file for file in folder.iterdir() if file.name.lower() == name)
        words = path.read_text(encoding="utf-8").split()
    except (OSError, StopIteration):
        raise FloodError(
            f"Cannot read {name} in {folder}. If the grids were moved, give their folder with "
            "--grids."
        ) from None
    header: dict[str, float] = {}
    while len(words) > 2 * len(header) and words[2 * len(header)][0].isalpha():
        key = words[2 * len(header)].lower()
        header[key] = float(words[2 * len(header) + 1])
    cells = words[2 * len(header) :]
    header.pop("nodata_value", None)
    if len(cells) != header.get("ncols", 0) * header.get("nrows", 0) or not cells:
        raise FloodError(f"{name} is damaged.")
    return header, cells

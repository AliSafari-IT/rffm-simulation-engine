"""Writes an inflow file into an existing SFINCS model.

SFINCS checks little of this itself. It leaves out a point outside its grid, or moves it to
another cell, and stretches a flow record that is too short, so all of that is checked here.
"""

import json
import math
import os
from array import array
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from .inflow import FloodError, Inflow, Point, epsg

SETTINGS = "sfincs.inp"
ABOUT = "rffm-flood.json"
POINTS = "wetspa.src"
FLOWS = "wetspa.dis"
ACTIVE = 1
MAX_SECONDS = 2**24  # SFINCS keeps these times in single precision, exact up to here


@dataclass(frozen=True)
class Written:
    start: datetime
    stop: datetime
    volumes_m3: dict[str, float]
    """Water that enters at each point between start and stop."""


@dataclass(frozen=True)
class About:
    """What RFFM wants to know of a flood model, and ``sfincs.inp`` does not hold.

    It comes from the file ``rffm-flood.json`` beside ``sfincs.inp``. A model can do without it.
    """

    title: str | None = None
    vertical_datum: str | None = None
    inflow: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    """For each gauge of the hydrological model, the cells where its river enters this model."""


def read_about(folder: Path) -> About:
    try:
        data = json.loads((folder / ABOUT).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return About()
    except (OSError, ValueError, RecursionError):
        raise FloodError(f"{ABOUT} cannot be read. It must be a JSON file.") from None
    try:
        texts = {key: data.get(key) for key in ("title", "vertical_datum")}
        if not all(text is None or isinstance(text, str) for text in texts.values()):
            raise TypeError
        inflow = {
            str(name): [(float(x), float(y)) for x, y in places]
            for name, places in data.get("inflow", {}).items()
        }
        if not all(inflow.values()):
            raise ValueError
    except (AttributeError, TypeError, ValueError):
        raise FloodError(
            f'{ABOUT} is not right. It holds "title" and "vertical_datum" as texts, and "inflow" '
            'with a list of places for each gauge, such as {"upstream": [[362570, 3996490]]}.'
        ) from None
    return About(**texts, inflow=inflow)


def place(inflow: Inflow, about: About) -> Inflow:
    """The flow at the places that the flood model names, shared equally by those of one gauge.

    A gauge lies in a cell of the hydrological model, which can be beside the river of the finer
    flood model. The flow also has to enter over the whole width of a large river.
    """
    if not about.inflow:
        return inflow
    names, wanted = {point.name for point in inflow.points}, set(about.inflow)
    if names != wanted:
        raise FloodError(
            f"This flood model takes the flow at {', '.join(sorted(wanted))}, and the inflow "
            f"file has {', '.join(sorted(names))}. Both must be the same."
        )
    points = []
    for point in inflow.points:
        places = about.inflow[point.name]
        flow = [value / len(places) for value in point.q_m3s]
        for number, (x, y) in enumerate(places, 1):
            name = point.name if len(places) == 1 else f"{point.name[:59]}_{number}"
            points.append(replace(point, name=name, x=x, y=y, q_m3s=flow))
    return replace(inflow, points=points)


def write(inflow: Inflow, folder: Path) -> Written:
    """Add the inflow to the SFINCS model in this folder. Nothing is written after an error."""
    path = folder / SETTINGS
    try:
        text = path.read_bytes().decode("latin-1")
    except OSError as problem:
        raise FloodError(f"Cannot read {path}: {problem.strerror}.") from None
    settings = read_settings(text)
    _refuse_other_inflow(settings)
    _check_crs(settings, inflow)
    start, stop = time_of(settings, "tstart"), time_of(settings, "tstop")
    reference = time_of(settings, "tref") if "tref" in settings else start
    if not inflow.start <= start < stop <= inflow.end:
        raise FloodError(
            f"The flood model runs from {start} to {stop}, but the inflow covers {inflow.start} to "
            f"{inflow.end}. Change tstart and tstop in {SETTINGS}."
        )
    _check_places(settings, folder, inflow.points)

    step = timedelta(hours=inflow.dt_hours)
    first = (start - inflow.start) // step
    last = -((inflow.start - stop) // step)
    rows = []
    volumes = dict.fromkeys((point.name for point in inflow.points), 0.0)
    for index in range(first, last):
        begin = inflow.start + index * step
        flows = [point.q_m3s[index] for point in inflow.points]
        seconds = (min(begin + step, stop) - max(begin, start)).total_seconds()
        for point, flow in zip(inflow.points, flows, strict=True):
            volumes[point.name] += flow * seconds
        # SFINCS draws straight lines between the rows. WetSpa gives the mean of a step, so the
        # flow is held during the step and changes within the first second of the next one.
        from_second = round((begin - reference).total_seconds())
        to_second = from_second + round(step.total_seconds())
        numbers = " ".join(f"{flow:.7g}" for flow in flows)
        rows.append(f"{from_second + (index > first)} {numbers}\n")
        rows.append(f"{to_second} {numbers}\n")
        if max(abs(from_second), abs(to_second)) > MAX_SECONDS:
            raise FloodError(
                f"The run is more than {MAX_SECONDS // 86400} days away from tref, too far for the "
                f"clock of SFINCS. Set tref in {SETTINGS} to the start of the run, or make the run "
                "shorter."
            )

    places = [f'{point.x:.3f} {point.y:.3f} "{point.name}"\n' for point in inflow.points]
    (folder / POINTS).write_text("".join(places), encoding="ascii")
    (folder / FLOWS).write_text("".join(rows), encoding="ascii")
    text = with_setting(with_setting(text, "srcfile", POINTS), "disfile", FLOWS)
    temporary = folder / f"{SETTINGS}.new"
    temporary.write_bytes(text.encode("latin-1"))
    os.replace(temporary, path)
    return Written(start, stop, volumes)


def read_settings(text: str) -> dict[str, str]:
    """The keywords of sfincs.inp, read as SFINCS does: of a repeated one, the first counts."""
    settings: dict[str, str] = {}
    for line in text.splitlines():
        if (parts := _split(line)) is not None:
            settings.setdefault(*parts)
    return settings


def _split(line: str) -> tuple[str, str] | None:
    if line[:1] in ("#", "!", "@") or "=" not in line:
        return None
    key, value = line.split("=", 1)
    return key.strip(), value.split("#", 1)[0].strip()


def with_setting(text: str, key: str, value: str) -> str:
    end = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    new = f"{key:<15} = {value}"
    for number, line in enumerate(lines):
        if (parts := _split(line)) is not None and parts[0] == key:
            lines[number] = new
            break
    else:
        lines.append(new)
    return end.join(lines) + end


def _refuse_other_inflow(settings: dict[str, str]) -> None:
    for key, own in (("srcfile", POINTS), ("disfile", FLOWS), ("netsrcdisfile", None)):
        if settings.get(key, "none") not in ("none", "", own):
            raise FloodError(
                f"This model already has river inflow from {settings[key]}. Remove the line "
                f'"{key}" from {SETTINGS} to replace it.'
            )


def _check_crs(settings: dict[str, str], inflow: Inflow) -> None:
    if "epsg" not in settings:
        raise FloodError(
            f"{SETTINGS} does not name the coordinate system of the model. Add a line such as "
            f'"epsg = {inflow.crs.removeprefix("EPSG:")}".'
        )
    if (crs := epsg(settings["epsg"])) != inflow.crs:
        raise FloodError(
            f"The flood model is in {crs} and the inflow in {inflow.crs}. Both must be the same."
        )


def time_of(settings: dict[str, str], key: str) -> datetime:
    try:
        return datetime.strptime(settings.get(key, ""), "%Y%m%d %H%M%S")
    except ValueError:
        raise FloodError(
            f"{key} in {SETTINGS} is missing or not a time such as 20210714 000000."
        ) from None


def _number(settings: dict[str, str], key: str, default: float | None = None) -> float:
    try:
        return float(settings[key]) if key in settings or default is None else default
    except (KeyError, ValueError):
        raise FloodError(f"{key} in {SETTINGS} is missing or not a number.") from None


def _check_places(settings: dict[str, str], folder: Path, points: list[Point]) -> None:
    """Every point must be in an active cell, where the water can go."""
    if settings.get("qtrfile", "none") != "none":
        raise FloodError("Models with a quadtree grid are not supported yet. Use a regular grid.")
    columns, rows = int(_number(settings, "mmax")), int(_number(settings, "nmax"))
    mask = _read_mask(settings, folder, columns, rows)
    angle = math.radians(_number(settings, "rotation", 0.0))
    for point in points:
        east = point.x - _number(settings, "x0", 0.0)
        north = point.y - _number(settings, "y0", 0.0)
        column = math.floor(
            (math.cos(angle) * east + math.sin(angle) * north) / _number(settings, "dx")
        )
        row = math.floor(
            (math.cos(angle) * north - math.sin(angle) * east) / _number(settings, "dy")
        )
        where = f"{point.name} ({point.x:.0f}, {point.y:.0f})"
        if not (0 <= column < columns and 0 <= row < rows):
            raise FloodError(f"{where} is outside the grid of the flood model.")
        if mask.get(column * rows + row, 0) != ACTIVE:
            raise FloodError(
                f"{where} is not in an active cell of the flood model (mask value {ACTIVE}). "
                "Correct x and y in the inflow file, or the mask."
            )


def _read_mask(settings: dict[str, str], folder: Path, columns: int, rows: int) -> dict[int, int]:
    """Mask value of the cells, numbered from 0 along the columns of the grid, as in SFINCS."""

    def content(key: str) -> bytes:
        try:
            return (folder / settings[key]).read_bytes()
        except KeyError:
            raise FloodError(f"{SETTINGS} has no {key}.") from None
        except OSError as problem:
            raise FloodError(f"Cannot read {settings[key]}: {problem.strerror}.") from None

    damaged = FloodError("The mask of the flood model does not fit its grid.")
    if settings.get("inputformat", "bin") == "asc":
        try:
            values = [int(value) for value in content("mskfile").split()]
        except ValueError:
            raise damaged from None
        if len(values) != columns * rows:
            raise damaged
        return {n % columns * rows + n // columns: value for n, value in enumerate(values)}
    numbers = array("i")
    index = content("indexfile")
    if len(index) % numbers.itemsize:
        raise damaged
    numbers.frombytes(index)
    values = content("mskfile")
    if not numbers or not numbers[0] == len(numbers) - 1 == len(values):
        raise damaged
    return {number - 1: value for number, value in zip(numbers[1:], values, strict=True)}

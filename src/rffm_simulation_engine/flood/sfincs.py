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
from .series import Series

SETTINGS = "sfincs.inp"
ABOUT = "rffm-flood.json"
POINTS = "wetspa.src"
FLOWS = "wetspa.dis"
RUN_POINTS = "run.src"
RUN_FLOWS = "run.dis"
LEVEL_POINTS = "run.bnd"
LEVELS = "run.bzs"
ACTIVE = 1
LEVEL_CELL = 2  # a cell at the edge that takes the water level of the boundary
MAX_SECONDS = 2**24  # SFINCS keeps these times in single precision, exact up to here


@dataclass(frozen=True)
class Written:
    start: datetime
    stop: datetime
    volumes_m3: dict[str, float]
    """Water that enters at each point between start and stop."""


@dataclass(frozen=True)
class Given:
    """A series of the run itself, at one place of the flood model."""

    name: str
    x: float
    y: float
    series: Series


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
    text, settings = _open(folder)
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
        _check_clock(from_second, to_second)

    places = [f'{point.x:.3f} {point.y:.3f} "{point.name}"\n' for point in inflow.points]
    _save(folder, text, {("srcfile", POINTS): places, ("disfile", FLOWS): rows})
    return Written(start, stop, volumes)


def write_flows(rivers: list[Given], folder: Path) -> None:
    """Add discharge at points to the SFINCS model in this folder, m3/s."""
    text, settings = _open(folder)
    _refuse_other_inflow(settings)
    _check_places(settings, folder, rivers)
    points = [f'{river.x:.3f} {river.y:.3f} "{river.name}"\n' for river in rivers]
    rows = _rows(settings, rivers)
    _save(folder, text, {("srcfile", RUN_POINTS): points, ("disfile", RUN_FLOWS): rows})


def write_levels(places: list[Given], folder: Path) -> None:
    """Add water levels at the edge to the SFINCS model in this folder, m.

    A cell of the edge takes the level between its two nearest places, so a place does not have to
    be in a cell itself.
    """
    text, settings = _open(folder)
    for key in ("bndfile", "bzsfile", "bcafile", "netbndbzsbzifile"):
        if settings.get(key, "none") not in ("none", ""):
            raise FloodError(
                f"This model already has water levels at its edge from {settings[key]}. Remove "
                f'the line "{key}" from {SETTINGS} to give them with a run.'
            )
    columns, rows = _grid(settings)
    if LEVEL_CELL not in _read_mask(settings, folder, columns, rows).values():
        raise FloodError(
            f"No cell of this flood model takes a water level (mask value {LEVEL_CELL}). Set that "
            "value in the mask, in the cells of the edge where the water level is known."
        )
    width, height = columns * _number(settings, "dx"), rows * _number(settings, "dy")
    reach = max(width, height)
    for place in places:
        east, north = _along_grid(settings, place)
        if not (-reach <= east <= width + reach and -reach <= north <= height + reach):
            raise FloodError(
                f"{place.name} ({place.x:.0f}, {place.y:.0f}) is far outside the flood model. Give "
                f"x and y in its coordinate system{_named(settings)}."
            )
    points = [f"{place.x:.3f} {place.y:.3f}\n" for place in places]
    levels = _rows(settings, places)
    _save(folder, text, {("bndfile", LEVEL_POINTS): points, ("bzsfile", LEVELS): levels})


def _open(folder: Path) -> tuple[str, dict[str, str]]:
    path = folder / SETTINGS
    try:
        text = path.read_bytes().decode("latin-1")
    except OSError as problem:
        raise FloodError(f"Cannot read {path}: {problem.strerror}.") from None
    return text, read_settings(text)


def _save(folder: Path, text: str, files: dict[tuple[str, str], list[str]]) -> None:
    """Write the files, each named by its keyword in the settings, and the settings at the end."""
    for (key, name), lines in files.items():
        (folder / name).write_text("".join(lines), encoding="ascii")
        text = with_setting(text, key, name)
    temporary = folder / f"{SETTINGS}.new"
    temporary.write_bytes(text.encode("latin-1"))
    os.replace(temporary, folder / SETTINGS)


def _rows(settings: dict[str, str], places: list[Given]) -> list[str]:
    """One row for each time that any of the series has. SFINCS draws straight lines between."""
    reference = time_of(settings, "tref" if "tref" in settings else "tstart")
    times = sorted({time for place in places for time in place.series.times})
    seconds = [round((time - reference).total_seconds()) for time in times]
    _check_clock(seconds[0], seconds[-1])
    if all(place.series.times == times for place in places):
        values = [place.series.values for place in places]
    else:
        values = [[place.series.at(time) for time in times] for place in places]
    return [
        f"{second} {' '.join(f'{value:.7g}' for value in row)}\n"
        for second, row in zip(seconds, zip(*values, strict=True), strict=True)
    ]


def _check_clock(first: int, last: int) -> None:
    if max(abs(first), abs(last)) > MAX_SECONDS:
        raise FloodError(
            f"The run is more than {MAX_SECONDS // 86400} days away from tref, too far for the "
            f"clock of SFINCS. Set tref in {SETTINGS} to the start of the run, or make the run "
            "shorter."
        )


def _named(settings: dict[str, str]) -> str:
    return f", {epsg(settings['epsg'])}" if "epsg" in settings else ""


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


def _grid(settings: dict[str, str]) -> tuple[int, int]:
    if settings.get("qtrfile", "none") != "none":
        raise FloodError("Models with a quadtree grid are not supported yet. Use a regular grid.")
    return int(_number(settings, "mmax")), int(_number(settings, "nmax"))


def _along_grid(settings: dict[str, str], point: Point | Given) -> tuple[float, float]:
    """The place in m from the corner of the grid, along its two sides."""
    angle = math.radians(_number(settings, "rotation", 0.0))
    east = point.x - _number(settings, "x0", 0.0)
    north = point.y - _number(settings, "y0", 0.0)
    return (
        math.cos(angle) * east + math.sin(angle) * north,
        math.cos(angle) * north - math.sin(angle) * east,
    )


def _check_places(
    settings: dict[str, str], folder: Path, points: list[Point] | list[Given]
) -> None:
    """Every point must be in an active cell, where the water can go."""
    columns, rows = _grid(settings)
    mask = _read_mask(settings, folder, columns, rows)
    for point in points:
        along, across = _along_grid(settings, point)
        column = math.floor(along / _number(settings, "dx"))
        row = math.floor(across / _number(settings, "dy"))
        where = f"{point.name} ({point.x:.0f}, {point.y:.0f})"
        if not (0 <= column < columns and 0 <= row < rows):
            raise FloodError(f"{where} is outside the grid of the flood model.")
        if mask.get(column * rows + row, 0) != ACTIVE:
            raise FloodError(
                f"{where} is not in an active cell of the flood model (mask value {ACTIVE}). "
                "Correct its x and y, or the mask."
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

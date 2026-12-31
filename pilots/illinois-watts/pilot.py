"""Build, run and judge a SFINCS model of the Illinois River, Siloam Springs to Watts.

    python pilot.py data runs/base
    python pilot.py data runs/deeper --bed-depth 1.5
    python pilot.py data runs/2025 --flood 2025-04

The measured flow at Siloam Springs goes in through rffm-flood, as the flow of WetSpa would. The
levels at Lake Frances and Watts are only used to judge the result, never as input.
"""

import argparse
import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import xarray as xr
from fetch import CELL, EPSG, FLOODS, SOUTH, WEST
from hydromt_sfincs import SfincsModel
from netCDF4 import Dataset, chartostring
from scipy import ndimage, sparse
from scipy.sparse.csgraph import dijkstra

from rffm_simulation_engine.flood.inflow import Inflow, Point
from rffm_simulation_engine.flood.sfincs import write

IMAGE = os.environ.get(
    "RFFM_SFINCS_IMAGE",
    "deltares/sfincs-cpu@sha256:ad4f57175b317ec51b8fe6bc3af5079f958c206ffe1308fbce5bc7e8abc479f3",
)
FOOT = 0.3048
NOT_JUDGED = 86400  # s, the river fills up first

# Place, and height of the zero of the gauge in feet above NAVD88 (USGS)
GAUGES = {
    "siloam": (361989, 3997084, 913.14),
    "frances": (359540, 3999562, 0.20),
    "watts": (358532, 3999521, 894.01),
}
INFLOW = (362560, 3996530)  # in the river, 0.8 km upstream of the gauge at Siloam Springs
UPSTREAM_EDGE = 362950
SECTION = [(358532, 3998850), (358532, 4000150)]  # across the valley at Watts
REACH = 100  # m, the river lies within this distance of its middle
HIGHEST = 292  # m, higher ground is left out
# Mouths of the side streams, with their share of the flow at Siloam Springs by area
SIDE_STREAMS = [(359240, 3997180, 0.05), (361050, 3996420, 0.02), (358750, 3999900, 0.04)]
TREES = 10  # class of ESA WorldCover


BLOCK = 4  # the way of the river is looked for in blocks of 8 m


def way_of(ground: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The lowest way down the valley, from the inflow to the downstream edge.

    Returns the lowest ground in every block, and the rows and columns of the blocks on the way.
    """
    n = BLOCK
    rows, columns = ground.shape[0] // n, ground.shape[1] // n
    blocks = ground[: rows * n, : columns * n].reshape(rows, n, columns, n).min(axis=(1, 3))
    cost = 1 + ((blocks - ndimage.minimum_filter(blocks, 25)) / 0.3) ** 2
    number = np.arange(rows * columns).reshape(rows, columns)
    pairs = [
        (number[:, :-1], number[:, 1:], 1),
        (number[:-1], number[1:], 1),
        (number[:-1, :-1], number[1:, 1:], 2**0.5),
        (number[:-1, 1:], number[1:, :-1], 2**0.5),
    ]
    one, two, length = (
        np.concatenate([np.broadcast_to(pair[k], pair[0].shape).ravel() for pair in pairs])
        for k in range(3)
    )
    weight = (cost.ravel()[one] + cost.ravel()[two]) / 2 * length
    graph = sparse.csr_matrix((weight, (one, two)), (rows * columns,) * 2)
    start = number[
        rows - 1 - int((INFLOW[1] - SOUTH) // (n * CELL)), int((INFLOW[0] - WEST) // (n * CELL))
    ]
    _, before = dijkstra(graph, directed=False, indices=start, return_predecessors=True)
    cell, way = number[blocks[:, 0].argmin(), 0], []
    while cell >= 0:
        way.append(cell)
        cell = before[cell]
    row, column = np.unravel_index(way[::-1], blocks.shape)
    return blocks, row, column


def river(ground: np.ndarray) -> np.ndarray:
    """The river in the elevation map, in one piece from the upstream to the downstream edge.

    Pools were made flat in the map, but shallow, faster stretches were not. So this follows the
    lowest way down the valley, and takes the low ground beside it.
    """
    n = BLOCK
    blocks, row, column = way_of(ground)
    rows, columns = blocks.shape
    level = np.full(blocks.shape, np.nan)
    level[row, column] = np.minimum.accumulate(blocks[row, column])  # water runs down

    distance, (near_row, near_column) = ndimage.distance_transform_edt(
        np.isnan(level), return_indices=True
    )
    surface = level[near_row, near_column].repeat(n, 0).repeat(n, 1)
    beside = (distance * n * CELL < REACH).repeat(n, 0).repeat(n, 1)
    found = np.zeros(ground.shape, bool)
    inside = found[: rows * n, : columns * n]
    inside[:] = beside & (ground[: rows * n, : columns * n] < surface + 0.4)
    return ndimage.binary_closing(found, iterations=2)


def coarser(values: np.ndarray, size: int) -> np.ndarray:
    """Mean over the model cells, with the southern row first as in SFINCS."""
    n = size // CELL
    rows, columns = values.shape[0] // n, values.shape[1] // n
    blocks = values[: rows * n, : columns * n].reshape(rows, n, columns, n)
    return blocks.mean(axis=(1, 3))[::-1]


def measured(data: Path, flood: str, gauge: str, kind: str) -> tuple[np.ndarray, np.ndarray]:
    """Seconds since the start of the simulation, and flow in m3/s or level in m above NAVD88."""
    rows = json.loads((data / "gauges.json").read_text())[flood][gauge][kind]
    zero = FLOODS[flood][0].replace(tzinfo=UTC)
    seconds = [(datetime.fromisoformat(time) - zero).total_seconds() for time, _ in rows]
    values = np.array([value for _, value in rows])
    if kind == "flow_ft3s":
        return np.array(seconds), values * FOOT**3
    return np.array(seconds), (values + GAUGES[gauge][2]) * FOOT


def make_inflow(
    data: Path, flood: str, cells: list[tuple[float, float]], side_streams: bool
) -> Inflow:
    """Hourly means of the measured flow, shared by the cells across the river."""
    time, flow = measured(data, flood, "siloam", "flow_ft3s")
    start, stop = FLOODS[flood]
    hours = int((stop - start) / timedelta(hours=1))
    fine = np.arange(0, hours * 3600, 60) + 30
    hourly = np.interp(fine, time, flow).reshape(hours, 60).mean(axis=1)
    shares = [(f"river_{n}", x, y, 1 / len(cells)) for n, (x, y) in enumerate(cells)]
    if side_streams:
        shares += [(f"side_{n}", x, y, part) for n, (x, y, part) in enumerate(SIDE_STREAMS)]
    points = [
        Point(name, x, y, 0.0, [float(value * part) for value in hourly])
        for name, x, y, part in shares
    ]
    title = f"Illinois River, {flood}"
    return Inflow(title, "USGS 07195430", f"EPSG:{EPSG}", start, 1, points)


def subgrid(folder: Path, bed: np.ndarray, rough: np.ndarray, options: argparse.Namespace) -> None:
    """Let SFINCS know the ground and the roughness inside its cells, from the 2 m maps.

    With only one height per cell, the edges of cells along a winding river hold the water back.
    """

    def layer(values: np.ndarray, name: str) -> xr.DataArray:
        rows, columns = values.shape
        x = WEST + (np.arange(columns) + 0.5) * CELL
        y = SOUTH + (np.arange(rows)[::-1] + 0.5) * CELL
        found = xr.DataArray(values.astype("f4"), {"y": y, "x": x}, ("y", "x"), name)
        found.raster.set_crs(EPSG)
        found.raster.set_nodata(np.nan)
        return found

    pixels = options.cell // CELL  # must become an even number
    model = SfincsModel(root=str(folder), mode="r+")
    model.read()
    model.subgrid.create(
        elevation_list=[{"elevation": layer(bed, "elevation")}],
        roughness_list=[{"manning": layer(rough, "manning")}],
        nr_subgrid_pixels=pixels if pixels % 2 == 0 else 2 * pixels,
        nr_levels=20,
        weight_option="mean",
    )
    model.subgrid.write(filename="sfincs.sbg.nc")
    with (folder / "sfincs.inp").open("a") as file:
        file.write("sbgfile = sfincs.sbg.nc\n")


def make_model(
    data: Path, folder: Path, options: argparse.Namespace, start: datetime, stop: datetime
) -> list[tuple[float, float]]:
    """A SFINCS model without river inflow. Returns the cells where the river enters it."""
    ground, cover = np.load(data / "ground.npy"), np.load(data / "cover.npy")
    size = options.cell
    water = river(ground)
    level = coarser(ground, size)  # where there is water, this is its surface
    bed = coarser(ground - options.bed_depth * water, size)
    wet = coarser(water.astype("f4"), size) >= 0.5
    trees = coarser((cover == TREES).astype("f4"), size)
    rough = options.open_land + trees * (options.trees - options.open_land)
    rough[wet] = options.channel

    rows, columns = bed.shape
    x = WEST + (np.arange(columns) + 0.5) * size
    y = SOUTH + (np.arange(rows) + 0.5) * size
    active = (bed < HIGHEST) & (x < UPSTREAM_EDGE)
    parts, _ = ndimage.label(active)
    column, row = (int((INFLOW[0] - WEST) // size), int((INFLOW[1] - SOUTH) // size))
    active = parts == parts[row, column]
    mask = active.astype("u1")
    # Downstream edge, 5 km after Watts: the level inside, lowered by the slope of the valley
    mask[active[:, 0] & (bed[:, 0] < 285), 0] = 5

    inside = int(400 // size)
    ends = [int(np.where(wet[:, c], level[:, c], np.inf).argmin()) for c in (0, inside)]
    places = [(x[c], y[r]) for c, r in zip((0, inside), ends, strict=True)]
    distance = float(np.hypot(*np.subtract(*places)))
    numbers = (*places[0], *places[1], options.slope, distance)

    order = np.flatnonzero(mask.ravel(order="F"))
    folder.mkdir(parents=True)
    np.concatenate([[len(order)], order + 1]).astype("<i4").tofile(folder / "sfincs.ind")
    for name, values, kind in (("dep", bed, "<f4"), ("msk", mask, "u1"), ("man", rough, "<f4")):
        values.ravel(order="F")[order].astype(kind).tofile(folder / f"sfincs.{name}")
    (folder / "sfincs.bdr").write_text(" ".join(f"{value:.5f}" for value in numbers) + "\n")
    # A gauge house stands on the bank, so its level is read in the nearest cell of the river.
    at = np.argwhere(wet)
    lines = []
    for name, (px, py, _) in GAUGES.items():
        r, c = at[np.hypot(x[at[:, 1]] - px, y[at[:, 0]] - py).argmin()]
        lines.append(f'{x[c]} {y[r]} "{name}"\n')
    (folder / "sfincs.obs").write_text("".join(lines))
    lines = [f"{px} {py}\n" for px, py in SECTION]
    (folder / "sfincs.crs").write_text("watts\n2 2\n" + "".join(lines))
    settings = {
        "mmax": columns,
        "nmax": rows,
        "dx": size,
        "dy": size,
        "x0": WEST,
        "y0": SOUTH,
        "epsg": EPSG,
        "tref": f"{start:%Y%m%d %H%M%S}",
        "tstart": f"{start:%Y%m%d %H%M%S}",
        "tstop": f"{stop:%Y%m%d %H%M%S}",
        "inputformat": "bin",
        "indexfile": "sfincs.ind",
        "mskfile": "sfincs.msk",
        "depfile": "sfincs.dep",
        "manningfile": "sfincs.man",
        "bdrfile": "sfincs.bdr",
        "obsfile": "sfincs.obs",
        "crsfile": "sfincs.crs",
        "zsini": 0,
        "dtmapout": 21600,
        "dtmaxout": 999999,
        "dthisout": 900,
    }
    text = "".join(f"{key} = {value}\n" for key, value in settings.items())
    (folder / "sfincs.inp").write_text(text)

    if not options.one_height:
        fine = np.where(cover == TREES, options.trees, options.open_land)
        fine[water] = options.channel
        subgrid(folder, ground - options.bed_depth * water, fine, options)

    near = np.argwhere(wet & (np.hypot(x - INFLOW[0], y[:, None] - INFLOW[1]) < 60))
    cells = [(float(x[c]), float(y[r])) for r, c in near]
    print(f"{len(order)} cells of {size} m, the river enters over {len(cells)} cells")
    return cells


def build(data: Path, folder: Path, options: argparse.Namespace) -> None:
    cells = make_model(data, folder, options, *FLOODS[options.flood])
    written = write(make_inflow(data, options.flood, cells, options.side_streams), folder)
    print(f"{sum(written.volumes_m3.values()) / 1e6:.1f} million m3 of water")


def fetch_image(image: str) -> None:
    """Download it if it is not here yet, so that this does not count as time of the solver."""
    here = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
    if here.returncode:
        subprocess.run(["docker", "pull", image], check=True)


def run(folder: Path, threads: int) -> float:
    """Returns how many seconds it took."""
    command = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}"]
    command += ["-e", f"OMP_NUM_THREADS={threads}", "-v", f"{folder.resolve()}:/data", IMAGE]
    fetch_image(IMAGE)
    begin = time.monotonic()
    with (folder / "run.log").open("w") as log:
        subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True)
    return time.monotonic() - begin


def judge(data: Path, folder: Path, flood: str, runtime: float) -> dict:
    with Dataset(folder / "sfincs_his.nc") as file:
        seconds = np.asarray(file["time"][:], "f8")
        names = [str(name).strip() for name in chartostring(file["station_name"][:])]
        levels = np.ma.filled(file["point_zs"][:], np.nan)
        # While a cell is dry it has no level. Its bed counts then.
        levels = np.where(np.isnan(levels), np.ma.filled(file["point_zb"][:], np.nan), levels)
        flow = np.abs(np.ma.filled(file["crosssection_discharge"][:], np.nan)[:, 0])
    simulated = {name: levels[:, names.index(name)] for name in GAUGES}
    return score(data, folder, flood, seconds, simulated, flow, runtime)


def score(
    data: Path,
    folder: Path,
    flood: str,
    seconds: np.ndarray,
    levels: dict[str, np.ndarray],
    flow: np.ndarray,
    runtime: float,
) -> dict:
    """Compare the levels at the gauges and the flow at Watts with the measured ones.

    The same for every flood model, so that their scores can be compared.
    """
    late = seconds >= NOT_JUDGED

    def compare(simulated: np.ndarray, time: np.ndarray, values: np.ndarray) -> dict:
        expected = np.interp(seconds, time, values)[late]
        found = simulated[late]
        return {
            "peak_measured": round(float(expected.max()), 2),
            "peak_simulated": round(float(found.max()), 2),
            "peak_hours_late": float(
                seconds[late][found.argmax()] - seconds[late][expected.argmax()]
            )
            / 3600,
            "mean_error": round(float((found - expected).mean()), 2),
            "rmse": round(float(np.sqrt(((found - expected) ** 2).mean())), 2),
        }

    scores = {
        name: compare(levels[name], *measured(data, flood, name, "stage_ft")) for name in GAUGES
    }
    scores["watts_flow"] = compare(flow, *measured(data, flood, "watts", "flow_ft3s"))
    scores["run"] = {"seconds": round(runtime)}
    (folder / "scores.json").write_text(json.dumps(scores, indent=1) + "\n")
    return scores


def show(scores: dict) -> None:
    for name, values in scores.items():
        print(name, *(f"{key} {value}" for key, value in values.items()), sep="  ")


def add_model_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cell", type=int, default=20, help="m, an even number")
    parser.add_argument("--bed-depth", type=float, default=0.9, help="m below the mapped water")
    parser.add_argument("--channel", type=float, default=0.035, help="Manning's n of the river")
    parser.add_argument("--open-land", type=float, default=0.05, help="Manning's n")
    parser.add_argument("--trees", type=float, default=0.16, help="Manning's n")
    parser.add_argument("--slope", type=float, default=0.0008, help="at the downstream edge")
    parser.add_argument("--one-height", action="store_true", help="no detail inside the cells")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path, help="folder that fetch.py filled")
    parser.add_argument("folder", type=Path, help="new folder for this run")
    parser.add_argument("--flood", choices=FLOODS, default="2022-05")
    add_model_options(parser)
    parser.add_argument("--side-streams", action="store_true", help="add 11 %% flow, by area")
    parser.add_argument("--threads", type=int, default=os.cpu_count())
    options = parser.parse_args()
    build(options.data, options.folder, options)
    runtime = run(options.folder, options.threads)
    show(judge(options.data, options.folder, options.flood, runtime))


if __name__ == "__main__":
    main()

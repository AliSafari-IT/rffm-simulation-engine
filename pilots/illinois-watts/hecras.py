"""Run the pilot with a 1D model in HEC-RAS instead of SFINCS, and judge it alike.

    python hecras.py data runs/hecras --accept-terms
    python hecras.py data runs/hecras-2025 --flood 2025-04 --accept-terms

HEC-RAS is not part of this repository. It is free, but whoever runs it has to accept its terms:
https://www.hec.usace.army.mil/software/terms_and_conditions.aspx

The cross sections are drawn by this script, across the valley from the same ground, river bed and
roughness as the 2D models. A modeller would draw them with more care.

Only the Windows program of HEC-RAS can make the files for a run, so a container with that program
under Wine does this first. The solver itself then runs on Linux, in a second container.
"""

import argparse
import json
import os
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import h5py
import numpy as np
from fetch import CELL, FLOODS, NORTH, SOUTH, WEST
from pilot import (
    BLOCK,
    GAUGES,
    HIGHEST,
    TREES,
    UPSTREAM_EDGE,
    add_model_options,
    fetch_image,
    make_inflow,
    river,
    score,
    show,
    way_of,
)
from scipy import ndimage
from scipy.spatial import cKDTree

PREPARE = (
    "rascommander/hec-ras-wine-precompute_7.0.1"
    "@sha256:f53db7bd9e256f203e07fee77a624aef3fe33ba23e04f94e2e3a9afc62f4359d"
)
SOLVE = (
    "rascommander/hec-ras-linux-unsteady_7.0.1"
    "@sha256:038475b5669ff45b2087fba0370321e89696f1c1d526123dfad24c4334ee1ed9"
)
PROGRAM = r"C:\Program Files (x86)\HEC\HEC-RAS\7.0.1\Ras.exe"
RIVER, REACH = "Illinois", "Watts"
SPACING = 200  # m between cross sections
SMOOTH = 150  # m, over which the direction of the valley is averaged
WIDEST = 1500  # m to each side
MOST_POINTS = 450  # HEC-RAS takes 500 in a cross section
MOST_ROUGH = 20  # and 20 values of the roughness
OUTPUT_MINUTES = 15


def lines_of(ground: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Points along the river every 8 m or so, how far along they are, and the way of the valley."""
    _, row, column = way_of(ground)
    width = BLOCK * CELL
    way = np.stack([WEST + (column + 0.5) * width, NORTH - (row + 0.5) * width], 1)
    way = ndimage.gaussian_filter1d(way, 3, axis=0, mode="nearest")
    along = np.concatenate([[0], np.hypot(*np.diff(way, axis=0).T).cumsum()])
    valley = ndimage.gaussian_filter1d(way, SMOOTH / width, axis=0, mode="nearest")
    return way, along, valley


def at(values: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    row = np.clip(((NORTH - y) // CELL).astype(int), 0, values.shape[0] - 1)
    column = np.clip(((x - WEST) // CELL).astype(int), 0, values.shape[1] - 1)
    return values[row, column]


def thinned(station: np.ndarray, height: np.ndarray, most: int) -> np.ndarray:
    """The points that matter most for the shape (Douglas-Peucker), always with both ends."""
    keep = [0, len(station) - 1]
    parts = [(0, len(station) - 1)]
    worst = []

    def look(first: int, last: int) -> None:
        if last - first < 2:
            return
        inside = np.arange(first + 1, last)
        line = np.interp(station[inside], station[[first, last]], height[[first, last]])
        off = np.abs(height[inside] - line)
        worst.append((off.max(), int(inside[off.argmax()]), first, last))

    look(*parts[0])
    while worst and len(keep) < most:
        worst.sort()
        off, middle, first, last = worst.pop()
        if off < 0.02:
            break
        keep.append(middle)
        look(first, middle)
        look(middle, last)
    return np.sort(keep)


def rough_parts(station: np.ndarray, rough: np.ndarray) -> list[tuple[float, float]]:
    """Start and value of each stretch of the same roughness. The shortest ones are merged."""
    starts = np.concatenate([[0], np.flatnonzero(np.diff(rough)) + 1])
    parts = [[float(station[start]), float(rough[start])] for start in starts]
    while len(parts) > MOST_ROUGH:
        ends = [part[0] for part in parts[1:]] + [float(station[-1])]
        lengths = [end - part[0] for end, part in zip(ends, parts, strict=True)]
        shortest = int(np.argmin(lengths))
        if shortest == 0:
            parts[1][0] = parts[0][0]
        del parts[shortest]
        merged = parts[:1]
        for part in parts[1:]:
            if part[1] != merged[-1][1]:
                merged.append(part)
        parts = merged
    return [tuple(part) for part in parts]


def sections(data: Path, options: argparse.Namespace) -> list[dict]:
    ground, cover = np.load(data / "ground.npy"), np.load(data / "cover.npy")
    water = river(ground)
    bed = ground - options.bed_depth * water
    rough = np.where(cover == TREES, options.trees, options.open_land)
    rough[water] = options.channel
    way, along, valley = lines_of(ground)
    tree = cKDTree(valley)
    direction = np.gradient(valley, axis=0)
    direction /= np.hypot(*direction.T)[:, None]

    # Every gauge gets a cross section of its own, so that no level has to be interpolated.
    nearest = {name: int(np.hypot(*(way - place[:2]).T).argmin()) for name, place in GAUGES.items()}
    wanted = set(nearest.values())
    for distance in np.arange(0, along[-1] - 100, SPACING):
        index = int(np.searchsorted(along, distance))
        if min(abs(along[index] - along[other]) for other in wanted) > SPACING / 2:
            wanted.add(index)
    result = []
    for index in sorted(wanted):
        # From the left to the right bank, looking downstream
        across = np.array([direction[index][1], -direction[index][0]])
        offset = np.arange(-WIDEST, WIDEST + 1, CELL)
        x, y = (way[index] + offset[:, None] * across).T
        height = at(bed, x, y)
        _, owner = tree.query(np.stack([x, y], 1))
        # The section ends at high ground, or where another part of the river is nearer
        inside = (x > WEST) & (x < UPSTREAM_EDGE) & (y > SOUTH) & (y < NORTH)
        inside &= (height < HIGHEST) & (np.abs(along[owner] - along[index]) < SPACING)
        centre = len(offset) // 2
        inside[centre - 5 : centre + 6] = True
        parts, _ = ndimage.label(inside)
        chosen = np.flatnonzero(parts == parts[centre])
        x, y, height = x[chosen], y[chosen], height[chosen]
        station = (chosen - chosen[0]) * float(CELL)
        middle = centre - chosen[0]
        wet = at(water, x, y).astype(bool)
        if not wet[middle]:
            middle = int(np.flatnonzero(wet)[np.abs(np.flatnonzero(wet) - middle).argmin()])
        parts, _ = ndimage.label(wet)
        channel = np.flatnonzero(parts == parts[middle])
        left, right = max(channel[0] - 1, 0), min(channel[-1] + 1, len(station) - 1)
        kept = np.union1d(thinned(station, height, MOST_POINTS), [left, right])
        result.append(
            {
                "gauges": [name for name, found in nearest.items() if found == index],
                "along": float(along[index]),
                "ends": [(x[0], y[0]), (x[-1], y[-1])],
                "banks": (station[left], station[right]),
                "middles": [
                    ((x[0] + x[left]) / 2, (y[0] + y[left]) / 2),
                    ((x[-1] + x[right]) / 2, (y[-1] + y[right]) / 2),
                ],
                "points": np.stack([station[kept], height[kept]], 1),
                "rough": rough_parts(station, at(rough, x, y)),
            }
        )
    for up, down in zip(result, result[1:], strict=False):
        channel = down["along"] - up["along"]
        # The flow beside the river cuts its bends, but never by much more than half
        sides = [
            float(np.clip(np.hypot(*np.subtract(one, two)), channel / 2, channel * 2))
            for one, two in zip(up["middles"], down["middles"], strict=True)
        ]
        up["lengths"] = (sides[0], channel, sides[1])
    result[-1]["lengths"] = (0, 0, 0)
    for place in result:
        place["name"] = f"{along[-1] - place['along']:.0f}"
    return result


def table(values, width: int, columns: int) -> str:
    texts = [f"{value:.10g}"[:width].rjust(width) for value in np.ravel(values)]
    rows = ["".join(texts[k : k + columns]) for k in range(0, len(texts), columns)]
    return "".join(row + "\n" for row in rows)


def geometry(places: list[dict], way: np.ndarray) -> str:
    text = "Geom Title=Illinois River, Siloam Springs to Watts\nProgram Version=7.01\n\n"
    text += f"River Reach={RIVER:<16},{REACH:<16}\n"
    text += f"Reach XY= {len(way)} \n{table(way.round(2), 16, 4)}"
    text += f"Rch Text X Y={way[0][0]:.2f},{way[0][1]:.2f}\nReverse River Text= 0 \n\n"
    for place in places:
        points, (left, right) = place["points"].round(2), place["banks"]
        lengths = ",".join(f"{length:.2f}" for length in place["lengths"])
        parts = [(start, value, 0) for start, value in place["rough"]]
        lowest = points[:, 1].min()
        text += f"Type RM Length L Ch R = 1 ,{place['name']:<8},{lengths}\n"
        text += f"XS GIS Cut Line=2\n{table(np.round(place['ends'], 2), 16, 4)}"
        text += f"#Sta/Elev= {len(points)} \n{table(points, 8, 10)}"
        text += f"#Mann= {len(parts)} ,-1 , 0 \n{table(parts, 8, 9)}"
        text += f"Bank Sta={left:g},{right:g}\nXS Rating Curve= 0 ,0\n"
        text += f"XS HTab Starting El and Incr={lowest + 0.1:.2f},0.15, 100 \n"
        text += "XS HTab Horizontal Distribution= 5 , 5 , 5 \nExp/Cntr=0.3,0.1\n\n"
    return text


def build(data: Path, folder: Path, options: argparse.Namespace) -> None:
    start, stop = FLOODS[options.flood]
    places = sections(data, options)
    way, _, _ = lines_of(np.load(data / "ground.npy"))
    inflow = make_inflow(data, options.flood, [GAUGES["siloam"][:2]], False)
    # As for the others: the hourly mean holds during its hour
    flow = np.repeat(inflow.points[0].q_m3s, 4)
    flow = np.append(flow, flow[-1]).round(2)
    folder.mkdir(parents=True)
    blank = ",".join([" " * 16] * 4)
    where = f"Boundary Location={RIVER:<16},{REACH:<16},"
    files = {
        "prj": "Proj Title=Illinois River pilot\nCurrent Plan=p01\nDefault Exp/Contr=0.3,0.1\n"
        "SI Units\nGeom File=g01\nUnsteady File=u01\nPlan File=p01\n"
        "Y Axis Title=Elevation\nX Axis Title(PF)=Main Channel Distance\n"
        "X Axis Title(XS)=Station\nBEGIN DESCRIPTION:\n\nEND DESCRIPTION:\n",
        "g01": geometry(places, way),
        "u01": f"Flow Title={options.flood}\nProgram Version=7.01\nUse Restart= 0 \n"
        f"Initial Flow Loc={RIVER:<16},{REACH:<16},{places[0]['name']:<8},{flow[0]}\n"
        f"{where}{places[0]['name']:<8},{' ' * 8},{blank}\nInterval=15MIN\n"
        f"Flow Hydrograph= {len(flow)} \n{table(flow, 8, 10)}"
        "Stage Hydrograph TW Check=0\n"
        f"Flow Hydrograph Slope= {options.slope} \nDSS Path=\nUse DSS=False\n"
        "Use Fixed Start Time=False\nFixed Start Date/Time=,\nIs Critical Boundary=False\n"
        "Critical Boundary Flow=\n"
        f"{where}{places[-1]['name']:<8},{' ' * 8},{blank}\nFriction Slope={options.slope},0\n",
        "p01": f"Plan Title={options.flood}\nProgram Version=7.01\nShort Identifier=pilot\n"
        f"Simulation Date={start:%d%b%Y,%H%M},{stop:%d%b%Y,%H%M}\n"
        "Geom File=g01\nFlow File=u01\nSubcritical Flow\nK Sum by GR= 0 \n"
        "Std Step Tol= 0.003 \nCritical Tol= 0.003 \nNum of Std Step Trials= 20 \n"
        "Max Error Tol= 0.1 \nFlow Tol Ratio= 0.001 \nSplit Flow NTrial= 30 \n"
        "Friction Slope Method= 1 \nUnsteady Friction Slope Method= 2 \n"
        f"Computation Interval={options.step}\nOutput Interval={OUTPUT_MINUTES}MIN\n"
        f"Instantaneous Interval={OUTPUT_MINUTES}MIN\nMapping Interval={OUTPUT_MINUTES}MIN\n"
        "Run HTab= 1 \nRun UNet= 1 \nRun Sediment= 0 \nRun PostProcess= 1 \nRun WQNet= 0 \n"
        "Run RASMapper= 0 \nUNET Theta= 1 \nUNET Theta Warmup= 1 \nUNET ZTol= 0.006 \n"
        "UNET ZSATol= 0.006 \nUNET QTol=\nUNET MxIter= 20 \nUNET Max Iter WO Improvement= 0 \n"
        "UNET MaxInSteps= 0 \nUNET DtIC= 0 \nUNET DtMin= 0 \nUNET MaxCRTS= 20 \n"
        "UNET WFStab= 2 \nUNET SFStab= 1 \nUNET WFX= 1 \nUNET SFX= 1 \nUNET Gravity= 9.81 \n"
        f"UNET 1D Methodology={options.method}\nUNET D1 Cores= 0 \nDSS File=dss\n",
    }
    for name, text in files.items():
        (folder / f"model.{name}").write_text(text, encoding="ascii", newline="\r\n")
    (folder / "sections.json").write_text(
        json.dumps({name: k for k, place in enumerate(places) for name in place["gauges"]}) + "\n"
    )
    print(f"{len(places)} cross sections, {sum(p['lengths'][1] for p in places) / 1000:.1f} km")


WORK = """
import sys
from ras_commander import RasPreprocess, RasPrj, init_ras_project
project = RasPrj()
init_ras_project(sys.argv[1], ras_version=sys.argv[2], ras_object=project, accept_tcu=True,
                 load_results_summary=False, load_hdf_metadata=False, hide_intro=True)
done = RasPreprocess.preprocess_plan("01", ras_object=project, max_wait=300,
                                     clear_existing=True, fix_line_endings=True)
print(done)
sys.exit(0 if done else 1)
"""
START = r"""
set -e
cp -r /runtime/wine-seed/prefix /tmp/prefix
export WINEPREFIX=/tmp/prefix HOME=/tmp
cp /job/work.py /tmp/prefix/drive_c/work.py
mkdir /tmp/prefix/drive_c/model
cp /job/model.* /tmp/prefix/drive_c/model
xvfb-run -a -s "-screen 0 1024x768x24" wine 'C:\Python311\python.exe' 'C:\work.py' \
  'C:\model\model.prj' "$PROGRAM"
cp /tmp/prefix/drive_c/model/model.* /job/
"""
ENGINE = "cd /job && LD_LIBRARY_PATH=$(find /opt/hecras-runtime/engine/libs -type d | paste -sd:)"
ENGINE += " exec /opt/hecras-runtime/engine/RasUnsteady model.p01.tmp.hdf x01"


def in_container(folder: Path, image: str, command: str, log: str, threads: int) -> float:
    """Returns how many seconds it took."""
    options = ["--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}"]
    options += ["-e", f"PROGRAM={PROGRAM}", "-e", f"OMP_NUM_THREADS={threads}"]
    options += ["-v", f"{folder.resolve()}:/job", "--entrypoint", "bash"]
    fetch_image(image)
    begin = time.monotonic()
    with (folder / log).open("w") as file:
        subprocess.run(
            ["docker", "run", *options, image, "-c", command],
            stdout=file,
            stderr=subprocess.STDOUT,
            check=True,
        )
    return time.monotonic() - begin


def run(folder: Path, threads: int) -> tuple[float, float]:
    """Returns the seconds of the solver, and of the Windows program before it."""
    (folder / "work.py").write_text(WORK)
    before = in_container(folder, PREPARE, START, "prepare.log", threads)
    result = folder / "model.p01.tmp.hdf"
    with h5py.File(result, "a") as file:
        if "Results" in file:  # the solver refuses a file that has any
            del file["Results"]
    solver = in_container(folder, SOLVE, ENGINE, "run.log", threads)
    if "Finished Unsteady Flow Simulation" not in (folder / "run.log").read_text("latin-1"):
        raise SystemExit("HEC-RAS did not finish. See run.log.")
    return solver, before


def judge(data: Path, folder: Path, options: argparse.Namespace, runtime: float) -> dict:
    where = json.loads((folder / "sections.json").read_text())
    with h5py.File(folder / "model.p01.tmp.hdf") as file:
        block = file["Results/Unsteady/Output/Output Blocks/Base Output/Unsteady Time Series"]
        stamps = [text.decode() for text in block["Time Date Stamp"][:]]
        level = block["Cross Sections/Water Surface"][:]
        flow = block["Cross Sections/Flow"][:]
    seconds = np.array([(when(text) - FLOODS[options.flood][0]).total_seconds() for text in stamps])
    levels = {name: level[:, k] for name, k in where.items()}
    return score(data, folder, options.flood, seconds, levels, flow[:, where["watts"]], runtime)


def when(text: str) -> datetime:
    """HEC-RAS can write midnight as 24:00:00."""
    day, clock = text.split()
    late = clock.startswith("24")
    time_ = datetime.strptime(f"{day} {'00' + clock[2:] if late else clock}", "%d%b%Y %H:%M:%S")
    return time_ + timedelta(days=late)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path, help="folder that fetch.py filled")
    parser.add_argument("folder", type=Path, help="new folder for this run")
    parser.add_argument("--flood", choices=FLOODS, default="2022-05")
    add_model_options(parser)
    parser.add_argument("--threads", type=int, default=os.cpu_count())
    parser.add_argument("--step", default="30SEC", help="time step, in the words of HEC-RAS")
    parser.add_argument(
        "--method", choices=["Finite Volume", "Finite Difference"], default="Finite Volume"
    )
    parser.add_argument(
        "--accept-terms", action="store_true", required=True, help="you accept those of HEC-RAS"
    )
    options = parser.parse_args()
    build(options.data, options.folder, options)
    solver, before = run(options.folder, options.threads)
    show(judge(options.data, options.folder, options, solver))
    print(f"Making the files for the run took {before:.0f} seconds more.")


if __name__ == "__main__":
    main()

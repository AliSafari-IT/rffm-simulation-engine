"""Run the pilot with LISFLOOD-FP instead of SFINCS, from the same cells, and judge it alike.

    python lisflood.py data runs/lisflood --program path/to/lisflood
    python lisflood.py data runs/lisflood-2025 --program path/to/lisflood --flood 2025-04

LISFLOOD-FP is not part of this repository. README.md says where to get it and how to build it.
The model has one height and one roughness per cell, so compare it with ``pilot.py --one-height``.
"""

import argparse
import json
import os
import subprocess
import time
from datetime import timedelta
from pathlib import Path

import numpy as np
from fetch import FLOODS, SOUTH, WEST
from pilot import (
    GAUGES,
    SECTION,
    add_model_options,
    make_inflow,
    make_model,
    score,
    show,
)

HIGH = -9999  # LISFLOOD-FP makes a wall of cells without a value


def read_cells(folder: Path, shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Bed, roughness and mask of the SFINCS model, southern row first."""
    order = np.fromfile(folder / "sfincs.ind", "<i4")[1:] - 1
    result = []
    for name, kind, empty in (("dep", "<f4", HIGH), ("man", "<f4", HIGH), ("msk", "u1", 0)):
        flat = np.full(shape[0] * shape[1], empty, kind)
        flat[order] = np.fromfile(folder / f"sfincs.{name}", kind)
        result.append(flat.reshape(shape, order="F"))
    return tuple(result)


def write_grid(path: Path, values: np.ndarray, size: int) -> None:
    rows, columns = values.shape
    head = f"ncols {columns}\nnrows {rows}\nxllcorner {WEST}\nyllcorner {SOUTH}\n"
    head += f"cellsize {size}\nNODATA_value {HIGH}\n"
    with path.open("w") as file:
        file.write(head)
        np.savetxt(file, values[::-1], fmt="%.4f")


def build(data: Path, folder: Path, options: argparse.Namespace) -> None:
    start, stop = FLOODS[options.flood]
    options.one_height = True
    cells = make_model(data, folder / "cells", options, start, stop)
    size = options.cell
    shape = (int(6500 // size), int(9000 // size))
    bed, rough, mask = read_cells(folder / "cells", shape)
    write_grid(folder / "bed.asc", bed, size)
    write_grid(folder / "rough.asc", rough, size)

    inflow = make_inflow(data, options.flood, cells, options.side_streams)
    borders = [f"P {point.x} {point.y} QVAR {point.name}\n" for point in inflow.points]
    edge = SOUTH + np.flatnonzero(mask[:, 0] == 5) * size
    borders.append(f"W {edge.min()} {edge.max() + size} FREE {options.slope}\n")
    (folder / "run.bci").write_text("".join(borders))

    # As for SFINCS: the hourly mean holds during its hour and changes within a second. A point
    # takes the flow per metre of the width of its cell.
    lines = [f"{inflow.title}\n"]
    for point in inflow.points:
        lines.append(f"{point.name}\n{2 * len(point.q_m3s)} seconds\n")
        for hour, flow in enumerate(point.q_m3s):
            lines.append(f"{flow / size:.7g} {hour * 3600 + (hour > 0)}\n")
            lines.append(f"{flow / size:.7g} {(hour + 1) * 3600}\n")
    (folder / "run.bdy").write_text("".join(lines))

    places = [line.split() for line in (folder / "cells/sfincs.obs").read_text().splitlines()]
    stages = [f"{x} {y}\n" for x, y, _ in places]
    (folder / "run.stage").write_text(f"{len(stages)}\n" + "".join(stages))
    beds = {
        json.loads(name): float(
            bed[int((float(y) - SOUTH) // size), int((float(x) - WEST) // size)]
        )
        for x, y, name in places
    }
    (folder / "beds.json").write_text(json.dumps(beds) + "\n")
    (folder / "cell.json").write_text(f"{size}\n")
    # The flow to the west through the whole valley at Watts. The line starts at its north end.
    (x, south), (_, north) = SECTION
    (folder / "run.gauge").write_text(f"1\n{x} {north - 1} W {north - south}\n")
    settings = {
        "resroot": "run",
        "dirroot": "results",
        "DEMfile": "bed.asc",
        "manningfile": "rough.asc",
        "bcifile": "run.bci",
        "bdyfile": "run.bdy",
        "stagefile": "run.stage",
        "gaugefile": "run.gauge",
        "sim_time": int((stop - start) / timedelta(seconds=1)),
        "initial_tstep": 10,  # also the longest step; the solver takes shorter ones by itself
        "massint": 900,
        "saveint": 999999,
    }
    text = "".join(f"{key} {value}\n" for key, value in settings.items())
    (folder / "run.par").write_text(text + "acceleration\n")


def run(folder: Path, program: Path, threads: int) -> float:
    """Returns how many seconds it took."""
    begin = time.monotonic()
    with (folder / "run.log").open("w") as log:
        subprocess.run(
            [str(program.resolve()), "-v", "run.par"],
            cwd=folder,
            env={**os.environ, "OMP_NUM_THREADS": str(threads)},
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    return time.monotonic() - begin


def rows_of(path: Path, columns: int) -> np.ndarray:
    """The rows of numbers in a table of LISFLOOD-FP, without the text above them."""
    rows = []
    for line in path.read_text().splitlines():
        try:
            row = [float(value) for value in line.split()]
        except ValueError:
            continue
        if len(row) == columns:
            rows.append(row)
    return np.array(rows)


def judge(data: Path, folder: Path, options: argparse.Namespace, runtime: float) -> dict:
    # The table gives depths, and also holds the bed in its text above.
    depths = rows_of(folder / "results/run.stage", 1 + len(GAUGES))
    flow = rows_of(folder / "results/run.discharge", 2)
    beds = json.loads((folder / "beds.json").read_text())
    levels = {name: depths[:, 1 + n] + beds[name] for n, name in enumerate(beds)}
    flows = np.interp(depths[:, 0], flow[:, 0], flow[:, 1])
    return score(data, folder, options.flood, depths[:, 0], levels, flows, runtime)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path, help="folder that fetch.py filled")
    parser.add_argument("folder", type=Path, help="new folder for this run")
    parser.add_argument("--program", type=Path, required=True, help="the built lisflood program")
    parser.add_argument("--flood", choices=FLOODS, default="2022-05")
    add_model_options(parser)
    parser.add_argument("--side-streams", action="store_true", help="add 11 %% flow, by area")
    parser.add_argument("--threads", type=int, default=os.cpu_count())
    options = parser.parse_args()
    build(options.data, options.folder, options)
    runtime = run(options.folder, options.program, options.threads)
    show(judge(options.data, options.folder, options, runtime))


if __name__ == "__main__":
    main()

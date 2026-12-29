"""The command ``rffm-flood``."""

import argparse
import sys
from pathlib import Path

from . import sfincs
from .inflow import FloodError, Inflow, from_wetspa


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rffm-flood", description="Hands the river flow of WetSpa to a flood model."
    )
    steps = parser.add_subparsers(dest="step", required=True)

    step = steps.add_parser("inflow", help="make an inflow file from a finished WetSpa run")
    step.add_argument("run", type=Path, help="output folder of the run, with run.json")
    step.add_argument("--crs", required=True, help="of the WetSpa grids, such as EPSG:32615")
    step.add_argument(
        "--gauge", action="append", default=[], help="repeat for more gauges; default: all of them"
    )
    step.add_argument("--grids", type=Path, help="folder of the grids, if moved after the run")
    step.add_argument("-o", "--output", type=Path, required=True, help="the inflow file to write")

    step = steps.add_parser("sfincs", help="add an inflow file to a SFINCS model")
    step.add_argument("inflow", type=Path, help="file that rffm-flood inflow wrote")
    step.add_argument("model", type=Path, help="folder of the model, with sfincs.inp")

    arguments = parser.parse_args(argv)
    try:
        if arguments.step == "inflow":
            _inflow(arguments)
        else:
            _sfincs(arguments)
    except FloodError as problem:
        return _error(str(problem))
    except OSError as problem:
        return _error(f"{problem.strerror}: {problem.filename}")
    return 0


def _inflow(arguments: argparse.Namespace) -> None:
    inflow = from_wetspa(arguments.run, arguments.crs, arguments.gauge, arguments.grids)
    inflow.save(arguments.output)
    print(f"{inflow.start} to {inflow.end}, steps of {inflow.dt_hours} h, {inflow.crs}")
    for point in inflow.points:
        print(
            f"{point.name}: x {point.x:.0f}, y {point.y:.0f}, {point.area_km2:g} km2, "
            f"highest flow {max(point.q_m3s):.3g} m3/s"
        )


def _sfincs(arguments: argparse.Namespace) -> None:
    inflow = sfincs.place(Inflow.load(arguments.inflow), sfincs.read_about(arguments.model))
    written = sfincs.write(inflow, arguments.model)
    print(f"Inflow from {written.start} to {written.stop}:")
    for name, volume in written.volumes_m3.items():
        print(f"{name}: {volume:.4g} m3")


def _error(message: str) -> int:
    print(f"rffm-flood: error: {message}", file=sys.stderr)
    return 1

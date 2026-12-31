"""Run the three solvers on both floods, one after the other, and put their scores in a table.

    python compare.py data runs/compare --lisflood path/to/lisflood --accept-hecras-terms

A run that has finished before is not repeated, and one that did not finish starts again. All runs
take about 40 minutes on 4 cores. Do nothing else on the computer meanwhile, as the times count.
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from fetch import FLOODS
from lisflood import HIGH, read_cells, rows_of
from netCDF4 import Dataset

HERE = Path(__file__).parent
WOODS = ("0.16", "0.10")
WET = 0.1  # m, a cell counts as flooded above this depth


def jobs(options: argparse.Namespace) -> dict[str, list[str]]:
    lisflood = ["lisflood.py", "--program", str(options.lisflood.resolve())]
    hecras = ["hecras.py", "--accept-terms"]
    result = {}
    for flood in FLOODS:
        for woods in WOODS:
            more = ["--flood", flood, "--trees", woods]
            result[f"sfincs-{woods}-{flood}"] = ["pilot.py", *more]
            result[f"sfincs-one-height-{woods}-{flood}"] = ["pilot.py", "--one-height", *more]
            result[f"lisflood-{woods}-{flood}"] = [*lisflood, *more]
            if options.accept_hecras_terms:
                result[f"hecras-{woods}-{flood}"] = [*hecras, *more]
    return result


def flooded(runs: Path, end: str) -> dict:
    """Area that SFINCS and LISFLOOD-FP flood, in km2, on the same cells with one height each."""
    sfincs, lisflood = runs / f"sfincs-one-height-{end}", runs / f"lisflood-{end}"
    with Dataset(sfincs / "sfincs_map.nc") as file:
        highest = np.ma.filled(file["zsmax"][:], np.nan).max(axis=0)
    bed, _, mask = read_cells(sfincs, highest.shape)
    one = (mask > 0) & (np.nan_to_num(highest, nan=HIGH) - bed > WET)
    two = (rows_of(lisflood / "results/run.max", mask.shape[1])[::-1] > WET) & (mask > 0)
    size = float(json.loads((lisflood / "cell.json").read_text()))
    area = size**2 / 1e6
    return {
        "sfincs_km2": round(float(one.sum() * area), 2),
        "lisflood_km2": round(float(two.sum() * area), 2),
        "both_of_either": round(float((one & two).sum() / (one | two).sum()), 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path, help="folder that fetch.py filled")
    parser.add_argument("runs", type=Path, help="folder for all the runs")
    parser.add_argument("--lisflood", type=Path, required=True, help="the built program")
    parser.add_argument(
        "--accept-hecras-terms", action="store_true", help="without this, HEC-RAS is left out"
    )
    options = parser.parse_args()
    options.runs.mkdir(parents=True, exist_ok=True)
    data, runs = options.data.resolve(), options.runs.resolve()
    result = {"runs": {}, "flooded_area": {}}
    for name, (script, *more) in jobs(options).items():
        scores = runs / name / "scores.json"
        if not scores.exists():
            print(name, flush=True)
            if (runs / name).exists():  # an earlier try that did not finish
                shutil.rmtree(runs / name)
            command = [sys.executable, script, str(data), str(runs / name), *more]
            subprocess.run(command, cwd=HERE, check=True, stdout=subprocess.DEVNULL)
        result["runs"][name] = json.loads(scores.read_text())
    for flood in FLOODS:
        for woods in WOODS:
            result["flooded_area"][f"{woods}-{flood}"] = flooded(runs, f"{woods}-{flood}")
    (runs / "compare.json").write_text(json.dumps(result, indent=1) + "\n")

    print("| Run | Lake Frances | Watts | Hours late at Watts | Seconds |\n|---|---|---|---|---|")
    for name, scores in result["runs"].items():
        cells = [
            f"{s['peak_simulated'] - s['peak_measured']:+.2f} ({s['rmse']:.2f})"
            for s in (scores["frances"], scores["watts"])
        ]
        late = scores["watts"]["peak_hours_late"]
        print(f"| {name} | {' | '.join(cells)} | {late:+.1f} | {scores['run']['seconds']} |")
    print(json.dumps(result["flooded_area"], indent=1))


if __name__ == "__main__":
    main()

"""From rainfall to water depth on an artificial river, with the real WetSpa and SFINCS.

Skipped unless rffm-wetspa is installed, RFFM_WETSPA_BIN is the compiled model, and
RFFM_SFINCS_IMAGE is a Docker image of SFINCS. Needs the extra "sfincs".
"""

import os
import subprocess
from pathlib import Path

import pytest

from rffm_simulation_engine.flood.cli import main
from rffm_simulation_engine.flood.inflow import Inflow
from rffm_simulation_engine.flood.sfincs import write

IMAGE = os.environ.get("RFFM_SFINCS_IMAGE")

pytestmark = pytest.mark.skipif(
    not (IMAGE and os.environ.get("RFFM_WETSPA_BIN")),
    reason="needs RFFM_SFINCS_IMAGE and RFFM_WETSPA_BIN",
)

CELL = 200.0
COLUMNS, ROWS = 120, 90
WEST, SOUTH = 150000.0, 200000.0  # corner of the synthetic basin
ACROSS = 60  # column of the main river
LAKE = 10  # the last row of the lake; the valley starts there


def bed(column: int, row: int) -> float:
    """A valley that falls to the south, with a lake without an exit at its end."""
    return 10 + 0.05 * max(row - LAKE, 0) + 0.02 * abs(column - ACROSS)


def write_model(folder: Path) -> None:
    folder.mkdir()
    lines = [" ".join(f"{bed(m, n):.3f}" for m in range(COLUMNS)) for n in range(ROWS)]
    (folder / "sfincs.dep").write_text("\n".join(lines) + "\n")
    (folder / "sfincs.msk").write_text((" ".join(["1"] * COLUMNS) + "\n") * ROWS)
    settings = {
        "mmax": COLUMNS,
        "nmax": ROWS,
        "dx": CELL,
        "dy": CELL,
        "x0": WEST,
        "y0": SOUTH,
        "epsg": 32631,
        "tref": "20011001 000000",
        "tstart": "20011001 000000",
        "tstop": "20011009 000000",
        "depfile": "sfincs.dep",
        "mskfile": "sfincs.msk",
        "inputformat": "asc",
        "outputformat": "net",
        "manning": 0.04,
        "huthresh": 0.001,
        "zsini": 0,
        "dtmapout": 86400,
        "dthisout": 3600,
        "store_river_discharge": 1,
    }
    text = "".join(f"{key} = {value}\n" for key, value in settings.items())
    (folder / "sfincs.inp").write_text(text)


def test_no_water_is_lost_between_the_models(tmp_path: Path) -> None:
    # Imported here, so that the other tests do not need them. When they are missing, this fails.
    from netCDF4 import Dataset
    from rffm_wetspa.runner import run
    from rffm_wetspa.synthetic import make_basin

    basin = make_basin(tmp_path / "basin", nsteps=240, dt_hours=1, layout="nested", cellsize=1000.0)
    run(basin.config)
    file = tmp_path / "inflow.json"
    chosen = ["--gauge", "west", "--gauge", "east"]
    output = str(basin.root / "output")
    assert main(["inflow", output, "--crs", "EPSG:32631", *chosen, "-o", str(file)]) == 0

    folder = tmp_path / "flood"
    write_model(folder)
    entered = write(Inflow.load(file), folder).volumes_m3
    user = f"{os.getuid()}:{os.getgid()}"
    command = ["docker", "run", "--rm", "--user", user, "-v", f"{folder}:/data", str(IMAGE)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "arning" not in done.stdout, done.stdout

    with Dataset(folder / "sfincs_his.nc") as data:
        # The flow that SFINCS used, every hour, against the volumes that were handed over.
        used = data["river_discharge"][:]
        assert list(used[1:].sum(axis=0) * 3600) == pytest.approx(list(entered.values()), rel=0.01)
    with Dataset(folder / "sfincs_map.nc") as data:
        level = data["zs"][-1]
        ground = data["zb"][:]
        depth = (level - ground).filled(0)
    assert depth.sum() * CELL**2 == pytest.approx(sum(entered.values()), rel=0.01)
    # The rivers carried most of it to the lake, which is deepest in the middle.
    assert depth[: LAKE + 1].sum() > depth.sum() / 2
    row, column = divmod(int(depth.argmax()), COLUMNS)
    assert row <= LAKE and column == ACROSS

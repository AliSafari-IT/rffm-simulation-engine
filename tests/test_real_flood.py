"""From rainfall to water depth on an artificial river, with the real WetSpa and SFINCS.

Skipped unless rffm-wetspa is installed, RFFM_WETSPA_BIN is the compiled model, and
RFFM_SFINCS_IMAGE is a Docker image of SFINCS. Needs the extra "sfincs".
"""

import json
import os
import subprocess
import time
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


def test_the_same_chain_through_the_common_interface(tmp_path: Path) -> None:
    """Rainfall, WetSpa, SFINCS and the flood map, as the runner does it."""
    from rffm_wetspa.synthetic import make_basin

    from rffm_simulation_engine.solvers import RunConfig, adapter_for, execute

    def carry_out(name: str, **config: object):
        folder = tmp_path / name
        folder.mkdir()
        run = RunConfig.model_validate({"solver": name, "title": "Chain"} | config)
        adapter = adapter_for(run)(run, tmp_path, folder)
        return adapter, execute(adapter, every=1)

    make_basin(tmp_path / "basin", nsteps=240, dt_hours=1, layout="nested", cellsize=1000.0)
    # So short a record of the made-up measured flow is constant, and WetSpa cannot score that.
    settings = tmp_path / "basin/config.json"
    basin = json.loads(settings.read_text()) | {"obs_discharge_file": None}
    for gauge in basin["gauges"]:
        gauge["obs_file"] = None
    settings.write_text(json.dumps(basin))
    carry_out(
        "wetspa",
        domain={"path": "basin/config.json", "crs": "EPSG:32631"},
        options={"inflow_gauges": ["west", "east"]},
    )
    write_model(tmp_path / "flood")
    boundary = {"type": "inflow_file", "path": "wetspa/inflow.json"}
    adapter, outputs = carry_out("sfincs", domain={"path": "flood"}, boundaries=[boundary])
    assert outputs.summary["inflow_million_m3"] > 0
    assert outputs.summary["flooded_area_km2"] > 0
    results = tmp_path / "results.json"
    adapter.pack_results(results, observed=False)
    flood = json.loads(results.read_text())
    assert flood["format"] == "rffm-flood-map"
    assert flood["depth"]["west"] < flood["depth"]["east"]
    names = [point["name"] for point in flood["inflow"]["points"]]
    assert names == ["west", "east"]


def test_docker_stops_with_the_run(tmp_path: Path) -> None:
    from rffm_simulation_engine.solvers import RunConfig, SfincsAdapter

    write_model(tmp_path / "flood")
    period = {"start": "2001-01-01T00:00", "end": "2001-12-31T00:00"}
    run = RunConfig(solver="sfincs", title="Long", domain={"path": "flood"}, time=period)
    (tmp_path / "run").mkdir()
    adapter = SfincsAdapter(run, tmp_path, tmp_path / "run")
    adapter.prepare()
    adapter.run()
    deadline = time.monotonic() + 60
    while adapter.status().progress.step == "reading" and time.monotonic() < deadline:
        time.sleep(0.2)
    assert adapter.status().state == "running"
    adapter.cancel()
    assert adapter.status().state == "cancelled"
    command = ["docker", "ps", "--quiet", "--filter", f"name={adapter._container}"]
    assert subprocess.run(command, capture_output=True, text=True).stdout == ""


def test_flow_and_water_level_of_a_run(tmp_path: Path) -> None:
    """Without WetSpa: a river that rises, and a sea level at the southern edge that rises later."""
    from netCDF4 import Dataset

    from rffm_simulation_engine.solvers import RunConfig, SfincsAdapter, execute

    write_model(tmp_path / "flood")
    rows = [" ".join(["2" if row == 0 else "1"] * COLUMNS) for row in range(ROWS)]
    (tmp_path / "flood/sfincs.msk").write_text("\n".join(rows) + "\n")
    (tmp_path / "q.csv").write_text(
        "time,value\n2001-10-01T00:00,20\n2001-10-01T06:00,80\n2001-10-03T00:00,80\n"
    )
    # The ground at the edge is 10 m and higher.
    (tmp_path / "sea.csv").write_text(
        "time,value\n2001-10-01T00:00,10.5\n2001-10-01T12:00,10.5\n2001-10-03T00:00,12.5\n"
    )
    middle = WEST + (ACROSS + 0.5) * CELL
    river = {"type": "discharge", "name": "river", "at": [middle, SOUTH + 80.5 * CELL]}
    sea = {"type": "water_level", "name": "sea", "at": [middle, SOUTH - CELL]}
    run = RunConfig(
        solver="sfincs",
        title="Both ends",
        domain={"path": "flood"},
        boundaries=[river | {"path": "q.csv"}, sea | {"path": "sea.csv"}],
        time={"start": "2001-10-01T00:00", "end": "2001-10-02T12:00"},
    )
    (tmp_path / "run").mkdir()
    adapter = SfincsAdapter(run, tmp_path, tmp_path / "run")
    outputs = execute(adapter, every=1)
    entered = (6 * 50 + 30 * 80) * 3600
    assert outputs.summary["inflow_million_m3"] == pytest.approx(entered / 1e6, rel=1e-3)
    with Dataset(tmp_path / "run/model/sfincs_his.nc") as data:
        used = data["river_discharge"][:, 0]
    assert list(used[[0, 3, 6, 36]]) == pytest.approx([20, 50, 80, 80], rel=0.02)
    with Dataset(tmp_path / "run/model/sfincs_map.nc") as data:
        # Between 10.5 at noon of the first day and 12.5 a day and a half later
        level = 10.5 + 2 * 24 / 36
        assert float(data["zsmax"][0, 0, ACROSS]) == pytest.approx(level, abs=0.02)

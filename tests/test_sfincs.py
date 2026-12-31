"""SFINCS behind the common interface, with a stand-in for its program."""

import base64
import json
import math
import struct
import sys
import zlib
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi

from rffm_simulation_engine.flood.inflow import Inflow, Point
from rffm_simulation_engine.flood.sfincs import read_settings
from rffm_simulation_engine.runner import work
from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.basins import find_basins
from rffm_simulation_engine.runner.settings import Settings, SettingsError, _sfincs_command
from rffm_simulation_engine.runner.work import Runner
from rffm_simulation_engine.solvers import (
    ErrorCode,
    RunConfig,
    SfincsAdapter,
    SolverError,
    execute,
    sfincs,
)

pytest.importorskip("netCDF4")
pytest.importorskip("pyproj")

COLUMNS, ROWS = 6, 4
DEEP = (4, 1)  # column and row of the deepest cell

# Water of 2 m in one cell, 1 m in another and a film of 1 cm in a third. The setting "fake" is one
# that SFINCS does not have.
FAKE_SFINCS = f"""#!{sys.executable}
import sys, time
import numpy as np
from netCDF4 import Dataset, stringtochar
settings = dict(line.replace(" ", "").strip().split("=") for line in open("sfincs.inp"))
fake = settings.get("fake", "")
print("   0% complete,       - s remaining ...", flush=True)
print("  40% complete,     7.6 s remaining ...", flush=True)
if fake == "slow":
    time.sleep(60)
if fake == "error":
    print("Error   : Problem reading file sfincs.dep")
    sys.exit(2)
if fake == "unstable":
    print("Error! Minimum time step of .0010 s reached ! Simulation stopped.")
    sys.exit(1)
if fake == "silent":
    sys.exit(0)
if fake != "empty":
    with Dataset("sfincs_map.nc", "w") as file:
        for name, size in (("timemax", 1), ("n", {ROWS}), ("m", {COLUMNS})):
            file.createDimension(name, size)
        depth = np.ma.masked_all((1, {ROWS}, {COLUMNS}))
        depth[0, {DEEP[1]}, {DEEP[0]}], depth[0, 1, 3], depth[0, 1, 2] = 2, 1, 0.01
        names = ["hmax", "zsmax"] + ["vmax"] * ("storevelmax" in settings)
        for name in names:
            file.createVariable(name, "f4", ("timemax", "n", "m"), fill_value=-99999)[:] = depth
    with Dataset("sfincs_his.nc", "w") as file:
        for name, size in (("time", 3), ("stations", 2), ("crs", 1), ("length", 8)):
            file.createDimension(name, size)
        def put(name, kind, dimensions, values):
            file.createVariable(name, kind, dimensions, fill_value=False)[:] = values
        put("time", "f4", ("time",), [0, 3600, 7200])
        names = np.array(["mill", "dry"], "S8")
        put("station_name", "S1", ("stations", "length"), stringtochar(names))
        put("point_x", "f4", ("stations",), [500150, 500250])
        put("point_y", "f4", ("stations",), [5600150, 5600150])
        put("point_zs", "f4", ("time", "stations"), [[1, np.nan], [3.456, np.nan], [2, np.nan]])
        names = np.array(["bridge"], "S8")
        put("crosssection_name", "S1", ("crs", "length"), stringtochar(names))
        put("crosssection_discharge", "f4", ("time", "crs"), [[-1], [-9.5], [-2]])
print(" 100% complete,     0.0 s remaining ...")
print("---------- Simulation finished -----------")
"""


@pytest.fixture
def program(tmp_path: Path) -> str:
    path = tmp_path / "fake-sfincs"
    path.write_text(FAKE_SFINCS)
    path.chmod(0o755)
    return str(path)


def change_model(workspace: Path, **changes: object) -> None:
    settings = {"mmax": COLUMNS, "nmax": ROWS, "dx": 100, "dy": 100, "x0": 500000, "y0": 5600000}
    settings |= {"epsg": 32631, "tref": "20210714 000000", "inputformat": "asc"}
    settings |= {"tstart": "20210714 000000", "tstop": "20210714 020000", "mskfile": "sfincs.msk"}
    settings |= changes
    lines = [f"{key} = {value}" for key, value in settings.items() if value is not None]
    (workspace / "flood/sfincs.inp").write_text("\n".join(lines) + "\n")


def about(workspace: Path, **changes: object) -> None:
    places = {"upstream": [[500050, 5600050], [500050, 5600150]]}
    data = {"title": "Mill creek", "vertical_datum": "TAW", "inflow": places} | changes
    (workspace / "flood/rffm-flood.json").write_text(json.dumps(data))


@pytest.fixture(autouse=True)
def flood(workspace: Path) -> None:
    """A flood model of 6 x 4 cells of 100 m, and flow for it."""
    (workspace / "flood").mkdir()
    change_model(workspace)
    about(workspace)
    (workspace / "flood/sfincs.msk").write_text(("1 " * COLUMNS + "\n") * ROWS)
    # The gauge itself is far from the flood model, as in a coarse hydrological model.
    flow = [Point("upstream", 1, 1, 9.5, [float(hour) for hour in range(48)])]
    start = datetime(2021, 7, 13)
    inflow = Inflow("Storm", "WetSpa 2.0.0 (semi)", "EPSG:32631", start, 1, flow)
    inflow.save(workspace / "basin/inflow.json")


def config(**changes: object) -> RunConfig:
    boundary = {"type": "inflow_file", "path": "basin/inflow.json"}
    data = {"solver": "sfincs", "title": "Flood", "domain": {"path": "flood"}}
    return RunConfig.model_validate(data | {"boundaries": [boundary]} | changes)


@pytest.fixture
def start(workspace: Path, tmp_path: Path, program: str):
    (tmp_path / "run").mkdir()

    def make(**changes: object) -> SfincsAdapter:
        return SfincsAdapter(config(**changes), workspace, tmp_path / "run", program)

    return make


def pixels(depth: dict) -> list[bytes]:
    """The rows of the picture, read without the code that wrote it."""
    data = base64.b64decode(depth["image"].removeprefix("data:image/png;base64,"))
    width, height, bits, kind = struct.unpack(">IIBB", data[16:26])
    assert (bits, kind) == (8, 0)
    length = struct.unpack(">I", data[33:37])[0]
    lines = zlib.decompress(data[41 : 41 + length])
    return [lines[r * (width + 1) + 1 : (r + 1) * (width + 1)] for r in range(height)]


def value_at(depth: dict, x: float, y: float) -> int:
    """The grey value at a place, found in the same way as on the website."""
    from pyproj import Transformer

    lon, lat = Transformer.from_crs(32631, 4326, always_xy=True).transform(x, y)
    rows = pixels(depth)

    def mercator(degrees: float) -> float:
        return math.log(math.tan(math.pi / 4 + math.radians(degrees) / 2))

    across = (lon - depth["west"]) / (depth["east"] - depth["west"])
    top, bottom = mercator(depth["north"]), mercator(depth["south"])
    down = (top - mercator(lat)) / (top - bottom)
    return rows[int(down * len(rows))][int(across * len(rows[0]))]


def test_a_run_from_flow_to_flood_map(start, tmp_path: Path) -> None:
    velocity = {"type": "map", "variable": "velocity", "statistic": "max"}
    adapter = start(outputs=[velocity], options={"alpha": 0.4})
    seen = []
    outputs = execute(adapter, seen.append, every=0.05)
    assert seen[-1].progress.done == 100
    assert [file.name for file in outputs.files] == [
        "water_level",
        "discharge",
        "water_depth_max",
        "velocity_max",
        "sfincs_map",
        "sfincs_his",
        "settings",
    ]
    assert all((tmp_path / "run" / file.path).stat().st_size for file in outputs.files)
    # 24 and 25 m3/s for an hour each
    assert outputs.summary["inflow_million_m3"] == pytest.approx(49 * 3600 / 1e6, abs=1e-3)
    assert outputs.summary["flooded_area_km2"] == 0.02
    assert (outputs.summary["max_depth_m"], outputs.summary["max_q_bridge_m3s"]) == (2, 9.5)

    model = tmp_path / "run/model"
    settings = read_settings((model / "sfincs.inp").read_text())
    assert (settings["alpha"], settings["dtmaxout"], settings["storehmean"]) == ("0.4", "7200", "1")
    # Half of the flow of the gauge at each of its two places
    assert (model / "wetspa.dis").read_text().splitlines()[0] == "0 12 12"
    assert len((model / "wetspa.src").read_text().splitlines()) == 2
    grid = (model / "water_depth_max.asc").read_text().splitlines()
    assert grid[0] == "ncols 6" and grid[6 + ROWS - 1 - DEEP[1]].split()[DEEP[0]] == "2"
    levels = (model / "water_level.csv").read_text().splitlines()
    assert levels[2] == "2021-07-14T01:00:00,3.456,"

    adapter.pack_results(tmp_path / "results.json", observed=True)
    results = json.loads((tmp_path / "results.json").read_text())
    assert (results["format"], results["vertical_datum"]) == ("rffm-flood-map", "TAW")
    assert results["inflow"]["points"] == [{"name": "upstream", "q_m3s": [24, 25]}]
    assert results["inflow"]["start"] == "2021-07-14T00:00"
    assert [gauge["peak_simulated_m"] for gauge in results["gauges"]] == [3.46, None]
    assert value_at(results["depth"], 500450, 5600150) == 40  # 2 m
    assert value_at(results["depth"], 500350, 5600150) == 20  # 1 m


def test_a_rotated_grid(start, workspace: Path, tmp_path: Path) -> None:
    change_model(workspace, rotation=30, dy=50)
    about(workspace, inflow={"upstream": [[500030, 5600050]]})
    adapter = start()
    outputs = execute(adapter, every=0.05)
    assert "water_depth_max" not in [file.name for file in outputs.files]
    adapter.pack_results(tmp_path / "results.json", observed=False)
    results = json.loads((tmp_path / "results.json").read_text())
    along, across, turn = 100 * (DEEP[0] + 0.5), 50 * (DEEP[1] + 0.5), math.radians(30)
    x = 500000 + along * math.cos(turn) - across * math.sin(turn)
    y = 5600000 + along * math.sin(turn) + across * math.cos(turn)
    assert value_at(results["depth"], x, y) == 40


def test_the_period_of_a_run(start, workspace: Path, tmp_path: Path) -> None:
    period = {"start": "2021-07-13T05:00", "end": "2021-07-13T09:00"}
    start(time=period).prepare()
    settings = read_settings((tmp_path / "run/model/sfincs.inp").read_text())
    assert settings["tstart"] == settings["tref"] == "20210713 050000"
    # The source keeps its own period.
    assert "tstart = 20210714 000000" in (workspace / "flood/sfincs.inp").read_text()


def test_tref_stays_when_other_files_count_from_it(start, workspace: Path, tmp_path: Path) -> None:
    (workspace / "flood/sea.bzs").write_text("0 1\n")
    change_model(workspace, bzsfile="sea.bzs", tref="20210714 000000")
    start(time={"start": "2021-07-13T05:00", "end": "2021-07-13T09:00"}).prepare()
    settings = read_settings((tmp_path / "run/model/sfincs.inp").read_text())
    assert settings["tref"] == "20210714 000000"
    assert (tmp_path / "run/model/sea.bzs").is_file()


@pytest.mark.parametrize(
    ("changes", "code", "message"),
    [
        ({"domain": {"path": "basin"}}, "invalid_config", "has no sfincs.inp"),
        ({"domain": {"path": "flood", "crs": "EPSG:31370"}}, "input_invalid", "not in EPSG:31370"),
        ({"options": {"alpha": 2}}, "invalid_config", "alpha"),
        ({"inputs": {"depfile": "flood/x"}}, "unsupported", "cannot replace"),
        ({"boundaries": []}, "invalid_config", "needs river flow"),
        (
            {"boundaries": [{"type": "inflow_file", "path": "basin/none.json"}]},
            "input_missing",
            "not found",
        ),
        (
            {"boundaries": [{"type": "water_level", "name": "sea", "at": "sea", "value": 1}]},
            "invalid_config",
            "needs river flow",
        ),
        ({"time": {"start": "2020-01-01T00:00", "end": "2020-01-02T00:00"}}, "input_invalid", "co"),
        (
            {"outputs": [{"type": "map", "variable": "runoff", "statistic": "sum"}]},
            "unsupported",
            "runoff",
        ),
        ({"outputs": [{"type": "series", "variable": "velocity"}]}, "unsupported", "water_level"),
    ],
)
def test_what_it_refuses(start, changes: dict, code: str, message: str) -> None:
    with pytest.raises(SolverError, match=message) as problem:
        start(**changes).prepare()
    assert problem.value.error.code == code


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"depfile": "../secret"}, "without a folder"),
        ({"depfile": "gone.dep"}, "was not found"),
        ({"depfile": "link.dep"}, "outside the workspace"),
        ({"epsg": None}, "coordinate system"),
    ],
)
def test_flood_models_that_cannot_be_used(
    start, workspace: Path, tmp_path: Path, settings: dict, message: str
) -> None:
    (tmp_path / "secret").write_text("x")
    (workspace / "flood/link.dep").symlink_to(tmp_path / "secret")
    change_model(workspace, **settings)
    with pytest.raises(SolverError, match=message):
        start().prepare()


def test_flow_of_another_basin_is_refused(start, workspace: Path) -> None:
    about(workspace, inflow={"mill": [[500050, 5600050]]})
    with pytest.raises(SolverError, match="takes the flow at mill, and the inflow file has upstr"):
        start().prepare()


@pytest.mark.parametrize("text", ["[", "[]", '{"inflow": {"a": []}}', '{"title": 5}'])
def test_a_wrong_description(start, workspace: Path, text: str) -> None:
    (workspace / "flood/rffm-flood.json").write_text(text)
    with pytest.raises(SolverError, match="rffm-flood.json"):
        start().prepare()


@pytest.mark.parametrize(
    ("fake", "code", "message"),
    [
        ("error", ErrorCode.SOLVER_FAILED, "Problem reading file sfincs.dep"),
        ("unstable", ErrorCode.UNSTABLE, "became unstable"),
        ("silent", ErrorCode.SOLVER_FAILED, "without finishing"),
        ("empty", ErrorCode.OUTPUT_INVALID, "missing or damaged"),
    ],
)
def test_a_failed_run_tells_why(start, workspace: Path, fake: str, code: str, message: str) -> None:
    change_model(workspace, fake=fake)
    with pytest.raises(SolverError, match=message) as problem:
        execute(start(), every=0.05)
    assert problem.value.error.code is code


def test_cancelling_removes_the_container(start, workspace: Path, monkeypatch) -> None:
    change_model(workspace, fake="slow")
    removed = []
    monkeypatch.setattr(sfincs, "_quietly", removed.append)
    adapter = start()

    def stop(status) -> None:
        if status.progress and status.progress.done == 40:
            assert status.progress.seconds_left == 8
            # From here on as if docker had started it
            adapter._command = "docker"
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        execute(adapter, stop, every=0.05)
    assert adapter.status().state == "cancelled"
    assert removed == [["docker", "rm", "--force", adapter._container]]


def test_a_program_that_is_not_there(start) -> None:
    adapter = start()
    adapter._command = "/no/such/program"
    with pytest.raises(SolverError) as problem:
        execute(adapter)
    assert problem.value.error.code is ErrorCode.SOLVER_MISSING


def run(settings: Settings, api: FakeApi) -> None:
    api.add_job("flood", "run_model", config().model_dump(mode="json", by_alias=True))
    assert Runner(settings, Api(settings.api_url, TOKEN), sleep=lambda s: None).run_next()


def test_the_runner_carries_it_out(
    settings: Settings, api: FakeApi, workspace: Path, program: str, monkeypatch
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 0.1)
    run(replace(settings, sfincs_command=program), api)
    assert api.of("failure") == []
    [results] = api.of("results")
    assert results["format"] == "rffm-flood-map"
    [kept] = (workspace / "flood/runs").iterdir()
    assert {"water_depth_max.asc", "sfincs_map.nc", "run-config.json"} <= {
        file.name for file in kept.iterdir()
    }


def test_the_owner_switches_it_on(settings: Settings, api: FakeApi, monkeypatch) -> None:
    run(settings, api)
    [failure] = api.of("failure")
    assert failure["code"] == "solver_missing" and "not switched on" in failure["error"]
    monkeypatch.setattr("rffm_simulation_engine.runner.settings.missing_packages", lambda: ["x"])
    with pytest.raises(SettingsError, match="x is missing"):
        _sfincs_command(sys.executable)


def test_the_list_names_flood_models_and_flow(
    settings: Settings, model: Path, workspace: Path, program: str
) -> None:
    model.with_name("list.json").write_text(json.dumps({"settings": [], "truncated": False}))
    assert "flood_models" not in find_basins(settings)
    old_run = workspace / "flood/runs/2021"
    old_run.mkdir(parents=True)
    (old_run / "sfincs.inp").write_text("")
    (workspace / "broken").mkdir()
    (workspace / "broken/sfincs.inp").write_text("epsg = 32631\n")
    (workspace / "basin/inflow-notes.json").write_text("{}")
    found = find_basins(replace(settings, sfincs_command=program))
    broken, good = found["flood_models"]
    assert broken["path"] == "broken" and "tstart" in broken["problem"]
    assert good == {
        "path": "flood",
        "title": "Mill creek",
        "crs": "EPSG:32631",
        "start": "2021-07-14T00:00:00",
        "end": "2021-07-14T02:00:00",
        "gauges": ["upstream"],
        "problem": None,
    }
    assert found["inflows"] == [
        {
            "path": "basin/inflow.json",
            "title": "Storm",
            "crs": "EPSG:32631",
            "start": "2021-07-13T00:00:00",
            "end": "2021-07-15T00:00:00",
            "gauges": ["upstream"],
        }
    ]

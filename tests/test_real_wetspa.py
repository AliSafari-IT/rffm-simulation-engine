"""WetSpa through the common interface, with the real model. Skipped when it is not installed."""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from rffm_simulation_engine.flood.inflow import Inflow
from rffm_simulation_engine.solvers import (
    ErrorCode,
    RunConfig,
    RunState,
    SolverError,
    WetSpaAdapter,
    execute,
)

MODEL = shutil.which("rffm-wetspa")

pytestmark = pytest.mark.skipif(
    not (MODEL and os.environ.get("RFFM_WETSPA_BIN")),
    reason="needs rffm-wetspa, and RFFM_WETSPA_BIN set to the compiled model",
)

BASIN = "basin/run/wetspa.json"
RUNOFF = {"type": "map", "variable": "runoff", "statistic": "sum"}


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("made")
    subprocess.run(
        [MODEL, "synthetic", str(folder / "basin"), "--basin", "--steps", "60"], check=True
    )
    return folder


@pytest.fixture
def places(made: Path, tmp_path: Path) -> tuple[Path, Path]:
    shutil.copytree(made, tmp_path / "my models")
    (tmp_path / "run").mkdir()
    return tmp_path / "my models", tmp_path / "run"


def config(**changes) -> RunConfig:
    data = {"solver": "wetspa", "title": "Test", "domain": {"path": BASIN}}
    return RunConfig.model_validate(data | changes)


def carry_out(places: tuple[Path, Path], **changes):
    return execute(WetSpaAdapter(config(**changes), *places), every=0.05)


def refused(places: tuple[Path, Path], **changes) -> SolverError:
    with pytest.raises(SolverError) as problem:
        carry_out(places, **changes)
    assert str(places[0]) not in str(problem.value)
    assert str(places[1]) not in str(problem.value)
    return problem.value


def grid_sum(path: Path) -> float:
    cells = path.read_text().split()[12:]
    return sum(float(v) for v in cells if float(v) > -9000)


def flow(places: tuple[Path, Path]) -> list[str]:
    return (places[1] / "output/discharge.csv").read_text().splitlines()


def test_a_run_gives_the_same_flow_as_the_model_alone(places) -> None:
    workspace, folder = places
    before = sorted(p for p in workspace.rglob("*"))
    states = []
    adapter = WetSpaAdapter(config(title='Río "x" \\ it\'s'), *places)
    outputs = execute(adapter, states.append, every=0.05)
    assert sorted(p for p in workspace.rglob("*")) == before  # the workspace is only read
    assert states[-1].state is RunState.SUCCEEDED
    assert states[-1].progress.step == "writing"
    assert adapter.status() == states[-1]
    assert [f.name for f in outputs.files] == ["discharge", "balance", "gauges", "run"]
    assert all((folder / f.path).is_file() for f in outputs.files)
    assert outputs.summary["time_steps"] == 60 and "nse" in outputs.summary

    subprocess.run([MODEL, "run", str(workspace / BASIN)], check=True, capture_output=True)
    alone = (workspace / "basin/run/output/discharge.csv").read_text().splitlines()
    assert flow(places) == alone


def test_options_maps_and_the_inflow_of_a_flood_model(places) -> None:
    days = [line.split(",")[0] for line in _tables(places)]
    start, middle, end = days[0], days[30], days[-1]
    outputs = carry_out(
        places,
        domain={"path": BASIN, "crs": "EPSG:32615"},
        options={"model": "semi", "parameters": {"kg": 0.02}, "inflow_gauges": ["west", "east"]},
        outputs=[
            {"type": "series", "variable": "discharge", "at": ["west"]},
            RUNOFF,
            RUNOFF | {"window": {"start": start, "end": middle}},
            RUNOFF | {"window": {"start": middle, "end": end}},
            {"type": "map", "variable": "moisture", "statistic": "mean"},
        ],
    )
    files = {f.name: places[1] / f.path for f in outputs.files}
    assert outputs.summary["variant"] == "semi"
    # Two periods that meet share no step, so together they hold all but the first step.
    parts = grid_sum(files["runoff_sum_2"]) + grid_sum(files["runoff_sum_3"])
    assert 0 < parts <= grid_sum(files["runoff_sum"]) * 1.0001
    assert "moisture_mean" in files
    inflow = Inflow.load(files["inflow"])
    assert [p.name for p in inflow.points] == ["west", "east"]
    assert inflow.crs == "EPSG:32615" and len(inflow.points[0].q_m3s) == 60
    assert "kg = 0.02" in (places[1] / "output/config.nml").read_text()
    assert "ki = 1.6" in (places[1] / "output/config.nml").read_text()


def _tables(places) -> list[str]:
    """The dates of the rainfall table, as the output writes them."""
    rows = (places[0] / "basin/run/P.txt").read_text().splitlines()[1:]
    return ["{}-{:0>2}-{:0>2}T{:0>2}:00".format(*row.split()[:4]) for row in rows]


def test_other_rainfall_replaces_that_of_the_basin(places) -> None:
    rain = places[0] / "basin/run/P.txt"
    header, *rows = rain.read_text().splitlines()
    wet = ["\t".join([*r.split()[:4], *(str(float(v) * 2) for v in r.split()[4:])]) for r in rows]
    (places[0] / "wet.txt").write_text("\n".join([header, *wet]) + "\n")
    before = carry_out(places).summary["mean_q_m3s"]
    second = places[1].parent / "second"
    second.mkdir()
    after = carry_out((places[0], second), inputs={"precip_file": "wet.txt"})
    assert after.summary["mean_q_m3s"] > before * 1.2


def test_new_tables_are_used_instead_of_the_grid_of_the_basin(places) -> None:
    adapter = WetSpaAdapter(config(inputs={"precip_file": "basin/run/P.txt"}), *places)
    adapter.prepare()
    assert json.loads((places[1] / "wetspa.json").read_text())["precip_grid_file"] is None


def test_the_time_of_the_run(places) -> None:
    days = _tables(places)
    problem = refused(places, time={"start": days[0], "end": days[-1]})
    assert problem.error.code is ErrorCode.UNSUPPORTED
    start = problem.error.what.split("tables, ")[1].split(" to ")[0]
    assert carry_out(places, time={"start": start, "end": days[-1]}).files


@pytest.mark.parametrize(
    ("changes", "code", "message"),
    [
        ({"domain": {"path": "basin"}}, "invalid_config", "not a file"),
        ({"domain": {"path": "none.json"}}, "input_missing", "not found"),
        ({"inputs": {"soil": BASIN}}, "unsupported", "no input"),
        ({"inputs": {"grid_dir": BASIN}}, "input_invalid", "not a folder"),
        ({"options": {"speed": 1}}, "invalid_config", "speed"),
        ({"options": {"parameters": {"kq": 1}}}, "invalid_config", "kq"),
        ({"options": {"parameters": {"kg": -1}}}, "invalid_config", "kg"),
        ({"options": {"inflow_gauges": ["west"]}}, "invalid_config", "coordinate system"),
        (
            {"outputs": [{"type": "series", "variable": "discharge", "at": ["north"]}]},
            "invalid_config",
            'no gauge "north"',
        ),
        (
            {"outputs": [{"type": "series", "variable": "water_level"}]},
            "unsupported",
            "water_level",
        ),
        ({"outputs": [RUNOFF | {"statistic": "max"}]}, "unsupported", "statistic max"),
        (
            {"outputs": [RUNOFF | {"window": {"start": "1900-01-01", "end": "1900-01-05"}}]},
            "invalid_config",
            "cannot make",
        ),
        (
            {"boundaries": [{"type": "discharge", "name": "a", "at": "b", "value": 1}]},
            "unsupported",
            "no boundaries",
        ),
    ],
)
def test_refused_before_the_start(places, changes: dict, code: str, message: str) -> None:
    problem = refused(places, **changes)
    assert (problem.error.code, message in problem.error.what) == (code, True), problem
    assert not (places[1] / "output").exists()


def test_problems_with_the_tables(places) -> None:
    table = places[0] / "basin/run/PET.txt"
    lines = table.read_text().splitlines()
    table.write_text("\n".join(lines[:-3]) + "\n")
    assert refused(places).error.code is ErrorCode.INPUT_INVALID
    table.unlink()
    assert refused(places).error.code is ErrorCode.INPUT_MISSING


def test_a_basin_without_measured_flow_values_runs(places) -> None:
    table = places[0] / "basin/run/Q.txt"
    header, *rows = table.read_text().splitlines()
    rows = ["\t".join([*r.split()[:4], "-999"]) for r in rows]
    (places[0] / "empty.txt").write_text("\n".join([header, *rows]) + "\n")
    summary = carry_out(places, inputs={"obs_discharge_file": "empty.txt"}).summary
    assert "nse" not in summary


def test_the_program_is_not_there(places) -> None:
    with pytest.raises(SolverError) as problem:
        execute(WetSpaAdapter(config(), *places, command="no-such-program"))
    assert problem.value.error.code is ErrorCode.SOLVER_MISSING


def slow_model(places, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """The model itself is replaced, and rffm-wetspa around it is the real one."""
    program = places[1].parent / "wetspa"
    program.write_text(f"#!/bin/sh\n{code}\n")
    program.chmod(0o755)
    monkeypatch.setenv("RFFM_WETSPA_BIN", str(program))


def test_cancel_stops_the_model(places, monkeypatch: pytest.MonkeyPatch) -> None:
    slow_model(places, monkeypatch, f"echo $$ > '{places[1]}/pid'; exec sleep 60")
    adapter = WetSpaAdapter(config(), *places)
    adapter.prepare()
    adapter.run()
    pid = places[1] / "pid"
    deadline = time.monotonic() + 20
    while not (pid.exists() and pid.read_text().strip()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert adapter.status().state is RunState.RUNNING
    adapter.cancel()
    assert adapter.status().state is RunState.CANCELLED
    stat = Path(f"/proc/{int(pid.read_text())}/stat")
    assert not stat.exists() or stat.read_text().split()[2] == "Z"


def test_cancel_before_and_during_the_check(places) -> None:
    adapter = WetSpaAdapter(config(), *places)
    adapter.prepare()
    adapter.cancel()
    adapter.run()
    assert adapter.status().state is RunState.CANCELLED
    assert not (places[1] / "output").exists()

    adapter = WetSpaAdapter(config(), *places)
    threading.Timer(0.1, adapter.cancel).start()
    with pytest.raises(SolverError):
        adapter.prepare()
    assert adapter.status().state is RunState.CANCELLED


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("kill -9 $$", "out_of_memory"),
        ("kill -11 $$", "solver_failed"),
        ("echo 'wetspa: error: cannot open x'; exit 1", "solver_failed"),
        ("exit 0", "output_invalid"),
    ],
)
def test_a_model_that_stops(places, monkeypatch, code: str, expected: str) -> None:
    slow_model(places, monkeypatch, code)
    problem = refused(places)
    assert problem.error.code == expected, problem


def test_impossible_flow_is_a_failure(places, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.environ["RFFM_WETSPA_BIN"]
    run = places[1] / "output/run.json"
    wrong = 's/"flow_possible": true/"flow_possible": false/'
    slow_model(places, monkeypatch, f"'{real}' \"$1\" && sed -i '{wrong}' '{run}'")
    assert refused(places).error.code is ErrorCode.UNSTABLE

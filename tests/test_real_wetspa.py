"""WetSpa through the common interface, with the real model. Skipped when it is not installed."""

import hashlib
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
    WetSpaEnsemble,
    execute,
)
from rffm_simulation_engine.solvers.wetspa import Options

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


def packed(places, tmp_path: Path, **changes) -> dict:
    adapter = WetSpaAdapter(config(**changes), *places)
    execute(adapter, every=0.05)
    file = tmp_path / "results.json"
    adapter.pack_results(file, observed=False)
    return json.loads(file.read_text())


def test_flow_at_more_places(places, tmp_path: Path) -> None:
    """An analysis point is the same flow as a gauge there, and changes nothing else."""
    workspace, folder = places
    settings = json.loads((workspace / BASIN).read_text())
    west = next(g for g in settings["gauges"] if g["name"] == "west")
    plain = packed(places, tmp_path)
    shutil.rmtree(folder)
    folder.mkdir()
    points = [{"name": "copy", "subbasin": west["subbasin"]}, {"name": "west", **_at(west)}]
    more = packed(places, tmp_path, options={"analysis_points": points})
    assert more["discharge"] == plain["discharge"]
    assert [g["name"] for g in more["gauges"]] == [*(g["name"] for g in plain["gauges"]), "copy"]
    by_name = {g["name"]: g for g in more["gauges"]}
    assert by_name["copy"]["discharge"] == by_name["west"]["discharge"]
    assert by_name["west"]["metrics"] == next(
        g["metrics"] for g in plain["gauges"] if g["name"] == "west"
    )
    assert more["provenance"]["analysis_points"] == points
    assert more["provenance"]["inputs"] == plain["provenance"]["inputs"]


def _at(gauge: dict) -> dict:
    return {"subbasin": gauge["subbasin"]}


def test_results_name_their_inputs(places, tmp_path: Path) -> None:
    workspace, folder = places
    settings = json.loads((workspace / BASIN).read_text())
    grids = (workspace / BASIN).parent / settings["grid_dir"]
    # a scenario that extends the basin, and other maps
    other = workspace / "other"
    shutil.copytree(grids, other)
    runoff = other / "runoff_co.asc"
    runoff.write_text(runoff.read_text().replace("0.", "0.0", 5000))
    scenario = workspace / "basin/run/more/scenario.json"
    scenario.parent.mkdir()
    scenario.write_text('{"extends": "../wetspa.json"}')

    first = packed(places, tmp_path, domain={"path": "basin/run/more/scenario.json"})
    inputs = first["provenance"]["inputs"]
    assert len(first["provenance"]["runner"].split(".")) == 3
    assert {f"grid_dir/{p.name}" for p in grids.glob("*.asc")} < set(inputs)
    precip = (workspace / BASIN).parent / settings["precip_file"]
    assert inputs["precip_file"] == hashlib.sha256(precip.read_bytes()).hexdigest()
    assert str(workspace) not in json.dumps(first)
    measured = {g["name"]: g["obs_file"] for g in settings["gauges"] if g.get("obs_file")}
    assert measured
    for name, table in measured.items():
        content = ((workspace / BASIN).parent / table).read_bytes()
        assert inputs[f"gauge_obs_file/{name}"] == hashlib.sha256(content).hexdigest()

    shutil.rmtree(folder)
    folder.mkdir()
    second = packed(places, tmp_path, inputs={"grid_dir": "other"})
    changed = second["provenance"]["inputs"]
    assert {k for k in inputs if inputs[k] != changed[k]} == {"grid_dir/runoff_co.asc"}
    assert second["discharge"]["q_m3s"] != first["discharge"]["q_m3s"]

    shutil.rmtree(folder)
    folder.mkdir()
    planned = {"input_sha256": {"grid_dir/runoff_co.asc": inputs["grid_dir/runoff_co.asc"]}}
    problem = refused(places, inputs={"grid_dir": "other"}, options=planned)
    assert problem.error.code is ErrorCode.INPUT_INVALID
    assert "planned with: grid_dir/runoff_co.asc" in str(problem)
    assert not (folder / "output").exists()  # stopped before the model


def test_damaged_gauges_are_told_by_the_input_check(places) -> None:
    file = places[0] / BASIN
    settings = json.loads(file.read_text())
    settings["gauges"] = [{"name": [], "subbasin": 1}]
    file.write_text(json.dumps(settings))
    points = {"analysis_points": [{"name": "town", "subbasin": 1}]}
    assert "gauges.0.name" in str(refused(places, options=points))


def test_the_schema_refuses_the_names_that_the_adapter_refuses() -> None:
    schema = Options.model_json_schema()["properties"]["input_sha256"]
    assert schema["additionalProperties"] is False and schema["patternProperties"]


def test_inputs_that_change_during_the_run(places, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = WetSpaAdapter(config(), *places)
    start = adapter.run

    def meddle() -> None:
        start()
        adapter._program.wait(60)
        table = places[0] / "basin/run/wetspa.json"
        grids = table.parent / json.loads(table.read_text())["grid_dir"]
        with (grids / "slope.asc").open("a") as file:
            file.write("\n")

    monkeypatch.setattr(adapter, "run", meddle)
    with pytest.raises(SolverError, match="changed while the model ran"):
        execute(adapter, every=0.05)


@pytest.mark.parametrize(
    ("points", "message"),
    [
        ([{"name": "west", "subbasin": 1}], 'has a gauge "west" at subbasin'),
        ([{"name": "a", "subbasin": 1}] * 2, "same name"),
        ([{"name": "a b", "subbasin": 1}], "pattern"),
        ([{"name": "far", "subbasin": 999}], "999|subbasin"),
    ],
)
def test_wrong_analysis_points(places, points: list, message: str) -> None:
    west = json.loads((places[0] / BASIN).read_text())["gauges"][0]
    if points[0]["name"] == "west" and west["subbasin"] == 1:
        points = [{"name": "west", "subbasin": 2}]
    with pytest.raises(SolverError, match=message):
        carry_out(places, options={"analysis_points": points})


# --- Many parameter sets in one job -----------------------------------------------------------

POINTS = {"analysis_points": [{"name": "town", "subbasin": 1}]}


def wet(workspace: Path) -> str:
    """Twice the rain, as an alternative of an experiment."""
    header, *rows = (workspace / "basin/run/P.txt").read_text().splitlines()
    more = ["\t".join([*r.split()[:4], *(str(float(v) * 2) for v in r.split()[4:])]) for r in rows]
    (workspace / "wet.txt").write_text("\n".join([header, *more]) + "\n")
    return "wet.txt"


def ensemble(workspace: Path, sets: list, **changes) -> dict:
    plan = {
        "parameters": ["kg", "ki"],
        "sets": sets,
        "others": [{"inputs": {"precip_file": wet(workspace)}}],
        "warmup_days": 10,
    }
    return POINTS | {"ensemble": plan | changes}


def carry_out_ensemble(places, options: dict, workers: int = 2):
    adapter = WetSpaEnsemble(config(options=options), *places, workers=workers)
    return adapter, execute(adapter, every=0.05)


def test_each_set_runs_with_every_input_as_a_single_run_does(places, tmp_path) -> None:
    sets = [[0.02, 2.0], [0.05, 8.0], [0.01, 1.0]]
    adapter, outputs = carry_out_ensemble(places, ensemble(places[0], sets))
    assert outputs.summary == {"sets": 3, "failed": 0}
    adapter.pack_results(tmp_path / "results.json", observed=True)
    told = json.loads((tmp_path / "results.json").read_text())
    assert [m["values"] for m in told["members"]] == sets
    assert str(places[0]) not in json.dumps(told) and "q_obs" not in json.dumps(told)
    assert told["inputs"][0]["precip_file"] != told["inputs"][1]["precip_file"]
    assert told["inputs"][0]["pet_file"] == told["inputs"][1]["pet_file"]
    for number, (kg, ki) in enumerate(sets):
        for part, inputs in enumerate(({}, {"precip_file": "wet.txt"})):
            folder = tmp_path / f"alone-{number}-{part}"
            folder.mkdir()
            options = POINTS | {"parameters": {"kg": kg, "ki": ki}}
            single = execute(
                WetSpaAdapter(config(options=options, inputs=inputs), places[0], folder), every=0.05
            )
            rows = (folder / "output/discharge.csv").read_text().splitlines()
            at = rows[0].split(",").index("q_m3s")
            flow = [float(row.split(",")[at]) for row in rows[11:]]
            found = told["members"][number]["runs"][part]
            assert found["places"][0]["max_m3s"] == max(flow)
            assert found["places"][0]["mean_m3s"] == pytest.approx(sum(flow) / len(flow))
            assert found["scores"].keys() == {"nse", "kge"} and single.summary["nse"]
    # The folders of the runs are gone, so many sets do not fill the disk.
    assert not list(places[1].glob("set-*"))


def test_the_number_of_workers_changes_nothing(places, tmp_path) -> None:
    sets = [[0.01 * n, 1.0 + n] for n in range(1, 7)]
    told = []
    for workers in (1, 3):
        folder = tmp_path / f"run-{workers}"
        folder.mkdir()
        adapter, _ = carry_out_ensemble((places[0], folder), ensemble(places[0], sets), workers)
        adapter.pack_results(folder / "r.json", observed=False)
        told.append((folder / "r.json").read_text())
    assert told[0] == told[1]


def test_a_set_that_fails_is_told_and_the_others_go_on(places, tmp_path) -> None:
    adapter, outputs = carry_out_ensemble(
        places, ensemble(places[0], [[0.02, 2.0], [-5.0, 2.0], [0.03, 2.0]])
    )
    assert outputs.summary == {"sets": 3, "failed": 1}
    adapter.pack_results(tmp_path / "r.json", observed=False)
    members = json.loads((tmp_path / "r.json").read_text())["members"]
    assert [m["runs"] is None for m in members] == [False, True, False]
    assert members[1]["error"] and members[0]["error"] is None


def test_an_ensemble_where_every_set_fails(places) -> None:
    with pytest.raises(SolverError, match="failed with each of the first"):
        carry_out_ensemble(places, ensemble(places[0], [[-5.0, 2.0]] * 30))


def test_a_cancelled_ensemble_leaves_no_program(places) -> None:
    adapter = WetSpaEnsemble(
        config(options=ensemble(places[0], [[0.02, 2.0]] * 200)), *places, workers=2
    )
    seen = []

    def stop(status) -> None:
        if status.progress and status.progress.step == "ensemble" and status.progress.done:
            seen.append(status.progress)
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        execute(adapter, stop, every=0.05)
    assert seen[0].done < seen[0].total == 400
    assert adapter.status().state is RunState.CANCELLED
    assert not adapter._running and all(task.done() for task in adapter._tasks)


def test_an_ensemble_only_runs_with_the_planned_files(places) -> None:
    other = [{"inputs": {"precip_file": "wet.txt"}, "input_sha256": {"precip_file": "0" * 64}}]
    with pytest.raises(SolverError, match="not the files that this run was planned with"):
        carry_out_ensemble(places, ensemble(places[0], [[0.02, 2.0]], others=other))

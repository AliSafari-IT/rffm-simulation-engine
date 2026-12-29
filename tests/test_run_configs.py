"""The runner with run configs, and a small model behind the common interface."""

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi
from test_solvers import Reservoir

from rffm_simulation_engine.runner import work
from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.settings import Settings
from rffm_simulation_engine.runner.work import Runner
from rffm_simulation_engine.solvers import registry

CONFIG = {
    "format": "rffm-run",
    "schema": 1,
    "solver": "reservoir",
    "title": "Test",
    "domain": {"path": "basin/storage.txt"},
    "time": {"start": "2022-05-01T00:00", "end": "2022-05-01T05:00"},
}


@pytest.fixture(autouse=True)
def reservoir(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (workspace / "basin/storage.txt").write_text("100")
    model = replace(registry.MODELS["wetspa"], adapter=Reservoir)
    monkeypatch.setitem(registry.MODELS, "reservoir", model)
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 0.1)


def run(settings: Settings, api: FakeApi, **changes: object) -> None:
    api.add_job("basin/storage.txt", "run_model", CONFIG | changes)
    assert Runner(settings, Api(settings.api_url, TOKEN), sleep=lambda s: None).run_next()


def test_a_run_from_start_to_end(settings: Settings, api: FakeApi, workspace: Path) -> None:
    run(settings, api)
    assert api.of("failure") == []
    [results] = api.of("results")
    assert len(results["flow"]) == 5 and results["observed"] is True
    [kept] = (workspace / "basin/runs").iterdir()
    assert sorted(f.name for f in kept.iterdir()) == ["q.csv", "run-config.json"]
    assert json.loads((kept / "run-config.json").read_text())["solver"] == "reservoir"


def test_measured_flow_stays_when_any_input_is_private(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    (workspace / "secret").mkdir()
    (workspace / "secret/Q.txt").touch()
    private = replace(settings, private_basins=(workspace / "secret",))
    run(replace(settings, include_observed=False), api)
    run(private, api)
    run(private, api, inputs={"obs_discharge_file": "secret/Q.txt"})
    assert [r["observed"] for r in api.of("results")] == [False, True, False]


def test_large_results_leave_out_the_measured_flow(
    settings: Settings, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "MAX_RESULTS_BYTES", 5)
    run(settings, api)
    assert "50 MB" in api.of("failure")[0]["error"]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"solver": "unknown"}, "unsupported"),
        ({"new_key": 1}, "invalid_config"),
        ({"domain": {"path": "../secret.txt"}}, "invalid_config"),
        ({"domain": {"path": "basin/none.txt"}}, "input_missing"),
        ({"boundaries": [{"type": "inflow_file", "path": "a.json"}]}, "unsupported"),
    ],
)
def test_a_failure_has_a_code(settings: Settings, api: FakeApi, changes: dict, code: str) -> None:
    run(settings, api, **changes)
    [failure] = api.of("failure")
    assert failure["code"] == code and failure["error"]
    assert api.of("results") == []


def test_cancelling_stops_the_model(settings: Settings, api: FakeApi, workspace: Path) -> None:
    api.answers["heartbeat"] = [(200, {})] * 2 + [(200, {"cancelled": True})]
    started = time.monotonic()
    run(settings, api, options={"wait": 60})
    assert time.monotonic() - started < 20
    assert api.of("results") == api.of("failure") == []
    assert not (workspace / "basin/runs").exists()


def test_an_api_that_refuses_the_progress_does_not_stop_the_run(
    settings: Settings, api: FakeApi
) -> None:
    api.answers["heartbeat"] = [(200, {}), (422, {"detail": "unknown step"}), (503, None)]
    run(settings, api, options={"wait": 0.5})
    assert "progress" not in api.of("heartbeat")[-1]
    assert len(api.of("results")) == 1


def test_files_that_cannot_be_kept_do_not_fail_the_run(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    (workspace / "basin/runs").write_text("a file is in the way")
    run(settings, api)
    assert len(api.of("results")) == 1 and api.of("failure") == []

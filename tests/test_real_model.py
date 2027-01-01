"""Runs of the synthetic catchment with the real model. Skipped when it is not installed.

The last test goes through a running rffm-backend-api. It needs RFFM_TEST_API_URL, the session
cookie of a signed-in modeler in RFFM_TEST_COOKIE, and the token of a linked computer in
RFFM_TEST_TOKEN.
"""

import json
import os
import shutil
import subprocess
import urllib.request
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi

from rffm_simulation_engine.runner import work
from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.basins import find_basins
from rffm_simulation_engine.runner.settings import Settings
from rffm_simulation_engine.runner.work import Runner
from rffm_simulation_engine.solvers import wetspa

MODEL = shutil.which("rffm-wetspa")
API_URL = os.environ.get("RFFM_TEST_API_URL")
OPTIONS = {
    "method": "dds",
    "objective": "am",
    "budget": 6,
    "trajectories": 2,
    "warmup_days": 5,
    "validation_suffix": None,
    "distributed": False,
}

pytestmark = pytest.mark.skipif(
    not (MODEL and os.environ.get("RFFM_WETSPA_BIN")),
    reason="needs rffm-wetspa, and RFFM_WETSPA_BIN set to the compiled model",
)


@pytest.fixture
def synthetic(workspace: Path) -> Path:
    subprocess.run([MODEL, "synthetic", str(workspace / "synthetic"), "--steps", "60"], check=True)
    return workspace


def test_the_model_lists_the_basin(settings: Settings, synthetic: Path) -> None:
    found = find_basins(replace(settings, model_command=str(MODEL)))
    [basin] = found["settings"]
    assert (basin["path"], basin["kind"]) == ("synthetic/config.json", "basin")
    assert (basin["problem"], found["truncated"]) == (None, False)


def check_calibration(results: dict, workspace: Path) -> None:
    assert (results["format"], results["schema"]) == ("rffm-calibration", 1)
    assert [run["name"] for run in results["runs"]] == ["reference", "calibrated"]
    assert results["settings"]["budget"] == OPTIONS["budget"]
    assert len(results["results"]["discharge"]["q_obs_m3s"]) == 60
    assert str(workspace) not in json.dumps(results)
    folder = workspace / results["folder"]
    assert folder.parent == workspace / "synthetic" / "calibrations"
    assert (folder / "calibrated.json").is_file()


def check_results(results: dict, workspace: Path) -> None:
    assert (results["format"], results["schema"]) == ("rffm-results", 1)
    assert len(results["discharge"]["q_m3s"]) == len(results["time"]) == 60
    assert len(results["discharge"]["q_obs_m3s"]) == 60
    assert str(workspace) not in json.dumps(results)


def test_synthetic_catchment(
    synthetic: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 0.05)
    api.add_job("synthetic/config.json")
    settings = Settings(workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL)
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    check_results(api.of("results")[0], synthetic)
    assert api.of("heartbeat")[-1]["progress"]["step"] == "writing"


def run_config(**changes) -> dict:
    config = {"format": "rffm-run", "schema": 1, "solver": "wetspa", "title": "Trial"}
    return config | {"domain": {"path": "synthetic/config.json"}} | changes


def test_a_run_config_of_the_synthetic_catchment(
    synthetic: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(wetspa, "WAIT_SECONDS", 0.05)
    settings = Settings(workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL)
    private = replace(settings, private_basins=(synthetic / "synthetic",))
    for chosen in (settings, private):
        api.add_job("synthetic/config.json", "run_model", run_config())
        assert Runner(chosen, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    shared, kept = api.of("results")
    check_results(shared, synthetic)
    assert shared["basin"]["name"] == "Trial"
    assert "q_obs_m3s" not in kept["discharge"]
    steps = [b["progress"]["step"] for b in api.of("heartbeat") if "progress" in b]
    assert (steps[0], steps[-1]) == ("reading", "writing")
    assert len(list((synthetic / "synthetic/runs").glob("*/discharge.csv"))) == 2
    # The kept files are not taken for a basin.
    assert len(find_basins(settings)["settings"]) == 1


def test_many_parameter_sets_through_the_runner(
    synthetic: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 0.05)
    settings = Settings(
        workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL, workers=2
    )
    options = {
        "ensemble": {
            "parameters": ["ki"],
            "sets": [[1.0], [2.0], [3.0]],
            "others": [{"inputs": {}}],
            "warmup_days": 1,
        }
    }
    api.add_job("synthetic/config.json", "run_model", run_config(options=options))
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    [told] = api.of("results")
    assert (told["format"], len(told["members"])) == ("rffm-ensemble", 3)
    for member in told["members"]:
        baseline, same = member["runs"]
        assert baseline == same  # the other one has no other input
    steps = [b["progress"] for b in api.of("heartbeat") if "progress" in b]
    assert steps and {s["step"] for s in steps} == {"ensemble"} and steps[-1]["total"] == 6
    [kept] = (synthetic / "synthetic/runs").iterdir()
    assert sorted(f.name for f in kept.iterdir()) == ["ensemble.json", "run-config.json"]


def test_a_run_config_that_wetspa_cannot_do(synthetic: Path, api: FakeApi) -> None:
    settings = Settings(workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL)
    api.add_job("x", "run_model", run_config(options={"parameters": {"nonsense": 1}}))
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    [failure] = api.of("failure")
    assert failure["code"] == "invalid_config"
    assert str(synthetic) not in json.dumps(failure)


def test_calibration_of_the_synthetic_catchment(
    synthetic: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "HEARTBEAT_SECONDS", 0.05)
    api.add_job("synthetic/config.json", "calibrate_basin", OPTIONS)
    settings = Settings(
        workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL, workers=2
    )
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    check_calibration(api.of("results")[0], synthetic)
    beats = [beat.get("progress", {}) for beat in api.of("heartbeat")]
    assert len(api.scores) == OPTIONS["budget"]
    assert any("best_parameters" in beat for beat in beats)
    assert not any("monthly" in beat for beat in beats)


def test_a_stopped_calibration_keeps_the_best_values(
    synthetic: Path, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "HEARTBEAT_SECONDS", 0.05)
    api.add_job("synthetic/config.json", "calibrate_basin", OPTIONS | {"budget": 400})
    settings = Settings(workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL)
    api.stop_after = 3
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    [results] = api.of("results")
    assert results["stopped_early"] is True
    assert 3 <= results["search_runs"] == len(api.scores) < 400
    best = min(value for value, _ in api.scores)
    assert results["stages"][-1]["objective_value"] == pytest.approx(best, rel=1e-4)


def test_a_check_and_a_calibration_from_it(synthetic: Path, api: FakeApi) -> None:
    settings = Settings(workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL)
    api.add_job("synthetic/config.json", "inspection", {"validation_suffix": None})
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    [check] = api.of("results")
    assert (check["format"], check["schema"], check["monthly"]) == ("rffm-inspection", 1, None)
    assert str(synthetic) not in json.dumps(check)

    first = date.fromisoformat(check["basin"]["start"][:10]) + timedelta(
        days=10
    )  # after the warm-up
    setup = {
        "calibration": {"start": str(first), "end": str(first + timedelta(days=39))},
        "params": ["k_run", "ki"],
        "ranges": {"ki": {"lower": 0.5, "upper": 8.0}},
        "seed": 3,
        "fingerprint": check["fingerprint"],
    }
    api.add_job("synthetic/config.json", "calibrate_basin", OPTIONS | setup)
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    results = api.of("results")[1]
    check_calibration(results, synthetic)
    assert {p["name"] for p in results["sensitivity"]["parameters"]} == {"k_run", "ki"}


@pytest.mark.skipif(not API_URL, reason="needs RFFM_TEST_API_URL")
@pytest.mark.parametrize("job_type", ["run_model", "run_package", "calibrate_basin", "inspection"])
def test_synthetic_catchment_through_the_real_api(synthetic: Path, job_type: str) -> None:
    token = os.environ["RFFM_TEST_TOKEN"]
    headers = {
        "Content-Type": "application/json",
        "Origin": API_URL,
        "Cookie": os.environ["RFFM_TEST_COOKIE"],
    }

    def call(path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API_URL + path, data, headers)
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)

    body = {"type": job_type, "config_path": "synthetic/config.json"}
    if job_type == "run_model":
        body = {"type": job_type, "config": run_config()}
    if job_type == "calibrate_basin":
        body["options"] = OPTIONS | {"seed": 3}
    job = call("/api/jobs", body)
    settings = Settings(workspace=synthetic, token=token, api_url=API_URL, model_command=MODEL)
    while call(f"/api/jobs/{job['id']}")["status"] == "queued":
        assert Runner(settings, Api(API_URL, token)).run_next()
    finished = call(f"/api/jobs/{job['id']}")
    assert (finished["status"], finished["error"]) == ("succeeded", None)
    results = call(f"/api/jobs/{job['id']}/results")
    if job_type == "inspection":
        assert results["format"] == "rffm-inspection"
    else:
        (check_results if job_type.startswith("run_") else check_calibration)(results, synthetic)

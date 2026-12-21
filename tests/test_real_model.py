"""Runs of the synthetic catchment with the real model. Skipped when it is not installed.

With RFFM_TEST_API_URL set to a running rffm-backend-api, the run goes through the real API.
"""

import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest
from conftest import FakeApi

from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.settings import Settings
from rffm_simulation_engine.runner.work import Runner

MODEL = shutil.which("rffm-wetspa")
API_URL = os.environ.get("RFFM_TEST_API_URL")

pytestmark = pytest.mark.skipif(
    not (MODEL and os.environ.get("RFFM_WETSPA_BIN")),
    reason="needs rffm-wetspa, and RFFM_WETSPA_BIN set to the compiled model",
)


@pytest.fixture
def synthetic(workspace: Path) -> Path:
    subprocess.run([MODEL, "synthetic", str(workspace / "synthetic"), "--steps", "60"], check=True)
    return workspace


def check_results(results: dict, workspace: Path) -> None:
    assert (results["format"], results["schema"]) == ("rffm-results", 1)
    assert len(results["discharge"]["q_m3s"]) == len(results["time"]) == 60
    assert "q_obs_m3s" not in results["discharge"]
    assert str(workspace) not in json.dumps(results)


def test_synthetic_catchment(synthetic: Path, api: FakeApi) -> None:
    api.add_job("synthetic/config.json")
    settings = Settings(workspace=synthetic, api_url=api.url, name="test", model_command=MODEL)
    assert Runner(settings, Api(api.url)).run_next()
    assert api.of("failure") == []
    check_results(api.of("results")[0], synthetic)


@pytest.mark.skipif(not API_URL, reason="needs RFFM_TEST_API_URL")
def test_synthetic_catchment_through_the_real_api(synthetic: Path) -> None:
    def call(path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(API_URL + path, data, {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)

    job = call("/api/jobs", {"type": "run_package", "config_path": "synthetic/config.json"})
    settings = Settings(workspace=synthetic, api_url=API_URL, name="test", model_command=MODEL)
    while call(f"/api/jobs/{job['id']}")["status"] == "queued":
        assert Runner(settings, Api(API_URL)).run_next()
    finished = call(f"/api/jobs/{job['id']}")
    assert (finished["status"], finished["error"]) == ("succeeded", None)
    check_results(call(f"/api/jobs/{job['id']}/results"), synthetic)

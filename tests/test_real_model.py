"""Runs of the synthetic catchment with the real model. Skipped when it is not installed.

The second test goes through a running rffm-backend-api. It needs RFFM_TEST_API_URL, the session
cookie of a signed-in modeler in RFFM_TEST_COOKIE, and the token of a linked computer in
RFFM_TEST_TOKEN.
"""

import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi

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
    settings = Settings(workspace=synthetic, token=TOKEN, api_url=api.url, model_command=MODEL)
    assert Runner(settings, Api(api.url, TOKEN)).run_next()
    assert api.of("failure") == []
    check_results(api.of("results")[0], synthetic)


@pytest.mark.skipif(not API_URL, reason="needs RFFM_TEST_API_URL")
def test_synthetic_catchment_through_the_real_api(synthetic: Path) -> None:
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

    job = call("/api/jobs", {"type": "run_package", "config_path": "synthetic/config.json"})
    settings = Settings(workspace=synthetic, token=token, api_url=API_URL, model_command=MODEL)
    while call(f"/api/jobs/{job['id']}")["status"] == "queued":
        assert Runner(settings, Api(API_URL, token)).run_next()
    finished = call(f"/api/jobs/{job['id']}")
    assert (finished["status"], finished["error"]) == ("succeeded", None)
    check_results(call(f"/api/jobs/{job['id']}/results"), synthetic)

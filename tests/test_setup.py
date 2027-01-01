"""Checks of the input data, and calibrations that were set up on the calibration page."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import FakeApi
from test_calibration import OPTIONS, add
from test_runner import calls, run_one, write_config

from rffm_simulation_engine import __version__
from rffm_simulation_engine.runner.settings import Settings

SETUP = {
    "calibration": {"start": "2002-01-01", "end": "2005-12-31"},
    "validation": {"start": "2006-01-01", "end": "2008-12-31"},
    "params": ["k_run", "t0"],
    "ranges": {"t0": {"lower": -1.5, "upper": 2}},
    "seed": 7,
}


def inspect(api: FakeApi, options: object = None) -> None:
    api.add_job("basin/config.json", "inspection", options or {"validation_suffix": None})


def test_the_runner_tells_what_it_can_do(settings: Settings, api: FakeApi) -> None:
    run_one(settings)
    features = ["inspection", "calibration_setup", "uploads", "provenance", "ensemble"]
    features.append("model_wetspa")
    told = {"version": __version__, "features": features, "wetspa": None}
    assert api.of("next") == [told]


def test_a_check_sends_no_measured_values_and_no_folders(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, leaks=True)  # not even when the model adds the values unasked
    inspect(api, {"validation_suffix": "_2"})
    run_one(settings)
    [call] = calls(workspace)
    assert call[:3] == ["inspect", str(workspace / "basin" / "config.json"), "-o"]
    assert call[4:] == ["--validation-suffix=_2"]
    [results] = api.of("results")
    assert (results["format"], results["monthly"]) == ("rffm-inspection", None)
    assert results["findings"] == [{"message": "Cannot read basin/P.txt", "start": None}]
    assert "1.25" not in json.dumps(api.received)
    assert str(workspace) not in json.dumps(api.received)


def test_only_the_local_settings_share_monthly_values(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace)
    inspect(api)
    run_one(replace(settings, share_monthly_values=True))
    assert calls(workspace)[0][4:] == ["--monthly"]
    assert api.of("results")[0]["monthly"] == {"flow_m3s": [1.25]}


@pytest.mark.parametrize("options", [{"monthly": True}, {"validation_suffix": "../x"}, []])
def test_wrong_options_of_a_check_start_nothing(
    settings: Settings, api: FakeApi, workspace: Path, options: object
) -> None:
    write_config(workspace)
    api.add_job("basin/config.json", "inspection", options)
    run_one(settings)
    assert "option" in api.of("failure")[0]["error"]
    assert calls(workspace) == []


def test_the_setup_becomes_arguments_of_the_model(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace)
    add(api, OPTIONS | SETUP)
    run_one(settings)
    assert calls(workspace)[0][15:] == [
        "--seed=7",
        "--calibration=2002-01-01..2005-12-31",
        "--validation=2006-01-01..2008-12-31",
        "--params=k_run,t0",
        "--range=t0=-1.5:2",
        "--semi-only",
    ]

    add(api, OPTIONS | {"calibration": SETUP["calibration"]})
    run_one(settings)
    assert calls(workspace)[2][15:] == [
        "--calibration=2002-01-01..2005-12-31",
        "--no-validation",
        "--semi-only",
    ]


def test_changed_data_stops_the_calibration_before_the_first_run(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace)
    add(api, OPTIONS | {"fingerprint": "b" * 64})
    run_one(replace(settings, share_monthly_values=True))
    assert "Check the input data again" in api.of("failure")[0]["error"]
    [call] = calls(workspace)
    assert (call[0], call[4:]) == ("inspect", ["--validation-suffix=-x"])
    assert not (workspace / "basin" / "calibrations").exists()

    add(api, OPTIONS | {"fingerprint": "a" * 64})
    run_one(settings)
    assert [call[0] for call in calls(workspace)[1:]] == [
        "inspect",
        "calibrate-basin",
        "bundle-calibration",
    ]
    assert api.of("results")[0]["format"] == "rffm-calibration"


def test_an_old_model_is_told_apart(
    settings: Settings, api: FakeApi, workspace: Path, model: Path
) -> None:
    write_config(workspace)
    model.with_name("old").touch()
    inspect(api)
    add(api, OPTIONS | SETUP)
    add(api)
    for _ in range(3):
        run_one(settings)
    errors = [failure["error"] for failure in api.of("failure")]
    assert len(errors) == 2 and all("too old for this job" in error for error in errors)
    assert [call[0] for call in calls(workspace)] == ["calibrate-basin", "bundle-calibration"]

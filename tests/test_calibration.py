import json
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from conftest import FakeApi
from test_runner import calls, is_running, run_one, write_config

from rffm_simulation_engine.runner import work
from rffm_simulation_engine.runner.progress import ProgressReport, read_progress
from rffm_simulation_engine.runner.settings import Settings

OPTIONS = {
    "method": "dds",
    "objective": "am",
    "budget": 40,
    "trajectories": 3,
    "warmup_days": 30,
    "validation_suffix": "-x",
    "distributed": False,
}
PROGRESS = {
    "step": "calibration",
    "model": "semi",
    "done": 3,
    "total": 41,
    "objective_value": 0.4,
    "am": None,
}


def add(api: FakeApi, options: object = OPTIONS) -> None:
    api.add_job("basin/config.json", "calibrate_basin", options)


def test_a_calibration_gets_its_options_and_a_folder_of_its_own(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, obs_discharge_file="Q.txt")
    add(api)
    run_one(replace(settings, workers=4, include_observed=False))
    name = f"{date.today().isoformat()}-job"
    folder = workspace / "basin" / "calibrations" / name
    calibrate, bundle = calls(workspace)
    assert calibrate[:4] == [
        "calibrate-basin",
        str(workspace / "basin" / "config.json"),
        "-o",
        str(folder),
    ]
    assert (calibrate[4], calibrate[6]) == ("--progress", "--stop-file")
    assert calibrate[8:] == [
        "--workers=4",
        "--method=dds",
        "--objective=am",
        "--budget=40",
        "--trajectories=3",
        "--warmup-days=30",
        "--validation-suffix=-x",
        "--semi-only",
    ]
    assert bundle[:2] == ["bundle-calibration", str(folder)]
    assert "--include-observed" not in bundle
    [results] = api.of("results")
    assert results["format"] == "rffm-calibration"
    assert results["folder"] == f"basin/calibrations/{name}"

    # Another calibration, or another attempt, never touches the first one.
    (folder / "report.md").write_text("first")
    add(api, OPTIONS | {"distributed": True, "validation_suffix": None})
    run_one(settings)
    assert api.of("results")[1]["folder"] == f"basin/calibrations/{name}-2"
    assert (folder / "report.md").read_text() == "first"
    calibrate, bundle = calls(workspace)[2:]
    assert "--workers=1" in calibrate
    assert "--semi-only" not in calibrate
    assert not any("validation" in argument for argument in calibrate)
    assert "--include-observed" in bundle


@pytest.mark.parametrize(
    "options",
    [
        None,
        [],
        {"method": "pest"},
        {"method": ["dds"]},
        {"objective": "$(id)"},
        {"budget": 5001},
        {"budget": True},
        {"budget": "40"},
        {"trajectories": 1},
        {"warmup_days": -1},
        {"validation_suffix": "../x"},
        {"validation_suffix": "_2\n"},
        {"distributed": "yes"},
        {"workers": 64},
        {"validation": {"start": "2003-01-01", "end": "2003-12-31"}},
        {"calibration": "2002-01-01..2002-12-31"},
        {"calibration": {"start": "2002-01-01"}},
        {"calibration": {"start": "2003-01-01", "end": "2002-12-31"}},
        {"calibration": {"start": "2002-02-30", "end": "2002-12-31"}},
        {"calibration": {"start": "2002-01-01", "end": "2002-12-31", "x": 1}},
        {"params": []},
        {"params": "k_run"},
        {"params": ["k_run,ki"]},
        {"params": ["--executable"]},
        {"ranges": []},
        {"ranges": {"ki=1:2 --x": {"lower": 1, "upper": 2}}},
        {"ranges": {"ki": {"lower": 2, "upper": 2}}},
        {"ranges": {"ki": {"lower": "1", "upper": 2}}},
        {"ranges": {"ki": {"lower": 1}}},
        {"seed": -1},
        {"seed": 1.5},
        {"fingerprint": "abc"},
        {"--executable": "/bin/sh"},
    ],
)
def test_options_that_are_not_allowed_start_nothing(
    settings: Settings, api: FakeApi, workspace: Path, options: object
) -> None:
    write_config(workspace)
    add(api, options)
    run_one(settings)
    assert "option" in api.of("failure")[0]["error"]
    assert calls(workspace) == []
    assert not (workspace / "basin" / "calibrations").exists()


def test_the_output_stays_in_the_workspace(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace)
    outside = workspace.parent / "outside"
    outside.mkdir()
    (workspace / "basin" / "calibrations").symlink_to(outside)
    add(api)
    run_one(settings)
    assert "leads out of the workspace" in api.of("failure")[0]["error"]
    assert calls(workspace) == [] and not list(outside.iterdir())

    (workspace / "basin" / "calibrations").unlink()
    add(api)
    api.jobs[0]["id"] = "../../other"
    run_one(settings)
    assert "wrong form" in api.of("failure")[1]["error"]
    assert calls(workspace) == []


@pytest.mark.parametrize(
    ("content", "sent"),
    [
        (json.dumps(PROGRESS | {"new": 1}), PROGRESS),
        ('{"step": "calib', None),
        ("[]", None),
    ],
)
def test_the_progress_goes_with_the_heartbeat(
    settings: Settings,
    api: FakeApi,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str,
    sent: dict | None,
) -> None:
    monkeypatch.setattr(work, "HEARTBEAT_SECONDS", 0.3)
    write_config(workspace, seconds=1, progress=content)
    add(api)
    run_one(settings)
    first, *_, last = api.of("heartbeat")
    assert "progress" not in first
    assert last.get("progress") == sent
    assert len(api.of("results")) == 1


@pytest.mark.parametrize(
    "wrong",
    [
        {"step": "x"},
        {"step": []},
        {"model": 1},
        {"done": -1},
        {"done": 1.5},
        {"total": None},
        {"am": "high"},
        {"am": float("nan")},
        {"objective_value": float("inf")},
    ],
)
def test_wrong_progress_is_left_out(tmp_path: Path, wrong: dict) -> None:
    file = tmp_path / "progress.json"
    assert read_progress(file) is None
    file.write_text(json.dumps(PROGRESS))
    assert read_progress(file) == PROGRESS
    file.write_text(json.dumps(PROGRESS | wrong))
    assert read_progress(file) is None


DETAILS = {
    "best_parameters": {"kg": 0.01},
    "sensitivity": [{"name": "kg", "am": 0.3}],
    "monthly": {"months": ["2002-01"], "observed_m3s": [1.0], "simulated_m3s": [None]},
}


def test_every_score_is_sent_once_and_the_rest_only_when_it_changed(tmp_path: Path) -> None:
    file = tmp_path / "progress.json"
    scores = [[i / 10, None] for i in range(2300)]
    report = ProgressReport(file, monthly=True)
    assert report.news() == {}

    def write(count: int, **more: object) -> None:
        file.write_text(json.dumps(PROGRESS | DETAILS | {"scores": scores[:count]} | more))

    write(2)
    first = report.news()
    assert first == {
        "progress": PROGRESS | DETAILS,
        "scores": {"first": 0, "values": scores[:2]},
    }
    assert report.news() == first  # it did not arrive
    report.arrived(first, 2)
    assert report.news() == {"progress": PROGRESS}

    write(2300, best_parameters={"kg": 0.02}, scores_from=1)
    for expected in (1002, 2002, 2300):
        news = report.news()
        assert news["scores"]["first"] == report.stored
        report.arrived(news, report.stored + len(news["scores"]["values"]))
        assert report.stored == expected
    assert "scores" not in report.news()

    write(2300)
    report.arrived(report.news(), None)  # an API from before the scores
    assert "scores" not in report.news()


def test_monthly_flow_stays_here_unless_it_may_be_shared(tmp_path: Path) -> None:
    file = tmp_path / "progress.json"
    file.write_text(json.dumps(PROGRESS | DETAILS))
    assert "monthly" not in ProgressReport(file, monthly=False).news()["progress"]
    wrong = {
        "best_parameters": {"/srv/private": 1.0},
        "sensitivity": [3],
        "monthly": {"months": []},
        "scores": [[1.0, 0.5], ["x", 1.0], [0.5, 0.6]],
        "path": "/srv/private",
    }
    file.write_text(json.dumps(PROGRESS | wrong))
    assert ProgressReport(file, monthly=True).news() == {
        "progress": PROGRESS,
        "scores": {"first": 0, "values": [[1.0, 0.5]]},
    }


@pytest.mark.parametrize("shared", [True, False])
def test_the_last_scores_are_sent_before_the_results(
    settings: Settings, api: FakeApi, workspace: Path, shared: bool
) -> None:
    content = PROGRESS | DETAILS | {"scores": [[0.5, 0.1]] * 1500}
    write_config(workspace, progress=json.dumps(content))
    add(api)
    stored = [{"cancelled": False, "scores": n} for n in (0, 1000, 1500, 1500)]
    first, *others = [(200, answer) for answer in stored]
    api.answers["heartbeat"] = [first, (503, None), *others]
    run_one(replace(settings, share_monthly_values=shared), [])
    sent = [beat["scores"] for beat in api.of("heartbeat") if "scores" in beat]
    assert [(part["first"], len(part["values"])) for part in sent][-1] == (1000, 500)
    assert [name for name, _ in api.received][-1] == "results"
    assert ("--progress-monthly" in calls(workspace)[0]) is shared
    assert any("monthly" in beat.get("progress", {}) for beat in api.of("heartbeat")) is shared


def test_details_that_are_refused_do_not_stop_a_calibration(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, progress=json.dumps(PROGRESS | DETAILS))
    add(api)
    api.answers["heartbeat"] = [(200, {"cancelled": False, "scores": 0}), (422, {"detail": "no"})]
    run_one(settings)
    assert api.of("heartbeat")[2]["progress"] == PROGRESS
    assert len(api.of("results")) == 1


def test_a_stop_request_ends_the_search_and_keeps_the_result(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "HEARTBEAT_SECONDS", 0.1)
    write_config(workspace, until_stopped=True)
    add(api)
    go_on, stop = ({"cancelled": False, "stop": value, "scores": 0} for value in (False, True))
    # The answer with the request comes twice.
    api.answers["heartbeat"] = [(200, answer) for answer in (go_on, go_on, stop, stop)]
    run_one(settings)
    assert [beat["can_stop"] for beat in api.of("heartbeat")][:3] == [False, True, True]
    assert len(api.of("results")) == 1
    assert api.of("failure") == []


def test_an_older_model_cannot_be_stopped_early(
    settings: Settings, api: FakeApi, workspace: Path, model: Path
) -> None:
    write_config(workspace, progress=json.dumps(PROGRESS))
    model.with_name("old").touch()
    add(api)
    api.answers["heartbeat"] = [(200, {"cancelled": False, "stop": True})] * 2
    run_one(settings)
    assert "--stop-file" not in calls(workspace)[0]
    assert not any(beat["can_stop"] for beat in api.of("heartbeat"))
    assert len(api.of("results")) == 1


def test_cancelling_stops_all_model_runs_and_keeps_the_folder(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "HEARTBEAT_SECONDS", 1)
    write_config(workspace, seconds=60, child=True)
    add(api)
    api.answers["heartbeat"] = [(200, {"cancelled": False})] * 2 + [(200, {"cancelled": True})]
    run_one(settings)
    pids = [int(pid) for pid in (workspace / "basin" / "pids.txt").read_text().split()]
    time.sleep(0.2)
    assert len(pids) == 2 and not any(is_running(pid) for pid in pids)
    assert api.of("results") == api.of("failure") == []
    assert len(list((workspace / "basin" / "calibrations").iterdir())) == 1

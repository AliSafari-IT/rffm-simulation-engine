import json
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi

from rffm_simulation_engine.runner import process, work
from rffm_simulation_engine.runner.api import Api, ApiRefused, ApiUnavailable
from rffm_simulation_engine.runner.settings import Settings, SettingsError
from rffm_simulation_engine.runner.work import Runner


def write_config(workspace: Path, **plan: object) -> None:
    (workspace / "basin" / "config.json").write_text(json.dumps(plan))


def calls(workspace: Path) -> list[list[str]]:
    path = workspace / "basin" / "calls.txt"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def is_running(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return False
    return state != "Z"


def run_one(settings: Settings, sleeps: list[float] | None = None) -> bool:
    sleep = (sleeps if sleeps is not None else []).append
    return Runner(settings, Api(settings.api_url, TOKEN), sleep=sleep).run_next()


def test_a_run_sends_results_with_observations(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, obs_discharge_file="Q.txt")
    api.add_job("basin/config.json")
    assert run_one(settings)
    assert api.tokens == {f"Bearer {TOKEN}"}
    assert api.of("results") == [{"format": "rffm-results", "schema": 1, "observed": True}]
    assert api.of("failure") == []
    run, bundle = calls(workspace)
    assert run[:3] == ["run", str(workspace / "basin" / "config.json"), "--progress"]
    assert bundle[:2] == ["bundle", str(workspace / "basin" / "config.json")]
    assert not run_one(settings)


def test_only_the_local_settings_decide_about_observations(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, obs_discharge_file="Q.txt")
    private = replace(settings, private_basins=(workspace / "basin",))
    for kept in (replace(settings, include_observed=False), private):
        api.add_job("basin/config.json")
        api.jobs[0]["include_observed"] = True  # the API has no say in this
        run_one(kept)
    assert [result["observed"] for result in api.of("results")] == [False, False]


def test_a_basin_without_observations_still_runs(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace)
    api.add_job("basin/config.json")
    run_one(settings)
    assert [result["observed"] for result in api.of("results")] == [False]


def test_observations_are_left_out_when_the_results_get_too_large(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    without = len(json.dumps({"format": "rffm-results", "schema": 1, "observed": False}))
    monkeypatch.setattr(work, "MAX_RESULTS_BYTES", without)
    write_config(workspace, obs_discharge_file="Q.txt", padding=100)
    api.add_job("basin/config.json")
    run_one(settings)
    assert [result["observed"] for result in api.of("results")] == [False]
    assert api.of("failure") == []


def test_monthly_values_of_a_private_basin_stay(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, leaks=True)
    shared = replace(settings, share_monthly_values=True)
    for chosen in (shared, replace(shared, private_basins=(workspace / "basin",))):
        api.add_job("basin/config.json", "inspection", {"validation_suffix": None})
        run_one(chosen)
    assert [r["monthly"] is None for r in api.of("results")] == [False, True]


@pytest.mark.parametrize(
    "path", ["../secret.json", "/etc/hostname", "link.json", "folder-link/secret.json"]
)
def test_a_path_outside_the_workspace_is_refused(
    settings: Settings, api: FakeApi, workspace: Path, path: str
) -> None:
    secret = workspace.parent / "secret.json"
    secret.write_text("{}")
    (workspace / "link.json").symlink_to(secret)
    (workspace / "folder-link").symlink_to(workspace.parent)
    api.add_job(path)
    run_one(settings)
    [failure] = api.of("failure")
    assert failure["error"].startswith("The configuration is outside the workspace folder.")
    assert not (workspace.parent / "calls.txt").exists()


@pytest.mark.parametrize("path", ["basin/none.json", "basin", "a\x00b", "x" * 5000])
def test_a_missing_configuration_fails_the_job(
    settings: Settings, api: FakeApi, workspace: Path, path: str
) -> None:
    api.add_job(path)
    run_one(settings)
    assert len(api.of("failure")) == 1
    assert calls(workspace) == []


def test_a_path_is_never_read_as_a_command(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    name = "$(touch hacked); --help.json"
    (workspace / name).write_text("{}")
    api.add_job(name)
    run_one(settings)
    assert len(api.of("results")) == 1
    assert not list(workspace.rglob("hacked"))


def test_an_unknown_job_type_is_refused(settings: Settings, api: FakeApi, workspace: Path) -> None:
    write_config(workspace)
    api.add_job("basin/config.json", job_type="shell")
    run_one(settings)
    assert "run_package" in api.of("failure")[0]["error"]
    assert calls(workspace) == []


def test_a_failing_model_sends_its_log_without_local_paths(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, fail=True)
    api.add_job("basin/config.json")
    run_one(settings)
    [failure] = api.of("failure")
    what, todo = failure["error"].split("\n\n")
    assert what == "The model stopped during the model run: bad soil class in soil.asc"
    assert "technical log" in todo
    assert failure["log"] == [
        "run basin/config.json",
        "rffm-wetspa: error: bad soil class in soil.asc",
    ]
    assert api.of("results") == []


@pytest.mark.parametrize(
    ("job_type", "plan", "what", "todo"),
    [
        (
            "calibrate_basin",
            {"failure": '{"what": "The disk is full (/srv/private/P.txt).", "todo": "Make room."}'},
            "The disk is full (P.txt).",
            "Make room.",
        ),
        ("run_package", {"killed": True}, "The computer stopped the model run.", "Close other"),
        (
            "calibrate_basin",
            {"failure": "half a fi"},
            "The program stopped during the calibration, and did not say why (exit code 1).",
            "people who maintain RFFM",
        ),
        ("run_package", {"failure": '{"what": 5, "todo": ""}'}, "did not say why", "log"),
    ],
)
def test_a_stopped_model_is_explained(
    settings: Settings, api: FakeApi, workspace: Path, job_type, plan, what, todo
) -> None:
    write_config(workspace, **plan)
    api.add_job("basin/config.json", job_type, {})
    run_one(settings)
    [failure] = api.of("failure")
    first, second = failure["error"].split("\n\n")
    assert what in first and todo in second


def test_the_last_progress_is_sent_before_a_failure(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    progress = {"step": "sensitivity", "model": "semi", "done": 7, "total": 90}
    write_config(workspace, fail=True, progress=json.dumps(progress))
    api.add_job("basin/config.json", "calibrate_basin", {})
    # Progress that the API does not take must not hide why the run failed.
    api.answers["heartbeat"] = [(200, {"cancelled": False}), (400, {"detail": "no"})]
    run_one(settings)
    assert api.of("heartbeat")[-1]["progress"]["done"] == 7
    assert "bad soil class" in api.of("failure")[0]["error"]


def test_warnings_are_sent_without_local_paths(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    progress = {"step": "writing", "model": "semi", "done": 100, "total": 100}
    progress["warnings"] = [f"g_max is 5 in {workspace}/basin/config.json"]
    write_config(workspace, progress=json.dumps(progress))
    api.add_job("basin/config.json")
    run_one(settings)
    sent = [beat["progress"] for beat in api.of("heartbeat") if "progress" in beat]
    assert sent[0]["warnings"] == ["g_max is 5 in basin/config.json"]


def test_no_results_file_fails_the_job(settings: Settings, api: FakeApi, workspace: Path) -> None:
    write_config(workspace, no_results=True)
    api.add_job("basin/config.json")
    run_one(settings)
    assert api.of("failure")[0]["error"] == "The model wrote no results file."


def test_results_that_are_too_large_or_refused_fail_the_job(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(workspace)
    api.add_job("basin/config.json")
    api.answers["results"] = [(422, {"detail": "unknown schema"})]
    run_one(settings)
    assert "unknown schema" in api.of("failure")[0]["error"]

    monkeypatch.setattr(work, "MAX_RESULTS_BYTES", 5)
    api.add_job("basin/config.json")
    run_one(settings)
    assert "50 MB" in api.of("failure")[1]["error"]
    assert len(api.of("results")) == 1


@pytest.mark.parametrize("answer", [(200, {"cancelled": True}), (409, {"detail": "replaced"})])
def test_cancelling_stops_the_model_and_its_children(
    settings: Settings,
    api: FakeApi,
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple,
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 1)
    write_config(workspace, seconds=60, child=True)
    api.add_job("basin/config.json")
    api.answers["heartbeat"] = [(200, {"cancelled": False})] * 2 + [answer]
    started = time.monotonic()
    assert run_one(settings)
    assert time.monotonic() - started < 20
    pids = [int(pid) for pid in (workspace / "basin" / "pids.txt").read_text().split()]
    assert len(pids) == 2
    time.sleep(0.2)
    assert not any(is_running(pid) for pid in pids)
    assert api.of("results") == api.of("failure") == []


def test_stopping_the_runner_stops_the_model(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(workspace, seconds=60, child=True)
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 1)
    api.add_job("basin/config.json")
    runner = Runner(settings, Api(settings.api_url, TOKEN))
    beats = []

    def interrupt(*args: object) -> dict:
        beats.append(args)
        if len(beats) == 3:
            raise KeyboardInterrupt
        return {}

    monkeypatch.setattr(runner._api, "heartbeat", interrupt)
    with pytest.raises(KeyboardInterrupt):
        runner.run_next()
    pids = [int(pid) for pid in (workspace / "basin" / "pids.txt").read_text().split()]
    time.sleep(0.2)
    assert not any(is_running(pid) for pid in pids)


def test_lost_heartbeats_and_uploads_are_survived(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 0.3)
    write_config(workspace, seconds=1)
    api.add_job("basin/config.json")
    api.answers["heartbeat"] = [(503, None)] * 2
    api.answers["results"] = [(503, None)] * 3
    sleeps: list[float] = []
    assert run_one(settings, sleeps)
    assert len(api.of("heartbeat")) > 2
    assert len(api.of("results")) == 4
    assert sleeps == [5, 10, 20]


def test_a_runner_that_loses_access_stops_the_model(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 1)
    write_config(workspace, seconds=60, child=True)
    api.add_job("basin/config.json")
    refused = (401, {"detail": "This computer is not linked."})
    api.answers["heartbeat"] = [(200, {"cancelled": False})] * 2 + [refused]
    api.answers["failure"] = [refused]
    with pytest.raises(ApiRefused, match="not linked"):
        run_one(settings)
    pids = [int(pid) for pid in (workspace / "basin" / "pids.txt").read_text().split()]
    time.sleep(0.2)
    assert not any(is_running(pid) for pid in pids)


def test_waiting_grows_while_the_api_is_away_and_starts_again_after(settings: Settings) -> None:
    class Done(Exception):
        pass

    class FlakyApi:
        answers = [ApiUnavailable("away")] * 7 + [None, ApiUnavailable("away"), Done()]

        def take_next(self, more: tuple = (), wetspa: str | None = None) -> None:
            answer = self.answers.pop(0)
            if answer:
                raise answer

    sleeps: list[float] = []
    with pytest.raises(Done):
        Runner(settings, FlakyApi(), sleep=sleeps.append).run_forever()
    assert sleeps == [10, 20, 40, 80, 160, 300, 300, 10, 10]


def test_no_connection_is_reported_as_unavailable(api: FakeApi) -> None:
    api.answers["next"] = [(200, {"hello": "world"}), (500, {"detail": "x"})]
    client = Api(api.url, TOKEN)
    for _ in range(2):
        with pytest.raises(ApiUnavailable):
            client.take_next()
    with pytest.raises(ApiUnavailable):
        Api("http://127.0.0.1:1", TOKEN).take_next()


def test_a_long_log_keeps_only_the_last_lines(tmp_path: Path) -> None:
    from collections import deque

    log: deque[str] = deque(maxlen=process.LOG_LINES)
    script = "import sys\nfor i in range(20000): print('line', i)\nprint('x' * 5000)"
    import sys

    code = process.run_program([sys.executable, "-c", script], tmp_path, log, lambda: None, 5)
    assert code == 0
    assert len(log) == process.LOG_LINES
    assert max(map(len, log)) == process.LINE_LENGTH
    assert os.path.isdir(tmp_path)


RUNNING = {"step": "simulation", "model": "semi", "done": 40, "total": 100, "seconds_left": 90}


def test_a_model_run_tells_how_far_it_is(
    settings: Settings, api: FakeApi, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "RUN_HEARTBEAT_SECONDS", 0.2)
    write_config(workspace, seconds=1, progress=json.dumps(RUNNING | {"folder": "/srv/private"}))
    api.add_job("basin/config.json")
    run_one(settings)
    assert api.of("heartbeat")[-1]["progress"] == RUNNING
    assert len(api.of("results")) == 1


def test_an_api_that_does_not_know_this_progress_does_not_stop_the_run(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    write_config(workspace, progress=json.dumps(RUNNING))
    api.add_job("basin/config.json")
    refused = (422, {"detail": "unknown step"})
    api.answers["heartbeat"] = [(200, {"cancelled": False}), refused, refused]
    run_one(settings)
    assert "progress" not in api.of("heartbeat")[-1]
    assert len(api.of("results")) == 1


def test_an_older_model_runs_without_progress(
    settings: Settings, api: FakeApi, workspace: Path, model: Path
) -> None:
    model.with_name("old").touch()
    write_config(workspace)
    api.add_job("basin/config.json")
    run_one(settings)
    assert "--progress" not in calls(workspace)[0]
    assert len(api.of("results")) == 1


def test_a_new_token_is_used_without_a_restart(
    settings: Settings, api: FakeApi, workspace: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Done(Exception):
        pass

    write_config(workspace)
    new = "rffm_" + "n" * 40
    broken = SettingsError("There is no token yet.")
    steps = [settings, broken, broken, replace(settings, token=new), Done()]

    def reload() -> Settings:
        step = steps.pop(0)
        if len(steps) == 1:
            api.tokens.clear()
            api.add_job("basin/config.json")
        if isinstance(step, Exception):
            raise step
        return step

    client = Api(settings.api_url, TOKEN)
    with pytest.raises(Done):
        Runner(settings, client, sleep=lambda seconds: None, reload=reload).run_forever()
    assert api.tokens == {f"Bearer {new}"}
    assert len(api.of("results")) == 1
    assert caplog.text.count("There is no token yet.") == 1
    assert new not in caplog.text

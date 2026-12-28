"""Map steps: the runner carries them out with rffm-maps."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi
from test_runner import run_one

from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.mapsteps import ProjectReport
from rffm_simulation_engine.runner.settings import Settings


@pytest.fixture
def settings(settings: Settings, maps: Path) -> Settings:
    return replace(settings, maps_command=str(maps))


@pytest.fixture
def project(workspace: Path) -> Path:
    (workspace / "basin" / "maps.toml").write_text("")
    return workspace / "basin"


def step(api: FakeApi, name: object, path: str = "basin/maps.toml", **more: object) -> None:
    api.add_job(path, "map_step", {"step": name} | more)


def test_a_step_sends_its_result(settings: Settings, api: FakeApi, project: Path) -> None:
    chosen = {"terrain.outlet": [1.5, 2], "terrain.gauges": None, "project.name": "; rm -rf ~"}
    step(api, "outlet", set=chosen, maps=["flowdir"])
    assert run_one(settings)
    assert "map_steps" in api.of("next")[0]["features"]
    [result] = api.of("results")
    assert result["note"] == "written to basin/maps.toml"  # no folder names of this computer
    assert result["previews"][0]["data"] == "/ab/cd/ef"
    command, choices, rest = json.loads((project / "step.json").read_text())
    assert command == ["step", str(project / "maps.toml"), "outlet"]
    assert choices == chosen and rest == ["--map=flowdir"]


def test_the_reason_of_a_failure_is_told(settings: Settings, api: FakeApi, project: Path) -> None:
    step(api, "fill")
    step(api, "slope")
    assert run_one(settings) and run_one(settings)
    first, second = api.of("failure")
    assert first["error"] == "no file basin/dem.asc"
    assert "stopped during the map step" in second["error"]


@pytest.mark.parametrize(
    ("name", "path", "more", "error"),
    [
        ("--help", "basin/maps.toml", {}, "not written as it should"),
        (None, "basin/maps.toml", {}, "not written as it should"),
        ("fill", "basin/maps.toml", {"set": {"x": 1}}, "not written as it should"),
        ("look", "basin/maps.toml", {"maps": ["../x"]}, "not written as it should"),
        ("fill", "basin/config.json", {}, "maps.toml"),
        ("fill", "../maps.toml", {}, "not found"),
        ("new", "nothing/maps.toml", {}, "folder was not found"),
        ("new", "../maps.toml", {}, "outside the workspace"),
    ],
)
def test_a_step_that_is_not_allowed(
    settings: Settings, api: FakeApi, project: Path, name: object, path: str, more: dict, error: str
) -> None:
    step(api, name, path, **more)
    assert run_one(settings)
    assert error in api.of("failure")[0]["error"]
    assert not (project / "step.json").exists()


def test_a_new_project_has_no_settings_file_yet(
    settings: Settings, api: FakeApi, workspace: Path
) -> None:
    step(api, "new")
    assert run_one(settings)
    assert len(api.of("results")) == 1


def test_without_the_map_program(settings: Settings, api: FakeApi, project: Path) -> None:
    settings = replace(settings, maps_command="")
    step(api, "outlet")
    assert run_one(settings)
    assert "map_steps" not in api.of("next")[0]["features"]
    assert "not installed" in api.of("failure")[0]["error"]


def test_the_list_of_projects(settings: Settings, api: FakeApi, maps: Path) -> None:
    good = {"path": "a/maps.toml", "title": "A", "problem": None, "done": 3, "steps": 16}
    odd = good | {"problem": f"{settings.workspace}/a/x is wrong", "values": [1], "done": -1}
    folders = [{"path": "b", "files": ["dem.asc", "../x", "/etc/x", 3]}, {"path": "/etc"}]
    listed = {"projects": [good, odd, {"path": "../x/maps.toml"}, 1], "folders": folders}
    maps.with_name("projects.json").write_text(json.dumps(listed))
    report = ProjectReport(settings, Api(api.url, TOKEN))
    report.tell()
    assert api.of("projects") == [
        {
            "projects": [good, good | {"problem": "a/x is wrong", "done": 0}],
            "folders": [{"path": "b", "files": ["dem.asc"]}],
        }
    ]


def test_the_list_stays_here_when_the_owner_wants(settings: Settings, api: FakeApi) -> None:
    ProjectReport(replace(settings, share_basin_list=False), Api(api.url, TOKEN)).tell()
    assert api.of("projects") == [] and api.removed == ["/api/runner/projects"]

"""The list of basins that the runner sends."""

import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi
from test_runner import write_config

from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.basins import BasinReport, find_basins
from rffm_simulation_engine.runner.settings import Settings
from rffm_simulation_engine.runner.work import Runner

CREEK = {
    "path": "creek/config.json",
    "title": "Mill creek",
    "kind": "basin",
    "basin": None,
    "second_tables": ["_2"],
    "problem": None,
}
OTHER = CREEK | {"path": "other/config.json", "second_tables": []}


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def report(settings: Settings, api: FakeApi, clock: Clock) -> BasinReport:
    return BasinReport(settings, Api(api.url, TOKEN), clock)


def found(model: Path, *entries: object, truncated: bool = False) -> None:
    text = json.dumps({"settings": entries, "truncated": truncated, "created": "now"})
    model.with_name("list.json").write_text(text)


def paths(api: FakeApi) -> list[list[str]]:
    return [[entry["path"] for entry in body["settings"]] for body in api.of("basins")]


def test_it_sends_the_list_when_it_changed(
    report: BasinReport, api: FakeApi, model: Path, clock: Clock
) -> None:
    found(model, CREEK)
    report.tell()
    assert api.of("basins") == [{"settings": [CREEK], "truncated": False}]
    found(model, CREEK, OTHER)
    clock.now = 59
    report.tell()
    assert len(api.of("basins")) == 1  # it does not look all the time
    clock.now = 60
    report.tell()
    found(model, OTHER)
    report.tell(now=True)
    assert paths(api)[1:] == [["creek/config.json", "other/config.json"], ["other/config.json"]]
    clock.now = 659
    report.tell()
    assert len(api.of("basins")) == 3
    clock.now = 720
    report.tell()  # nothing changed, but the website shows how old the list is
    assert len(api.of("basins")) == 4


def test_the_list_names_no_folders_and_nothing_unknown(
    settings: Settings, model: Path, workspace: Path
) -> None:
    odd = CREEK | {"problem": f"Cannot read {workspace}/creek/x.json", "values": [1.25]}
    unusable = [
        CREEK | {"path": path}
        for path in ("/etc/x.json", "../x.json", "a:b/x.json", "a\\b.json", "~/x.json", "", 3)
    ]
    found(model, odd, *unusable, CREEK | {"kind": "new"}, "x", truncated=True)
    assert find_basins(settings) == {
        "settings": [CREEK | {"problem": "Cannot read creek/x.json"}],
        "truncated": True,
    }
    found(model, *[CREEK] * 201)
    many = find_basins(settings)
    assert (len(many["settings"]), many["truncated"]) == (200, True)


def test_an_old_model_is_named_once(
    report: BasinReport, api: FakeApi, model: Path, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(3):
        report.tell(now=True)
    assert api.of("basins") == []
    assert caplog.text.count("cannot list the basins") == 1
    found(model, CREEK)
    report.tell(now=True)
    assert len(api.of("basins")) == 1


def test_an_old_api_is_asked_again_much_later(
    report: BasinReport,
    api: FakeApi,
    model: Path,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    found(model, CREEK)
    api.answers["basins"] = [(404, {"detail": "Not Found"})] * 2
    for clock.now in (0, 60, 120, 599, 660, 720, 1320):
        report.tell()
    assert len(api.of("basins")) == 3
    assert caplog.text.count("The list of basins was not taken") == 1


def test_the_list_is_sent_again_after_a_lost_connection(
    report: BasinReport, api: FakeApi, model: Path, clock: Clock
) -> None:
    found(model, CREEK)
    report.tell()
    found(model, OTHER)
    api.answers["basins"] = [(500, {})]
    for clock.now in (60, 120, 180):
        report.tell()
    assert paths(api)[1:] == [["other/config.json"]] * 2


def test_the_owner_can_keep_the_list(settings: Settings, api: FakeApi, model: Path) -> None:
    found(model, CREEK)
    report = BasinReport(replace(settings, share_basin_list=False), Api(api.url, TOKEN))
    for _ in range(2):
        report.tell(now=True)
    assert api.of("basins") == []
    assert api.removed == ["/api/runner/basins"]


class Done(Exception):
    pass


@pytest.mark.parametrize("listed", [True, False])
def test_runs_go_on_with_and_without_a_list(
    settings: Settings,
    api: FakeApi,
    workspace: Path,
    model: Path,
    listed: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    if listed:
        found(model, CREEK)
    write_config(workspace)
    api.add_job("basin/config.json")

    def sleep(seconds: float) -> None:
        raise Done

    with pytest.raises(Done):
        Runner(settings, Api(api.url, TOKEN), sleep=sleep).run_forever()
    assert len(api.of("results")) == 1
    assert len(api.of("basins")) == (1 if listed else 0)


def test_new_settings_are_used_for_the_list_too(
    settings: Settings, api: FakeApi, model: Path
) -> None:
    found(model, CREEK)
    states = [settings, settings, replace(settings, share_basin_list=False)]

    def sleep(seconds: float) -> None:
        if len(states) == 1 and api.removed:
            raise Done

    def reload() -> Settings:
        return states.pop(0) if len(states) > 1 else states[0]

    with pytest.raises(Done):
        Runner(settings, Api(api.url, TOKEN), sleep=sleep, reload=reload).run_forever()
    assert len(api.of("basins")) == 1

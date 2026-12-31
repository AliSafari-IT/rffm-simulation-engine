"""Discharge and water levels that a run itself gives to SFINCS, and files that were uploaded."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest
from conftest import TOKEN, FakeApi
from test_sfincs import change_model, flood, program, start  # noqa: F401

from rffm_simulation_engine.flood.inflow import FloodError
from rffm_simulation_engine.flood.series import Series, read_series
from rffm_simulation_engine.flood.sfincs import read_settings
from rffm_simulation_engine.runner import uploads
from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.uploads import fetch_uploads
from rffm_simulation_engine.solvers import RunConfig, SolverError, execute

pytest.importorskip("netCDF4")
pytest.importorskip("pyproj")

WIDE = "time,value\n2021-07-13T00:00,0\n2021-07-14T00:00,10\n2021-07-14T01:00,30\n2021-07-15,1\n"
CSV = WIDE.replace("2021-07-15,1", "2021-07-15T00:00,30")
RIVER = {"type": "discharge", "name": "mill", "at": [500050, 5600050]}
SEA = {"type": "water_level", "name": "sea", "at": [500600, 5600200]}
CORNERS = "2 1 1 1 1 1\n" + "1 1 1 1 1 1\n" * 3


def model_file(tmp_path: Path, name: str) -> list[str]:
    return (tmp_path / "run/model" / name).read_text().splitlines()


def test_discharge_from_a_file_and_a_constant(start, workspace, tmp_path) -> None:  # noqa: F811
    (workspace / "basin/mill.csv").write_text(CSV)
    side = {"type": "discharge", "name": "side", "at": [500150, 5600050], "value": 2}
    adapter = start(boundaries=[RIVER | {"path": "basin/mill.csv"}, side])
    outputs = execute(adapter, every=0.05)
    assert model_file(tmp_path, "run.src") == [
        '500050.000 5600050.000 "mill"',
        '500150.000 5600050.000 "side"',
    ]
    # The run ends at 02:00, between two rows.
    assert model_file(tmp_path, "run.dis") == ["0 10 2", "3600 30 2", "7200 30 2"]
    # 20 and 30 m3/s for an hour each, and 2 m3/s all the time
    assert outputs.summary["inflow_million_m3"] == pytest.approx(54 * 3600 / 1e6, abs=1e-3)
    adapter.pack_results(tmp_path / "results.json", observed=False)
    flow = json.loads((tmp_path / "results.json").read_text())["inflow"]
    assert flow["model"] == "given values" and flow["dt_hours"] == 1
    assert flow["points"] == [
        {"name": "mill", "q_m3s": [20, 30]},
        {"name": "side", "q_m3s": [2, 2]},
    ]


def test_discharge_at_a_named_place_is_shared(start, tmp_path) -> None:  # noqa: F811
    start(boundaries=[RIVER | {"at": "upstream", "value": 8}]).prepare()
    assert len(model_file(tmp_path, "run.src")) == 2
    assert model_file(tmp_path, "run.dis") == ["0 4 4", "7200 4 4"]


def test_a_water_level_beside_river_flow(start, workspace, tmp_path) -> None:  # noqa: F811
    (workspace / "flood/sfincs.msk").write_text(CORNERS)
    inflow = {"type": "inflow_file", "path": "basin/inflow.json"}
    # The first row of the grid is its south, so the river must not enter in the changed cell.
    (workspace / "flood/rffm-flood.json").write_text(
        '{"inflow": {"upstream": [[500150, 5600050]]}}'
    )
    start(boundaries=[inflow, SEA | {"value": -1.5}]).prepare()
    assert model_file(tmp_path, "run.bnd") == ["500600.000 5600200.000"]
    assert model_file(tmp_path, "run.bzs") == ["0 -1.5", "7200 -1.5"]
    settings = read_settings((tmp_path / "run/model/sfincs.inp").read_text())
    assert (settings["bzsfile"], settings["disfile"]) == ("run.bzs", "wetspa.dis")


@pytest.mark.parametrize(
    ("boundaries", "code", "message"),
    [
        ([RIVER | {"value": -1}], "input_invalid", "must not be below 0"),
        ([RIVER | {"at": "mill", "value": 1}], "input_invalid", "takes it at upstream"),
        ([RIVER | {"at": [1, 2], "value": 1}], "input_invalid", "outside the grid"),
        ([RIVER | {"path": "basin/none.csv"}], "input_missing", "not found"),
        ([RIVER | {"path": "basin/short.csv"}], "input_invalid", "Choose another period"),
        (
            [RIVER | {"value": 1}, {"type": "inflow_file", "path": "basin/inflow.json"}],
            "unsupported",
            "not both",
        ),
        ([RIVER | {"value": 1}, SEA | {"value": 1}], "input_invalid", "mask value 2"),
        ([RIVER | {"value": 1}, SEA | {"at": "sea", "value": 1}], "unsupported", 'place "sea"'),
    ],
)
def test_boundaries_that_are_refused(
    start,  # noqa: F811
    workspace: Path,
    boundaries: list,
    code: str,
    message: str,
) -> None:
    short = "time,value\n2021-07-14T00:00,1\n2021-07-14T01:00,1\n"
    (workspace / "basin/short.csv").write_text(short)
    with pytest.raises(SolverError, match=message) as problem:
        start(boundaries=boundaries).prepare()
    assert problem.value.error.code == code


def test_water_levels_far_away_or_twice(start, workspace: Path) -> None:  # noqa: F811
    (workspace / "flood/sfincs.msk").write_text("1 1 1 1 1 1\n" * 3 + "2 2 2 2 2 2\n")
    boundaries = [RIVER | {"value": 1}, SEA | {"at": [4.5, 50.5], "value": 1}]
    adapter = start(boundaries=boundaries)
    with pytest.raises(SolverError, match="far outside the flood model.*EPSG:32631"):
        adapter.prepare()


def test_water_levels_of_the_model_stay(start, workspace: Path) -> None:  # noqa: F811
    (workspace / "flood/sea.bzs").write_text("0 1\n")
    change_model(workspace, bzsfile="sea.bzs")
    with pytest.raises(SolverError, match="already has water levels"):
        start(boundaries=[RIVER | {"value": 1}, SEA | {"value": 1}]).prepare()


def test_the_volume_of_a_part() -> None:
    hours = [datetime(2021, 1, 1, hour) for hour in range(4)]
    series = Series(hours, [0, 10, 10, 0])
    assert series.sums(hours) == [0, 5 * 3600, 15 * 3600, 20 * 3600]
    part = series.during(datetime(2021, 1, 1, 0, 30), datetime(2021, 1, 1, 2, 30))
    assert part.values == [5, 10, 10, 5]
    assert part.sums([part.times[-1]]) == [pytest.approx((3.75 + 10 + 3.75) * 3600)]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "first line"),
        ("time;value\n", "first line"),
        ("time,value\n2021-07-14T00:00,1\n", "at least two rows"),
        ("time,value\n2021-07-14T00:00,1,5\n", "line 2: there must be one time"),
        ("time,value\n2021-07-14T00:00Z,1\n", "line 2: the time must look like"),
        ("time,value\n2021-02-30T00:00,1\n", "line 2: the time must look like"),
        ("time,value\n2021-07-14T00:00,1\n2021-07-14 00:00,1\n", "line 3: the time is not after"),
        ("time,value\n2021-07-14T00:00,\n", "line 2: the value must be a number"),
        ("time,value\n2021-07-14T00:00,nan\n", "line 2: the value must be a number"),
        ("time,value\n2021-07-14T00:00,1e999\n", "line 2: the value must be a number"),
        ("time,value\n2021-07-14T00:00,-1\n", "line 2: the value must not be below 0"),
    ],
)
def test_wrong_series(tmp_path: Path, text: str, message: str) -> None:
    file = tmp_path / "q.csv"
    file.write_text(text)
    with pytest.raises(FloodError, match=message):
        read_series(file, "q.csv", lowest=0)


def test_a_series_of_a_spreadsheet(tmp_path: Path) -> None:
    file = tmp_path / "q.csv"
    file.write_bytes(
        b"\xef\xbb\xbfTime, Value\r\n2021-07-14 00:00:00, 1.5\r\n2021-07-14T01:00,2\r\n,\r\n"
    )
    assert read_series(file, "q.csv").values == [1.5, 2]


def uploaded(content: bytes, ending: str = "csv") -> tuple[str, RunConfig]:
    sha256 = hashlib.sha256(content).hexdigest()
    path = f"rffm-uploads/{sha256}.{ending}"
    boundaries = [RIVER | {"path": path}, SEA | {"value": 1}]
    domain = {"path": "flood"}
    return sha256, RunConfig(solver="sfincs", title="x", domain=domain, boundaries=boundaries)


def test_an_uploaded_file_is_fetched_once(api: FakeApi, workspace: Path) -> None:
    sha256, config = uploaded(CSV.encode())
    api.files[sha256] = [(503, b""), (200, b"broken"), (200, CSV.encode())]
    waits: list[float] = []
    for _ in range(2):
        fetch_uploads(config, workspace, Api(api.url, TOKEN), waits.append)
    folder = workspace / "rffm-uploads"
    assert [file.name for file in folder.iterdir()] == [f"{sha256}.csv"]
    assert (folder / f"{sha256}.csv").read_text() == CSV
    assert len(waits) == 2 and api.files[sha256] == []
    # A file that was changed by hand is not what the run asks for.
    (folder / f"{sha256}.csv").write_text("other")
    api.files[sha256] = [(200, CSV.encode())]
    fetch_uploads(config, workspace, Api(api.url, TOKEN), waits.append)
    assert (folder / f"{sha256}.csv").read_text() == CSV


def test_an_uploaded_file_that_does_not_come(api: FakeApi, workspace: Path) -> None:
    sha256, config = uploaded(b"x")
    api.files[sha256] = [(404, b'{"detail": "There is no such file."}')]
    with pytest.raises(SolverError, match="There is no such file"):
        fetch_uploads(config, workspace, Api(api.url, TOKEN))
    api.files[sha256] = [(200, b"broken")] * uploads.TRIES
    with pytest.raises(SolverError, match="not the file that was uploaded"):
        fetch_uploads(config, workspace, Api(api.url, TOKEN), lambda seconds: None)
    assert not (workspace / "rffm-uploads").exists()


def test_uploads_never_leave_the_workspace(api: FakeApi, workspace: Path, tmp_path: Path) -> None:
    _, config = uploaded(b"x")
    (tmp_path / "elsewhere").mkdir()
    (workspace / "rffm-uploads").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(SolverError, match="not a normal folder"):
        fetch_uploads(config, workspace, Api(api.url, TOKEN))

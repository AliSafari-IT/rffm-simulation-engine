import json
import math
import struct
from datetime import datetime
from pathlib import Path

import pytest

from rffm_simulation_engine.flood.cli import main
from rffm_simulation_engine.flood.inflow import FloodError, Inflow, Point, from_wetspa
from rffm_simulation_engine.flood.sfincs import read_settings, write

HEADER = "ncols 4\nnrows 3\nxllcorner 1000\nyllcorner 2000\ncellsize 100\nNODATA_value -9999\n"
LINK = "1 -9999 -9999 2\n1 3 3 2\n-9999 -9999 3 -9999\n"
HOURS = "5 9 9 6\n4 3 2 4\n9 9 1 9\n"
GAUGES = [
    {"name": "west", "subbasin": 1, "area_km2": 0.5, "upstream_subbasins": [1]},
    {"name": "east", "subbasin": 2, "area_km2": 0.25, "upstream_subbasins": [2]},
    {"name": "outlet", "subbasin": 3, "area_km2": 1.0, "upstream_subbasins": [1, 2, 3]},
]


@pytest.fixture
def output(tmp_path: Path) -> Path:
    """The output folder of a WetSpa run of four hours."""
    grids, folder = tmp_path / "grids", tmp_path / "output"
    grids.mkdir()
    folder.mkdir()
    (grids / "Link.asc").write_text(HEADER + LINK)
    (grids / "t0_h.asc").write_text(HEADER + HOURS)
    (folder / "config.nml").write_text(f"&run\n  title = 'x',\n  grid_dir = '{grids}',\n/\n")
    lines = ["time," + ",".join(f"{g['name']}_qs_m3s,{g['name']}_q_m3s" for g in GAUGES)]
    for hour in range(4):
        lines.append(f"2021-07-14T0{hour}:00, 0, {hour + 1}, 0, {10 * (hour + 1)}, 0, 99")
    (folder / "gauges.csv").write_text("\n".join(lines) + "\n")
    change_run(folder)
    return folder


def change_run(folder: Path, **changes: object) -> None:
    run = {"title": "test", "version": "2.0.0", "variant": "semi", "time_steps": 4, "dt_hours": 1}
    (folder / "run.json").write_text(json.dumps(run | {"gauges": GAUGES} | changes))


@pytest.fixture
def inflow() -> Inflow:
    points = [Point("west", 1050, 2150, 0.5, [1, 2, 3, 4]), Point("east", 1350, 2150, 0.2, [8] * 4)]
    return Inflow("test", "WetSpa", "EPSG:32631", datetime(2021, 7, 13, 23), 1, points)


@pytest.fixture
def model(tmp_path: Path) -> Path:
    """A SFINCS model of 4 x 3 cells of 100 m. Its south-eastern cell is not active."""
    folder = tmp_path / "model"
    folder.mkdir()
    change_model(folder)
    (folder / "sfincs.msk").write_text("1 1 1 0\n1 1 1 1\n1 1 1 1\n")
    return folder


def change_model(folder: Path, **changes: object) -> None:
    settings = {"mmax": 4, "nmax": 3, "dx": 100, "dy": 100, "x0": 1000, "y0": 2000}
    settings |= {"epsg": 32631, "tstart": "20210714 000000", "tstop": "20210714 030000"}
    settings |= {"inputformat": "asc", "mskfile": "sfincs.msk"} | changes
    lines = [f"{key} = {value}" for key, value in settings.items() if value is not None]
    (folder / "sfincs.inp").write_text("\n".join(lines) + "\n")


def test_flow_and_place_of_the_gauges(output: Path) -> None:
    inflow = from_wetspa(output, "epsg:32631", ["west", "east"])
    west, east = inflow.points
    assert (west.x, west.y, west.q_m3s) == (1050, 2150, [1, 2, 3, 4])
    assert (east.x, east.y, east.q_m3s) == (1350, 2150, [10, 20, 30, 40])
    assert inflow.start == datetime(2021, 7, 13, 23)  # WetSpa names a step by its end
    assert inflow.end == datetime(2021, 7, 14, 3)
    assert inflow.crs == "EPSG:32631"


def test_of_equal_cells_the_first_column_is_the_outlet(output: Path) -> None:
    grids = output.parent / "grids"
    (grids / "t0_h.asc").write_text(HEADER + "5 9 9 6\n4 1 1 4\n9 9 1 9\n")
    [point] = from_wetspa(output, "32631", ["outlet"]).points
    assert (point.x, point.y) == (1150, 2150)


def test_grids_with_the_centre_of_the_corner_cell(output: Path, tmp_path: Path) -> None:
    moved = tmp_path / "moved"
    moved.mkdir()
    header = HEADER.replace("xllcorner 1000", "xllcenter 1050")
    header = header.replace("yllcorner 2000", "yllcenter 2050")
    (moved / "link.asc").write_text(header + LINK)
    (moved / "t0_h.asc").write_text(header + HOURS)
    [point] = from_wetspa(output, "32631", ["outlet"], moved).points
    assert (point.x, point.y) == (1250, 2050)


def test_the_file_comes_back_the_same_and_names_no_folders(inflow: Inflow, tmp_path: Path) -> None:
    file = tmp_path / "inflow.json"
    inflow.save(file)
    assert Inflow.load(file) == inflow
    assert str(tmp_path) not in file.read_text()


@pytest.mark.parametrize(
    ("run", "gauges", "crs", "message"),
    [
        ({}, [], "32631", "twice"),
        ({}, ["north"], "32631", "no gauge"),
        ({"gauges": []}, [], "32631", "has no gauges"),
        ({"flow_possible": False}, ["west"], "32631", "Correct the parameters"),
        ({"time_steps": 5}, ["west"], "32631", "not from the same run"),
        ({"dt_hours": 24}, ["west"], "32631", "do not follow"),
        ({}, ["west"], "Lambert", "not a coordinate system"),
    ],
)
def test_runs_that_cannot_be_used(
    output: Path, run: dict, gauges: list[str], crs: str, message: str
) -> None:
    change_run(output, **run)
    with pytest.raises(FloodError, match=message):
        from_wetspa(output, crs, gauges)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"schema": 2}, "can read"),
        ({"points": []}, "no points"),
        ({"dt_hours": "soon"}, "damaged"),
        ({"points": [{"name": "a b", "x": 1, "y": 1, "area_km2": 1, "q_m3s": [1]}]}, "letters"),
        ({"points": [{"name": "a", "x": 1, "y": 1, "area_km2": 1, "q_m3s": [-1]}]}, "negative"),
    ],
)
def test_damaged_inflow_files(inflow: Inflow, tmp_path: Path, change: dict, message: str) -> None:
    file = tmp_path / "inflow.json"
    inflow.save(file)
    file.write_text(json.dumps(json.loads(file.read_text()) | change))
    with pytest.raises(FloodError, match=message):
        Inflow.load(file)


def test_flow_is_held_during_each_step(inflow: Inflow, model: Path) -> None:
    change_model(model, tref="20210713 220000", tstart="20210713 233000", tstop="20210714 013000")
    written = write(inflow, model)
    assert (model / "wetspa.src").read_text() == (
        '1050.000 2150.000 "west"\n1350.000 2150.000 "east"\n'
    )
    assert (model / "wetspa.dis").read_text().splitlines() == [
        "3600 1 8",
        "7200 1 8",
        "7201 2 8",
        "10800 2 8",
        "10801 3 8",
        "14400 3 8",
    ]
    # Half an hour of the first and of the third step are outside the run of the flood model.
    assert written.volumes_m3 == {"west": 1800 + 7200 + 5400, "east": 8 * 7200}


def test_the_settings_keep_everything_else(inflow: Inflow, model: Path) -> None:
    path = model / "sfincs.inp"
    path.write_bytes(b"# caf\xe9\r\n" + path.read_bytes().replace(b"\n", b"\r\n"))
    before = path.read_bytes()
    write(inflow, model)
    once = path.read_bytes()
    assert once == before + b"srcfile         = wetspa.src\r\ndisfile         = wetspa.dis\r\n"
    write(inflow, model)
    assert path.read_bytes() == once


def test_settings_are_read_as_sfincs_reads_them() -> None:
    text = "#dx = 1\n dx\t= 5 # metres\ndx = 6\nnothing\n"
    assert read_settings(text) == {"dx": "5"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"srcfile": "sfincs.src"}, "already has river inflow"),
        ({"netsrcdisfile": "rivers.nc"}, "already has river inflow"),
        ({"epsg": 32615}, "must be the same"),
        ({"epsg": None}, "does not name"),
        ({"tstart": "20210713 220000"}, "the inflow covers"),
        ({"tstop": "20210714 040000"}, "the inflow covers"),
        ({"tstop": "tomorrow"}, "not a time"),
        ({"tref": "20200101 000000"}, "Set tref"),
        ({"x0": 1100}, "west .* outside the grid"),
        ({"y0": 2200}, "west .* outside the grid"),
        ({"y0": 2100}, "east .* not in an active cell"),
        ({"dx": None}, "dx in sfincs.inp is missing"),
        ({"qtrfile": "sfincs.nc"}, "quadtree"),
        ({"mmax": 5}, "does not fit"),
        ({"mskfile": "other.msk"}, "Cannot read other.msk"),
    ],
)
def test_models_that_cannot_be_used(
    inflow: Inflow, model: Path, change: dict, message: str
) -> None:
    change_model(model, **change)
    before = (model / "sfincs.inp").read_bytes()
    with pytest.raises(FloodError, match=message):
        write(inflow, model)
    assert (model / "sfincs.inp").read_bytes() == before
    assert not (model / "wetspa.src").exists()


def test_binary_mask(inflow: Inflow, model: Path) -> None:
    cells = [1, 2, 3, 11]  # numbered from 1, along the columns; west is cell 2 and east cell 11
    (model / "sfincs.ind").write_bytes(struct.pack("<5i", len(cells), *cells))
    (model / "sfincs.msk").write_bytes(bytes([1, 1, 1, 1]))
    change_model(model, inputformat="bin", indexfile="sfincs.ind")
    write(inflow, model)
    (model / "sfincs.msk").write_bytes(bytes([1, 1, 1, 3]))
    with pytest.raises(FloodError, match="east .* not in an active cell"):
        write(inflow, model)
    (model / "sfincs.msk").write_bytes(bytes([1, 1, 1]))
    with pytest.raises(FloodError, match="does not fit"):
        write(inflow, model)


def test_rotated_grid(model: Path) -> None:
    # The grid turns 90 degrees, so its columns run north and its rows run west.
    change_model(model, rotation=90, x0=1300)
    angle = math.radians(90)
    for column, row, active in ((0, 0, True), (3, 0, False), (3, 2, True)):
        along, across = (column + 0.5) * 100, (row + 0.5) * 100
        x = 1300 + math.cos(angle) * along - math.sin(angle) * across
        y = 2000 + math.sin(angle) * along + math.cos(angle) * across
        points = [Point("a", x, y, 1, [1] * 4)]
        inflow = Inflow("t", "WetSpa", "EPSG:32631", datetime(2021, 7, 13, 23), 1, points)
        if active:
            write(inflow, model)
        else:
            with pytest.raises(FloodError, match="not in an active cell"):
                write(inflow, model)


def test_command(output: Path, model: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = output.parent / "inflow.json"
    chosen = ["--gauge", "west", "--gauge", "east"]
    assert main(["inflow", str(output), "--crs", "EPSG:32631", *chosen, "-o", str(file)]) == 0
    assert main(["sfincs", str(file), str(model)]) == 0
    assert "west: 3.24e+04 m3" in capsys.readouterr().out
    assert main(["inflow", str(output), "--crs", "EPSG:32631", "-o", str(file)]) == 1
    assert "twice" in capsys.readouterr().err

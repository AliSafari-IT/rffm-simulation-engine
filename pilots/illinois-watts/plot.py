"""Draw the measured and the simulated levels of a run, and a map of its largest depths.

python plot.py data runs/base runs/base/result.png
"""

import argparse
from datetime import timedelta
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
from fetch import CELL, FLOODS, SOUTH, WEST
from matplotlib.colors import LinearSegmentedColormap
from netCDF4 import Dataset, chartostring
from pilot import GAUGES, measured

INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
MEASURED, SIMULATED = "#191919", "#257de0"
DEPTH = LinearSegmentedColormap.from_list("depth", ["#d6e6fb", "#257de0", "#0b2f5c"])
PLACES = {"frances": "Lake Frances", "watts": "Watts"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path)
    parser.add_argument("folder", type=Path, help="folder of a finished run")
    parser.add_argument("picture", type=Path)
    parser.add_argument("--flood", choices=FLOODS, default="2022-05")
    options = parser.parse_args()
    start, stop = FLOODS[options.flood]

    with Dataset(options.folder / "sfincs_his.nc") as file:
        seconds = np.asarray(file["time"][:], "f8")
        names = [str(name).strip() for name in chartostring(file["station_name"][:])]
        levels = np.ma.filled(file["point_zs"][:], np.nan)
    with Dataset(options.folder / "sfincs_map.nc") as file:
        top_level = np.ma.filled(file["zsmax"][-1], np.nan)
    # The level of a cell above the 2 m map shows what is dry inside the cell
    ground = np.load(options.data / "ground.npy")[::-1]
    rows, columns = ground.shape
    size = columns // top_level.shape[1]
    depth = top_level.repeat(size, 0).repeat(size, 1) - ground
    x = WEST + CELL * np.arange(columns + 1)
    y = SOUTH + CELL * np.arange(rows + 1)

    plt.rcParams.update({"font.size": 10, "text.color": INK, "axes.labelcolor": MUTED})
    figure = plt.figure(figsize=(11, 9.5), layout="constrained")
    top, bottom = figure.subfigures(2, 1, height_ratios=[1, 1.5])
    top.suptitle("Water level, m above NAVD88 (days in UTC)", x=0.01, ha="left", fontsize=11)
    for number, (axes, (gauge, place)) in enumerate(
        zip(top.subplots(1, 2), PLACES.items(), strict=True)
    ):
        time, level = measured(options.data, options.flood, gauge, "stage_ft")
        shown = (time >= 0) & (time <= (stop - start).total_seconds())
        lines = (
            (time[shown], level[shown], MEASURED, "Measured"),
            (seconds, levels[:, names.index(gauge)], SIMULATED, "Simulated"),
        )
        for when, values, color, label in lines:
            dates = [start + timedelta(seconds=float(value)) for value in when]
            axes.plot(dates, values, color=color, lw=2, label=label)
        axes.set_title(place, loc="left", fontsize=10)
        axes.set_xlim(start + timedelta(hours=12), stop)
        axes.xaxis.set_major_locator(mdates.DayLocator())
        axes.xaxis.set_major_formatter(mdates.DateFormatter("%-d %b"))
        axes.grid(axis="y", color=GRID, lw=0.8)
        axes.tick_params(colors=MUTED, length=0)
        axes.spines[["top", "right", "left"]].set_visible(False)
        axes.spines["bottom"].set_color(GRID)
        if number == 0:
            axes.legend(frameon=False, loc="upper right")

    axes = bottom.subplots()
    title = "Largest simulated depth above the ground, or above the usual water in the river, m"
    axes.set_title(title, loc="left", fontsize=11)
    wet = np.where(depth > 0.1, depth, np.nan)
    picture = axes.pcolormesh(x, y, wet, cmap=DEPTH, vmin=0, vmax=10, rasterized=True)
    for gauge, (px, py, _) in GAUGES.items():
        axes.plot(px, py, "o", ms=8, color="#eb6834", mec="white", mew=2)
        place = {"siloam": "Siloam Springs", **PLACES}[gauge]
        side = "right" if gauge == "watts" else "left"
        axes.annotate(
            place,
            (px, py),
            xytext=(-8 if side == "right" else 8, 9),
            textcoords="offset points",
            ha=side,
            bbox={"fc": "white", "ec": "none", "pad": 1.5, "alpha": 0.85},
        )
    axes.plot([354900, 355900], [3995500, 3995500], color=INK, lw=2)
    axes.text(355400, 3995560, "1 km", ha="center", va="bottom")
    axes.set_aspect("equal")
    axes.axis("off")
    bottom.colorbar(picture, ax=axes, shrink=0.6, extend="max").outline.set_visible(False)
    figure.savefig(options.picture, dpi=200)


if __name__ == "__main__":
    main()

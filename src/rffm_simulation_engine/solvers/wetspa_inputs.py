"""Which files a WetSpa run reads, and their SHA-256.

Two runs can only be compared when it is known in what they differ. A path does not tell that,
because the file behind it can change. So the results name the SHA-256 of every input, under a
name that says what it is for and not where it is.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

#: The settings with the path of a file, and the one with the folder of the maps.
TABLES = ("precip_file", "pet_file", "temp_file")
GRIDDED = ("precip_grid_file", "pet_grid_file", "temp_grid_file")
OBSERVED = "obs_discharge_file"
GRID_DIR = "grid_dir"
GAUGE_OBSERVED = "gauge_obs_file"
PATHS = (*TABLES, *GRIDDED, OBSERVED, GRID_DIR)

_NAMELIST = re.compile(r"^\s*(\w+) = '(.*)',?\s*$")
# The name of a gauge has its subbasin on the same line, and the file a line of its own.
_GAUGE_NAME = re.compile(r"^\s*gauge_name\((\d+)\) = '(\w+)'")
_GAUGE_FILE = re.compile(r"^\s*gauge_obs_file\((\d+)\) = '(.*)',?\s*$")


def read_settings(file: Path, seen: tuple[Path, ...] = ()) -> dict[str, Any]:
    """The settings of a basin with everything that it ``extends``, and absolute paths.

    Only for the gauges and the paths. WetSpa puts the settings of the run together itself, and
    ``used_paths`` compares the two afterwards. Raises ValueError or OSError when the files are
    not right; the input check of WetSpa explains that better.
    """
    file = file.resolve(strict=True)
    if file in seen:
        raise ValueError("the settings extend themselves")
    data = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("the settings are not a JSON object")
    base = data.pop("extends", None)
    for name in PATHS:
        if isinstance(data.get(name), str):
            data[name] = str(file.parent / data[name])
    if isinstance(data.get("gauges"), list):
        data["gauges"] = [
            {**g, "obs_file": str(file.parent / g["obs_file"])}
            if isinstance(g, dict) and isinstance(g.get("obs_file"), str)
            else g
            for g in data["gauges"]
        ]
    if base is None:
        return data
    if not isinstance(base, str):
        raise ValueError("the settings extend something that is no file")
    return read_settings(file.parent / base, (*seen, file)) | data


def used_paths(namelist: Path) -> dict[str, Any]:
    """The paths that WetSpa itself gave to the model, from ``config.nml`` in its output."""
    found: dict[str, Any] = {}
    gauges: dict[str, dict[str, str]] = {}
    for line in namelist.read_text(encoding="utf-8").splitlines():
        match = _NAMELIST.match(line)
        if match and match[1] in PATHS and match[2]:
            found[match[1]] = match[2].replace("''", "'")
        elif match := _GAUGE_NAME.match(line):
            gauges[match[1]] = {"name": match[2]}
        elif match := _GAUGE_FILE.match(line):
            gauges[match[1]]["obs_file"] = match[2].replace("''", "'")
    return found | {"gauges": list(gauges.values())}


def hash_inputs(settings: dict[str, Any]) -> dict[str, str]:
    """The SHA-256 of each table and of each map, such as ``grid_dir/runoff_co.asc``.

    The measured flow of a gauge is ``gauge_obs_file/<name of the gauge>``.
    """
    found = {}
    for name in PATHS:
        path = settings.get(name)
        if not path:
            continue
        if name == GRID_DIR:
            for grid in sorted(Path(path).iterdir()):
                if grid.suffix.lower() == ".asc" and grid.is_file():
                    found[f"{name}/{grid.name}"] = _sha256(grid)
            continue
        found[name] = _sha256(Path(path))
        if name in GRIDDED:
            found[f"{name}/header"] = _sha256(Path(path).with_suffix(".hdr"))
    for gauge in settings.get("gauges") or []:
        if gauge.get("obs_file"):
            found[f"{GAUGE_OBSERVED}/{gauge['name']}"] = _sha256(Path(gauge["obs_file"]))
    return found


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()

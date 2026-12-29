"""The flood models and the inflow files in the workspace, so that the website can offer them."""

import os
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path

from ..flood.inflow import FloodError, Inflow, epsg
from ..flood.sfincs import SETTINGS, read_about, read_settings, time_of

MAX_ENTRIES = 100
MAX_FOLDERS = 20_000
MAX_GAUGES = 50


def find_floods(workspace: Path, clean: Callable[[str], str]) -> dict:
    """Never the flow itself: only the names, the places in time and what is wrong."""
    from .basins import usable_path

    models, inflows = [], []
    for path in _walk(workspace):
        name = path.relative_to(workspace).as_posix()
        if not usable_path(name):
            continue
        if path.is_dir():
            models.append({"path": name} | _model(path))
        else:
            try:
                state = path.stat()
                about = _inflow(path, state.st_mtime_ns, state.st_size)
            except OSError:
                continue
            if about:
                inflows.append((state.st_mtime, {"path": name} | about))
    newest = [entry for _, entry in sorted(inflows, key=lambda item: item[0], reverse=True)]
    for entry in (*models, *newest):
        for key, length in (("title", 200), ("problem", 500)):
            if entry.get(key):
                entry[key] = clean(entry[key])[:length]
    return {"flood_models": models[:MAX_ENTRIES], "inflows": newest[:MAX_ENTRIES]}


def _walk(workspace: Path) -> Iterator[Path]:
    """Folders of flood models, and files that by their name are inflow files."""
    # Links are not followed, so nothing outside the workspace is listed.
    for count, (folder, folders, files) in enumerate(os.walk(workspace)):
        if count >= MAX_FOLDERS:
            return
        if SETTINGS in files:
            folders.clear()  # below it are only its own old runs
            yield Path(folder)
            continue
        folders[:] = sorted(name for name in folders if not name.startswith("."))
        for name in sorted(files):
            if name.startswith("inflow") and name.endswith(".json"):
                yield Path(folder, name)


def _model(folder: Path) -> dict:
    entry: dict = {"title": None, "crs": None, "start": None, "end": None, "gauges": []}
    try:
        about = read_about(folder)
        settings = read_settings((folder / SETTINGS).read_bytes().decode("latin-1"))
        entry |= {"title": about.title, "gauges": list(about.inflow)[:MAX_GAUGES]}
        entry["crs"] = epsg(settings.get("epsg", ""))
        entry["start"] = time_of(settings, "tstart").isoformat()
        entry["end"] = time_of(settings, "tstop").isoformat()
    except FloodError as problem:
        return entry | {"problem": str(problem)}
    except OSError as problem:
        return entry | {"problem": f"{SETTINGS} cannot be read: {problem.strerror}."}
    return entry | {"problem": None}


@lru_cache(maxsize=2 * MAX_ENTRIES)
def _read_inflow(path: Path, changed: int, size: int) -> tuple | None:
    # The file of a long run is large, and this is asked every minute.
    try:
        inflow = Inflow.load(path)
    except FloodError:
        return None  # another file with such a name
    gauges = tuple(point.name for point in inflow.points)
    return inflow.title, inflow.crs, inflow.start.isoformat(), inflow.end.isoformat(), gauges


def _inflow(path: Path, changed: int, size: int) -> dict | None:
    found = _read_inflow(path, changed, size)
    if found is None:
        return None
    title, crs, start, end, gauges = found
    return {
        "title": title,
        "crs": crs,
        "start": start,
        "end": end,
        "gauges": list(gauges[:MAX_GAUGES]),
    }

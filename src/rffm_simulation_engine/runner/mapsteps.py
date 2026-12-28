"""Map steps: one step of the map preparation of a project, asked for on the website.

The program ``rffm-maps`` of rffm-data-pipeline does the work, in the folder of the project on
this computer. The website gets the status of the steps and small previews of the maps.
"""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .basins import MODEL_SECONDS, BasinReport, NoList, usable_path
from .failure import JobFailed
from .privacy import PathRemover
from .settings import Settings

FEATURE = "map_steps"
CONFIG_NAME = "maps.toml"
MAX_ENTRIES = 200
MAX_FOLDERS = 50
MAX_FILES = 300

_NAME = re.compile(r"[a-z0-9_]{1,40}")
_KEY = re.compile(r"[a-z0-9_]{1,40}(\.[a-z0-9_]{1,40}){1,4}")


def step_choices(options: Any) -> tuple[str, dict, list[str]]:
    """The step, its options and the maps to show. ``rffm-maps`` checks the values themselves."""
    options = options if isinstance(options, dict) else {}
    step, choices, maps = options.get("step"), options.get("set") or {}, options.get("maps") or []
    fine = (
        isinstance(step, str)
        and _NAME.fullmatch(step)
        and isinstance(choices, dict)
        and all(isinstance(key, str) and _KEY.fullmatch(key) for key in choices)
        and isinstance(maps, list)
        and all(isinstance(name, str) and _NAME.fullmatch(name) for name in maps)
    )
    if not fine:
        raise JobFailed("This map step is not written as it should be.")
    return step, choices, maps


def find_project(workspace: Path, config_path: str, options: Any) -> Path:
    """The settings file of the project, only if it lies inside the workspace folder.

    The step ``new`` makes that file, so then only its folder is there.
    """
    from .work import find_config

    if Path(config_path).name != CONFIG_NAME:
        raise JobFailed(f"A map project has a settings file with the name {CONFIG_NAME}.")
    if not (isinstance(options, dict) and options.get("step") == "new"):
        return find_config(workspace, config_path)
    try:
        folder = (workspace / config_path).parent.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        raise JobFailed("The folder was not found in the workspace folder.") from None
    if not folder.is_dir() or not folder.is_relative_to(workspace.resolve()):
        raise JobFailed("The folder is outside the workspace folder.")
    return folder / CONFIG_NAME


def failed_step(file: Path) -> str | None:
    """Why ``rffm-maps`` stopped, in its own words."""
    try:
        text = json.loads(file.read_bytes())["error"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return text[:1900] if isinstance(text, str) and text.strip() else None


def step_result(content: bytes, clean: Callable[[str], str]) -> bytes:
    """The results file without folder names of this computer."""

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            # The cells of a preview are no text, and very long.
            return {key: item if key == "data" else walk(item) for key, item in value.items()}
        return value

    try:
        data = walk(json.loads(content))
    except (ValueError, RecursionError):
        raise JobFailed("The results file of the map step is damaged.") from None
    return json.dumps(data, separators=(",", ":")).encode()


class ProjectReport(BasinReport):
    """Tells the API which map projects are in the workspace, and which folders hold maps."""

    what = "map projects"

    def _find(self) -> dict:
        return find_projects(self._settings)

    def _put(self, found: dict) -> None:
        self._api.send_projects(found)

    def _remove(self) -> None:
        self._api.remove_projects()


def find_projects(settings: Settings) -> dict:
    command = [settings.maps_command, "list-projects", str(settings.workspace)]
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=MODEL_SECONDS
        )
        data = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        data = None
    if not isinstance(data, dict):
        raise NoList("The rffm-maps on this computer cannot list the map projects. Update it.")
    clean = PathRemover(settings.workspace)
    projects, folders = data.get("projects"), data.get("folders")
    return {
        "projects": [
            {
                "path": item["path"],
                "title": _text(item.get("title"), 200, clean),
                "problem": _text(item.get("problem"), 500, clean),
                "done": _count(item.get("done")),
                "steps": _count(item.get("steps")),
            }
            for item in _entries(projects)
        ][:MAX_ENTRIES],
        "folders": [
            {
                "path": item["path"],
                "files": [f for f in item.get("files") or [] if usable_path(f)][:MAX_FILES],
            }
            for item in _entries(folders)
        ][:MAX_FOLDERS],
    }


def _entries(items: Any) -> list[dict]:
    items = items if isinstance(items, list) else []
    return [item for item in items if isinstance(item, dict) and usable_path(item.get("path"))]


def _text(value: Any, length: int, clean: Callable[[str], str]) -> str | None:
    return clean(value)[:length] if isinstance(value, str) else None


def _count(value: Any) -> int:
    return value if type(value) is int and 0 <= value <= 1000 else 0

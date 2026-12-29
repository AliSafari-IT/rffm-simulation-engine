"""Tell the API which basins are in the workspace, so that the modeler can choose one there."""

import json
import logging
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .api import Api, ApiRefused, ApiUnavailable
from .floods import find_floods
from .privacy import PathRemover
from .settings import Settings

LOOK_SECONDS = 60
SEND_SECONDS = 600  # also when nothing changed, so that the website knows how old the list is
MODEL_SECONDS = 60
MAX_ENTRIES = 200
KINDS = ("basin", "scenario", "calibrated")

logger = logging.getLogger("rffm-runner")


class NoList(Exception):
    """The model gave no list."""


class BasinReport:
    """Looks now and then, and sends what is new. A failure is logged, and never stops a run."""

    what = "basins"

    def __init__(
        self, settings: Settings, api: Api, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._settings = settings
        self._api = api
        self._clock = clock
        self._looked: float | None = None
        self._paused_until: float | None = None
        self._sent_at = 0.0
        self._sent: dict | None = None  # the list that the API has, when that is known
        self._removed = False
        self._problem = ""

    def tell(self, now: bool = False) -> None:
        """Send the list when it is time to. ``now`` looks at once, such as after a run."""
        time_ = self._clock()
        if not now and self._looked is not None and time_ - self._looked < LOOK_SECONDS:
            return
        if self._paused_until is not None and time_ < self._paused_until:
            return
        self._looked = time_
        try:
            if self._settings.share_basin_list:
                self._send(time_)
            elif not self._removed:
                self._remove()
                self._removed = True
        except ApiUnavailable:
            pass  # the question for work says so too
        except ApiRefused as problem:
            self._paused_until = time_ + SEND_SECONDS  # an older API may be updated one day
            self._warn(f"The list of {self.what} was not taken. {problem}")
        except NoList as problem:
            self._warn(str(problem))

    def _send(self, time_: float) -> None:
        found = self._find()
        if found == self._sent and time_ - self._sent_at < SEND_SECONDS:
            return
        self._sent = None  # not known until the API has answered
        self._put(found)
        self._sent, self._sent_at, self._problem = found, time_, ""

    def _find(self) -> dict:
        return find_basins(self._settings)

    def _put(self, found: dict) -> None:
        self._api.send_basins(found)

    def _remove(self) -> None:
        self._api.remove_basins()

    def _warn(self, problem: str) -> None:
        if problem != self._problem:
            logger.warning("%s Runs are not affected.", problem)
        self._problem = problem


def find_basins(settings: Settings) -> dict:
    """The settings files in the workspace, as the model finds them."""
    with tempfile.TemporaryDirectory(prefix="rffm-runner-") as folder:
        output = Path(folder) / "basins.json"
        command = [settings.model_command, "list-basins", str(settings.workspace)]
        try:
            done = subprocess.run(
                [*command, "-o", str(output)],
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=MODEL_SECONDS,
            )
            data = json.loads(output.read_bytes()) if done.returncode == 0 else None
        except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
            data = None
    if not isinstance(data, dict) or not isinstance(data.get("settings"), list):
        raise NoList("The rffm-wetspa on this computer cannot list the basins. Is it up to date?")
    clean = PathRemover(settings.workspace)
    entries = [_entry(item, clean) for item in data["settings"]]
    usable = [entry for entry in entries if entry]
    found = {
        "settings": usable[:MAX_ENTRIES],
        "truncated": data.get("truncated") is True or len(usable) > MAX_ENTRIES,
    }
    # An older API leaves these out.
    return found | find_floods(settings.workspace, clean) if settings.sfincs_command else found


def _entry(item: Any, clean: Callable[[str], str]) -> dict | None:
    """Only the known parts of an entry. None for a path that no run could use."""
    if not isinstance(item, dict) or not usable_path(item.get("path")):
        return None
    if item.get("kind") not in KINDS:
        return None

    def text(key: str, length: int) -> str | None:
        value = item.get(key)
        return clean(value)[:length] if isinstance(value, str) else None

    endings = item.get("second_tables")
    return {
        "path": item["path"],
        "title": text("title", 200),
        "kind": item["kind"],
        "basin": item["basin"] if usable_path(item.get("basin")) else None,
        "second_tables": [
            ending
            for ending in (endings if isinstance(endings, list) else [])
            if isinstance(ending, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", ending)
        ][:20],
        "problem": text("problem", 500),
    }


def usable_path(path: Any) -> bool:
    """The API takes the same paths for a run."""
    return (
        isinstance(path, str)
        and 0 < len(path) <= 500
        and not re.search(r"[\x00-\x1f\x7f\\:\ud800-\udfff]", path)
        and not path.startswith("~")
        and all(part not in ("", ".", "..") for part in path.split("/"))
    )

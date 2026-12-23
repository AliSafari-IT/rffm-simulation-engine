"""The progress file of a model run or a calibration, and what of it goes to the API."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .calibration import is_finite, whole

# A search of 5000 runs with 200 years of monthly values stays below this.
MAX_PROGRESS_BYTES = 2_000_000
MAX_SCORES_PER_MESSAGE = 1000
STEPS = ("reference", "sensitivity", "calibration", "validation")
RUN_STEPS = ("reading", "simulation", "writing")
# What the API takes.
MAX_WARNINGS = 20
MAX_WARNING_LENGTH = 2000
MONTHLY = ("months", "observed_m3s", "simulated_m3s")


class ProgressReport:
    """Knows what the API has already, so that each message holds only what is new."""

    def __init__(
        self, file: Path, monthly: bool, clean: Callable[[str], str] = lambda text: text
    ) -> None:
        self.file = file
        self._clean = clean  # takes folder names out of texts
        self._monthly = monthly
        self._sent: dict[str, Any] = {}
        # How many scores the API has. None: this API takes no scores.
        self.stored: int | None = 0
        self._details = True
        self._any = True

    def news(self) -> dict:
        """The part of a heartbeat that is about the progress. Empty when there is none."""
        data = _load(self.file) if self._any else None
        progress = data and basic_progress(data)
        if not progress:
            return {}
        if not self._details:
            return {"progress": progress}
        details = _details(data, self._monthly, self._clean)
        new = {k: v for k, v in details.items() if self._sent.get(k) != v}
        message: dict = {"progress": progress | new}
        if self.stored is not None:
            values = _scores(data)[self.stored :][:MAX_SCORES_PER_MESSAGE]
            if values:
                message["scores"] = {"first": self.stored, "values": values}
        return message

    def arrived(self, news: dict, stored: Any) -> None:
        """The API has this message, and tells how many scores it has now."""
        self._sent |= news.get("progress", {})
        self.stored = stored if whole(0, 10_000_000)(stored) else None

    def leave_out_details(self) -> bool:
        """Send less from now on: first only the step and the counts, then no progress at all.

        False when nothing was left to leave out.
        """
        if self._details:
            self._details = False
            return True
        had_any, self._any = self._any, False
        return had_any


def read_progress(file: Path) -> dict | None:
    """The step and the counts as the API accepts them, or None without a usable file."""
    data = _load(file)
    return data and basic_progress(data)


def _load(file: Path) -> dict | None:
    """A calibration takes hours, so a problem with this file must never stop it."""
    try:
        with file.open("rb") as stream:
            data = json.loads(stream.read(MAX_PROGRESS_BYTES))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def basic_progress(data: dict) -> dict | None:
    count = whole(0, 10_000_000)
    valid = (
        data.get("step") in STEPS + RUN_STEPS
        and data.get("model") in ("semi", "distributed", None)
        and count(data.get("done"))
        and count(data.get("total"))
        and all(_number(data.get(key)) for key in ("objective_value", "am"))
        and (data.get("seconds_left") is None or count(data["seconds_left"]))
    )
    if not valid:
        return None
    keys = ["step", "model", "done", "total", "objective_value", "am"]
    if data["step"] in RUN_STEPS:
        keys = ["step", "model", "done", "total", "seconds_left"]
    return {key: data.get(key) for key in keys}


def _details(data: dict, monthly: bool, clean: Callable[[str], str]) -> dict:
    """What the page draws. Only what has the expected form, and nothing else from the file."""
    details: dict = {}
    if whole(0, 10_000_000)(data.get("scores_from")):
        details["scores_from"] = data["scores_from"]
    best = data.get("best_parameters")
    if isinstance(best, dict) and all(_name(k) and is_finite(v) for k, v in best.items()):
        details["best_parameters"] = best
    sensitivity = data.get("sensitivity")
    if isinstance(sensitivity, list) and all(
        isinstance(p, dict) and _name(p.get("name")) and _number(p.get("am")) for p in sensitivity
    ):
        details["sensitivity"] = [{"name": p["name"], "am": p.get("am")} for p in sensitivity]
    warnings = data.get("warnings")
    if isinstance(warnings, list) and warnings and all(isinstance(w, str) for w in warnings):
        details["warnings"] = [clean(w)[:MAX_WARNING_LENGTH] for w in warnings[:MAX_WARNINGS]]
    # The owner of the computer decides, whatever the model wrote.
    flows = data.get("monthly")
    if monthly and isinstance(flows, dict) and all(isinstance(flows.get(k), list) for k in MONTHLY):
        details["monthly"] = {k: flows[k] for k in MONTHLY}
    return details


def _scores(data: dict) -> list:
    scores = data.get("scores")
    if not isinstance(scores, list):
        return []
    for number, score in enumerate(scores):
        if not (isinstance(score, list) and len(score) == 2 and all(map(_number, score))):
            return scores[:number]
    return scores


def _name(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9_]{1,30}", value) is not None


def _number(value: Any) -> bool:
    return value is None or is_finite(value)

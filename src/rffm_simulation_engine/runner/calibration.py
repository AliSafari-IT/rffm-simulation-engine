"""The parts of a calibration that come from outside: its options and its progress file."""

import json
import math
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

MAX_PROGRESS_BYTES = 10_000
STEPS = ("reference", "sensitivity", "calibration", "validation")

_METHODS = ("dds", "sce", "de", "gml", "lhs")
_OBJECTIVES = ("nse", "am", "log_nse", "kge", "sse", "boxcox", "boxcox_arima")


class NotAllowed(Exception):
    """An option that this runner does not accept, whatever the API says."""


def _whole(low: int, high: int) -> Callable[[Any], bool]:
    return lambda value: type(value) is int and low <= value <= high


def _suffix(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", value) is not None


# Name in the API: the option of `rffm-wetspa calibrate-basin`, and what is allowed.
_OPTIONS: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "method": ("--method", lambda value: value in _METHODS),
    "objective": ("--objective", lambda value: value in _OBJECTIVES),
    "budget": ("--budget", _whole(0, 5000)),
    "trajectories": ("--trajectories", _whole(2, 100)),
    "warmup_days": ("--warmup-days", _whole(0, 3650)),
    "validation_suffix": ("--validation-suffix", _suffix),
}


def option_arguments(options: Any) -> list[str]:
    """The options as arguments for the model. An option that is left out keeps its default."""
    if not isinstance(options, dict):
        raise NotAllowed("The calibration has no options.")
    arguments = []
    for name, value in options.items():
        if name == "distributed":
            if type(value) is not bool:
                raise NotAllowed('The calibration option "distributed" has a wrong value.')
            continue
        if name not in _OPTIONS:
            raise NotAllowed("This runner does not know one of the calibration options.")
        if name == "validation_suffix" and value is None:
            continue
        flag, allowed = _OPTIONS[name]
        if not allowed(value):
            raise NotAllowed(f'The calibration option "{name}" has a wrong value.')
        # In one argument, so that a value starting with "-" is not read as another option.
        arguments.append(f"{flag}={value}")
    if options.get("distributed") is not True:
        arguments.append("--semi-only")
    return arguments


def new_output_folder(basin: Path, workspace: Path, job_id: str) -> Path:
    """A folder of its own for each attempt, beside the settings file of the basin."""
    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", job_id):
        raise NotAllowed("The id of the job has a wrong form.")
    parent = basin / "calibrations"
    parent.mkdir(exist_ok=True)
    if not parent.resolve().is_relative_to(workspace.resolve()):
        raise NotAllowed('The folder "calibrations" leads out of the workspace folder.')
    name = f"{date.today().isoformat()}-{job_id}"
    number = 1
    while True:
        folder = parent / (name if number == 1 else f"{name}-{number}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            number += 1


def read_progress(file: Path) -> dict | None:
    """The progress as the API accepts it, or None when the file is missing or damaged.

    A calibration takes hours, so a problem with this file must never stop it.
    """
    try:
        with file.open("rb") as stream:
            data = json.loads(stream.read(MAX_PROGRESS_BYTES))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    count = _whole(0, 10_000_000)
    valid = (
        data.get("step") in STEPS
        and data.get("model") in ("semi", "distributed", None)
        and count(data.get("done"))
        and count(data.get("total"))
        and all(_number(data.get(key)) for key in ("objective_value", "am"))
    )
    if not valid:
        return None
    return {k: data.get(k) for k in ("step", "model", "done", "total", "objective_value", "am")}


def _number(value: Any) -> bool:
    return value is None or (type(value) in (int, float) and math.isfinite(value))

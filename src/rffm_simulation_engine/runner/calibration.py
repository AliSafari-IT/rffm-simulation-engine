"""What comes from outside: the options of a job, and the progress file of a calibration."""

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


def _periods(options: dict) -> list[str]:
    calibration, validation = options.get("calibration"), options.get("validation")
    if calibration is None:
        if validation is not None:
            raise NotAllowed('The calibration option "validation" needs "calibration" too.')
        return []
    arguments = [f"--calibration={_period('calibration', calibration)}"]
    if validation is None:
        # Said in words, because the settings file of the basin may name a validation period.
        return [*arguments, "--no-validation"]
    return [*arguments, f"--validation={_period('validation', validation)}"]


def _period(name: str, value: Any) -> str:
    if isinstance(value, dict) and value.keys() == {"start", "end"}:
        start, end = value["start"], value["end"]
        if _day(start) and _day(end) and start <= end:
            return f"{start}..{end}"
    raise NotAllowed(f'The calibration option "{name}" has a wrong value.')


def _day(value: Any) -> bool:
    if not (isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _parameters(options: dict) -> list[str]:
    """Only the form of the names is checked here. The model knows which ones exist."""
    arguments = []
    names, ranges = options.get("params"), options.get("ranges")
    if names is not None:
        if not (isinstance(names, list) and names and all(map(_name, names))):
            raise NotAllowed('The calibration option "params" has a wrong value.')
        arguments.append(f"--params={','.join(names)}")
    if ranges is not None:
        if not isinstance(ranges, dict):
            raise NotAllowed('The calibration option "ranges" has a wrong value.')
        for name, limits in ranges.items():
            valid = _name(name) and isinstance(limits, dict) and limits.keys() == {"lower", "upper"}
            if not (valid and all(_finite(v) for v in limits.values())):
                raise NotAllowed('The calibration option "ranges" has a wrong value.')
            if not limits["lower"] < limits["upper"]:
                raise NotAllowed('The calibration option "ranges" has a wrong value.')
            arguments.append(f"--range={name}={limits['lower']}:{limits['upper']}")
    return arguments


def _name(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,30}", value) is not None


def _finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


# Options of the setup page. They need a model that knows `calibrate-basin --no-validation`.
SETUP = ("calibration", "validation", "params", "ranges", "seed", "fingerprint")


# Name in the API: the option of `rffm-wetspa calibrate-basin`, and what is allowed.
_OPTIONS: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "method": ("--method", lambda value: value in _METHODS),
    "objective": ("--objective", lambda value: value in _OBJECTIVES),
    "budget": ("--budget", _whole(0, 5000)),
    "trajectories": ("--trajectories", _whole(2, 100)),
    "warmup_days": ("--warmup-days", _whole(0, 3650)),
    "validation_suffix": ("--validation-suffix", _suffix),
    "seed": ("--seed", _whole(0, 2**31 - 1)),
}
# Not one argument each, or not an argument at all. Checked in a function of their own.
_OTHERS = ("distributed", "calibration", "validation", "params", "ranges", "fingerprint")


def option_arguments(options: Any) -> list[str]:
    """The options as arguments for the model. An option that is left out keeps its default."""
    if not isinstance(options, dict):
        raise NotAllowed("The calibration has no options.")
    arguments = []
    for name, value in options.items():
        if name in _OTHERS:
            continue
        if name not in _OPTIONS:
            raise NotAllowed("This runner does not know one of the calibration options.")
        if name in ("validation_suffix", "seed") and value is None:
            continue
        flag, allowed = _OPTIONS[name]
        if not allowed(value):
            raise NotAllowed(f'The calibration option "{name}" has a wrong value.')
        # In one argument, so that a value starting with "-" is not read as another option.
        arguments.append(f"{flag}={value}")
    arguments += _periods(options) + _parameters(options)
    distributed = options.get("distributed", False)
    if type(distributed) is not bool:
        raise NotAllowed('The calibration option "distributed" has a wrong value.')
    return arguments if distributed else [*arguments, "--semi-only"]


def expected_fingerprint(options: dict) -> str | None:
    """Of the input data that the modeler saw, when the calibration was set up from a check."""
    value = options.get("fingerprint")
    if value is None or (isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)):
        return value
    raise NotAllowed('The calibration option "fingerprint" has a wrong value.')


def suffix_arguments(options: Any) -> list[str]:
    """The only option of an input check."""
    if not isinstance(options, dict) or options.keys() - {"validation_suffix"}:
        raise NotAllowed("This runner does not know one of the options of the input check.")
    value = options.get("validation_suffix")
    if value is None:
        return []
    if not _suffix(value):
        raise NotAllowed('The option "validation_suffix" has a wrong value.')
    return [f"--validation-suffix={value}"]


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
    return value is None or _finite(value)

"""Say why the model stopped, in words for the person who started the run."""

import json
from collections.abc import Iterable
from pathlib import Path

# The model writes what went wrong into the file that this environment variable names.
ENV_FILE = "RFFM_FAILURE_FILE"
MAX_FILE_BYTES = 100_000
MAX_LENGTH = 1000

STEPS = {
    "run": "the model run",
    "bundle": "packing the results",
    "step": "the map step",
    "inspect": "the check of the input data",
    "calibrate-basin": "the calibration",
    "bundle-calibration": "packing the results of the calibration",
}
_ERROR = "rffm-wetspa: error: "
_READ_LOG = "Read the last lines of the technical log, correct the problem and start again."


class JobFailed(Exception):
    """The job cannot be carried out. The text is sent to the API, so it names no folders.

    ``todo`` is what the user can do about it. The website shows it as a paragraph of its own.
    ``code`` is the kind of the error for programs, one of ``ErrorCode``.
    """

    def __init__(self, what: str, todo: str = "", code: str | None = None) -> None:
        super().__init__("\n\n".join(filter(None, (what, todo))))
        self.code = code


def model_failure(step: str, code: int, file: Path, log: Iterable[str]) -> JobFailed:
    """Why this step of the model ended with an error."""
    return JobFailed(*failure_texts(step, code, file, log))


def failure_texts(step: str, code: int, file: Path, log: Iterable[str]) -> tuple[str, str]:
    """What went wrong in this step of the model, and what the user can do about it."""
    doing = STEPS.get(step, step)
    if told := _read(file):
        return told
    if code == -9:
        return (
            f"The computer stopped {doing}. This usually happens when the memory is full.",
            "Close other programs, or set a lower number of workers in the settings of the "
            "runner. Then start again.",
        )
    if code < 0:
        return (
            f"Something on the computer stopped {doing} (signal {-code}).",
            "Start it again. If it happens again, send the technical log to the people who "
            "maintain RFFM.",
        )
    # A model that is older than the failure file still names the errors that it knows.
    lines = [line for line in log if line.startswith(_ERROR)]
    if lines:
        text = lines[-1].removeprefix(_ERROR)[:MAX_LENGTH]
        return (f"The model stopped during {doing}: {text}", _READ_LOG)
    return (
        f"The program stopped during {doing}, and did not say why (exit code {code}).",
        "The technical log may tell more. If you cannot find the cause there, send the log to "
        "the people who maintain RFFM.",
    )


def _read(file: Path) -> tuple[str, str] | None:
    try:
        with file.open("rb") as stream:
            data = json.loads(stream.read(MAX_FILE_BYTES))
        what, todo = data["what"], data["todo"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    if not (isinstance(what, str) and isinstance(todo, str) and what.strip()):
        return None
    if len(what) > MAX_LENGTH:
        what = what[: MAX_LENGTH - 1] + "…"
    return what, todo[:MAX_LENGTH]

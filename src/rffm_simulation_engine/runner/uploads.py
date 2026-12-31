"""Files that a person uploaded for a boundary of a run.

A run config names such a file as ``rffm-uploads/<SHA-256>.csv`` or ``.json``. The runner gets it
from the API before the run, and puts it at that path in the workspace. The name is the hash of
what is in it, so a file that is there already is not fetched again.
"""

import hashlib
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from ..solvers import ErrorCode, RunConfig, SolverError
from .api import Api, ApiRefused, ApiUnavailable

FOLDER = "rffm-uploads"
NAME = re.compile(rf"{FOLDER}/([0-9a-f]{{64}})\.(?:csv|json)")
MAX_BYTES = 10 * 1024 * 1024
TRIES = 4
WAIT_SECONDS = 5


def fetch_uploads(
    config: RunConfig, workspace: Path, api: Api, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Put every uploaded file that the run names into the workspace."""
    for path in dict.fromkeys(getattr(b, "path", None) for b in config.boundaries):
        if path is None or not (found := NAME.fullmatch(path)):
            continue
        _refuse_link(workspace)
        target = workspace / path
        if _sha256_of(target) != found[1]:
            _save(target, _download(api, found[1], path, sleep))


def _refuse_link(workspace: Path) -> None:
    """A link could make the runner write outside the workspace."""
    folder = workspace / FOLDER
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise SolverError(
            ErrorCode.INPUT_MISSING,
            f"{FOLDER} in the workspace is not a normal folder, so the uploaded file has no place.",
            "Rename it, and start the run again.",
        )


def _sha256_of(file: Path) -> str | None:
    try:
        if file.is_symlink():
            return None  # it is replaced by the file itself
        return hashlib.sha256(file.read_bytes()).hexdigest()
    except OSError:
        return None


def _download(api: Api, sha256: str, path: str, sleep: Callable[[float], None]) -> bytes:
    problem = "The connection to RFFM was lost."
    for attempt in range(TRIES):
        if attempt:
            sleep(WAIT_SECONDS)
        try:
            content = api.boundary_file(sha256, MAX_BYTES)
        except ApiRefused as refusal:
            raise SolverError(
                ErrorCode.INPUT_MISSING,
                f"RFFM did not give the uploaded file {path}. {refusal}",
                "Look if the file is still in the project, or upload it again.",
            ) from None
        except ApiUnavailable:
            continue
        if hashlib.sha256(content).hexdigest() == sha256:
            return content
        problem = "What arrived is not the file that was uploaded."
    raise SolverError(
        ErrorCode.INPUT_MISSING,
        f"The uploaded file {path} could not be fetched. {problem}",
        "Start the run again.",
    )


def _save(target: Path, content: bytes) -> None:
    try:
        target.parent.mkdir(exist_ok=True)
        # Under another name first, so that a run never reads half a file.
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(content)
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as error:
        raise SolverError(
            ErrorCode.DISK_FULL if error.errno == 28 else ErrorCode.INPUT_MISSING,
            f"The uploaded file could not be saved in the workspace: {error.strerror}.",
            f"Look if there is space on the disk, and if you may write into {FOLDER}.",
        ) from None

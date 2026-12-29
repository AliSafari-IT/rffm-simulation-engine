"""What each model provides, and how a run of any model is carried out."""

import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from .config import RunConfig
from .state import ErrorCode, RunOutputs, RunState, RunStatus, SolverError


class SolverAdapter(ABC):
    """One run of one model. A new run needs a new adapter.

    The methods are called in this order: ``prepare``, ``run``, ``status`` until the run has
    ended, and ``collect_outputs`` and ``pack_results`` when it succeeded. ``cancel`` may come at
    any time.
    Problems are raised as ``SolverError``, except those of the running model, which ``status``
    returns.
    """

    solver: ClassVar[str]
    """The id that a run config names."""

    def __init__(self, config: RunConfig, workspace: Path, folder: Path) -> None:
        """``workspace`` holds the inputs and is only read. ``folder`` is empty and belongs to
        this run alone: everything the run writes goes there."""
        if config.solver != self.solver:
            raise SolverError(
                ErrorCode.INVALID_CONFIG,
                f'This run is for the model "{config.solver}", not for "{self.solver}".',
            )
        self.config = config
        self.workspace = workspace
        self.folder = folder
        self.on_wait: Callable[[RunStatus], None] = lambda status: None
        """Called every few seconds by ``prepare`` and ``pack_results`` while they wait for a
        program, so that the caller can tell that the run goes on. When it raises, the program is
        stopped."""

    @abstractmethod
    def prepare(self) -> None:
        """Check the config and the inputs, and write the files of the model into ``folder``.

        Refuse everything in the config that this model cannot do. Never leave it out silently.
        """

    @abstractmethod
    def run(self) -> None:
        """Start the model and return at once."""

    @abstractmethod
    def status(self) -> RunStatus:
        """How far the model is. Returns at once, and after the end always gives the same state."""

    @abstractmethod
    def cancel(self) -> None:
        """Stop the model and everything it started. Does nothing when it is not running."""

    @abstractmethod
    def collect_outputs(self) -> RunOutputs:
        """The files and values that the run made. Only after it succeeded."""

    @abstractmethod
    def pack_results(self, file: Path, observed: bool) -> None:
        """Write the results file that the website opens. Only after the run succeeded.

        It leaves this computer, so it names no folders. Measured values go into it only with
        ``observed``, and when there are any.
        """


def execute(
    adapter: SolverAdapter,
    on_status: Callable[[RunStatus], None] = lambda status: None,
    every: float = 10,
    sleep: Callable[[float], None] = time.sleep,
) -> RunOutputs:
    """Carry out a run from start to end, the same way for every model.

    ``on_status`` hears how far the run is, from the preparation to its end. When it raises, for
    example because the run was cancelled, the model is stopped and the exception goes on.
    ``every`` is the longest time in seconds between two looks at the model.
    """
    adapter.on_wait = on_status
    wait = min(1.0, every)  # so that a short run does not seem to take long
    try:
        adapter.prepare()
        adapter.run()
        while True:
            status = adapter.status()
            on_status(status)
            if status.state.ended:
                break
            sleep(wait)
            wait = min(wait * 2, every)
    except BaseException:
        adapter.cancel()
        raise
    if status.error:
        raise SolverError(status.error.code, status.error.what, status.error.todo)
    if status.state is not RunState.SUCCEEDED:
        raise SolverError(ErrorCode.INTERNAL, f"The run ended as {status.state}.")
    return adapter.collect_outputs()


def inside(workspace: Path, path: str) -> Path:
    """The real place of a path of the run config, which must exist inside the workspace."""
    try:
        # Follows links, so a link inside the workspace cannot lead out of it.
        found = (workspace / path).resolve(strict=True)
        allowed = found.is_relative_to(workspace.resolve())
    except (OSError, ValueError, RuntimeError):
        raise SolverError(
            ErrorCode.INPUT_MISSING,
            f"{path} was not found in the workspace folder.",
            "Look if it was moved or renamed.",
        ) from None
    if not allowed:
        raise SolverError(
            ErrorCode.INPUT_MISSING,
            f"{path} is outside the workspace folder.",
            "Put the real file or folder in the workspace. A link to another place is not "
            "followed.",
        )
    return found

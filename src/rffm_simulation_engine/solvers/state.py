"""How far a run is, why it failed and what it made. Shared with rffm-backend-api."""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

# The API takes 2000 characters for both texts and the empty line between them.
MAX_WHAT = 1000
MAX_TODO = 998


class RunState(StrEnum):
    """The same words as the status of a job in rffm-backend-api."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def ended(self) -> bool:
        return not _NEXT[self]

    def can_become(self, other: "RunState") -> bool:
        return other in _NEXT[self]


_NEXT = {
    RunState.QUEUED: {RunState.RUNNING, RunState.FAILED, RunState.CANCELLED},
    # Back to the queue when the computer that ran it went silent. Only the API does that.
    RunState.RUNNING: {
        RunState.QUEUED,
        RunState.SUCCEEDED,
        RunState.FAILED,
        RunState.CANCELLED,
    },
    RunState.SUCCEEDED: set(),
    RunState.FAILED: set(),
    RunState.CANCELLED: set(),
}


class ErrorCode(StrEnum):
    """Why a run failed, for programs. The text of the error is for people."""

    INVALID_CONFIG = "invalid_config"
    """The run config, or an option of this model, is wrong."""
    UNSUPPORTED = "unsupported"
    """The config is right, but this model cannot do what it asks."""
    INPUT_MISSING = "input_missing"
    """A file is not in the workspace, or cannot be read."""
    INPUT_INVALID = "input_invalid"
    """A file can be read, but what it holds cannot be used."""
    SOLVER_MISSING = "solver_missing"
    """The program of the model is not installed, does not start or is too old."""
    SOLVER_FAILED = "solver_failed"
    """The model stopped with an error, or crashed."""
    UNSTABLE = "unstable"
    """The calculation became unstable or gave impossible values."""
    OUT_OF_MEMORY = "out_of_memory"
    DISK_FULL = "disk_full"
    TIMEOUT = "timeout"
    """The run took longer than allowed."""
    OUTPUT_INVALID = "output_invalid"
    """The model ended well, but its output is missing, damaged or too large."""
    LOST = "lost"
    """The computer that ran the model went silent too often. Only the API sets this."""
    INTERNAL = "internal"
    """A mistake in RFFM itself."""

    @property
    def may_pass(self) -> bool:
        """Whether the same run can succeed when it is started again with nothing changed."""
        return self in (ErrorCode.OUT_OF_MEMORY, ErrorCode.DISK_FULL, ErrorCode.LOST)


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RunError(_Part):
    code: ErrorCode
    what: Annotated[str, Field(min_length=1, max_length=MAX_WHAT)] = Field(
        description="What went wrong, for the person who started the run. Names no folders"
    )
    todo: Annotated[str, Field(max_length=MAX_TODO)] = Field(
        "", description="What this person can do about it"
    )

    @property
    def text(self) -> str:
        """As the API stores it: the website shows ``todo`` as a paragraph of its own."""
        return "\n\n".join(filter(None, (self.what, self.todo)))


class SolverError(Exception):
    """Raised by an adapter when the run cannot go on."""

    def __init__(self, code: ErrorCode, what: str, todo: str = "") -> None:
        # A long text of a model must not hide the error behind a second one.
        what = what.strip() or "The run failed, and the model did not say why."
        self.error = RunError(code=code, what=what[:MAX_WHAT], todo=todo.strip()[:MAX_TODO])
        super().__init__(self.error.text)


class Progress(_Part):
    """The names are those of the progress in rffm-backend-api."""

    step: Annotated[str, Field(pattern=r"^[a-z0-9_]{1,30}$")] = Field(
        description="What the model does now. WetSpa: reading, simulation, writing"
    )
    model: Literal["distributed", "semi"] | None = Field(None, description="Variant of WetSpa")
    done: Annotated[int, Field(ge=0, le=10_000_000)]
    total: Annotated[int, Field(ge=0, le=10_000_000)]
    seconds_left: Annotated[int, Field(ge=0, le=10_000_000)] | None = None
    warnings: list[Annotated[str, Field(max_length=2000)]] = Field([], max_length=20)

    @model_validator(mode="after")
    def _within(self) -> Self:
        if self.done > self.total:
            raise ValueError("done is more than total")
        return self


class RunStatus(_Part):
    state: RunState
    progress: Progress | None = None
    error: RunError | None = Field(None, description="Set exactly when the state is failed")
    log: list[str] = Field([], description="The last lines of the log, not yet cleaned")

    @model_validator(mode="after")
    def _error_when_failed(self) -> Self:
        if (self.error is not None) != (self.state is RunState.FAILED):
            raise ValueError("a failed run needs an error, and no other run has one")
        return self


class OutputFile(_Part):
    name: str = Field(description="Such as discharge, or water_depth_max")
    type: str = Field(description="series, map, or a kind that only this model has")
    path: str = Field(description="Inside the run folder")
    media_type: str = Field(description="Such as text/csv or image/tiff")


class RunOutputs(_Part):
    files: list[OutputFile]
    summary: dict[str, float | int | str | None] = Field(
        {}, description="Single values of the whole run, such as nse or max_depth_m"
    )

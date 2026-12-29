"""One interface for all models, so that the platform runs any of them in the same way.

``config`` holds what a run is, ``state`` how far it is and why it failed, and ``adapter`` what
each model has to provide. See ``docs/solver-interface.md``.
"""

from .adapter import SolverAdapter, execute, inside
from .config import RunConfig
from .state import (
    ErrorCode,
    OutputFile,
    Progress,
    RunError,
    RunOutputs,
    RunState,
    RunStatus,
    SolverError,
)
from .wetspa import WetSpaAdapter

__all__ = [
    "ErrorCode",
    "OutputFile",
    "Progress",
    "RunConfig",
    "RunError",
    "RunOutputs",
    "RunState",
    "RunStatus",
    "SolverAdapter",
    "SolverError",
    "WetSpaAdapter",
    "execute",
    "inside",
]

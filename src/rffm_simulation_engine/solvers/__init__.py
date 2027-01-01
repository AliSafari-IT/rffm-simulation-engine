"""One interface for all models, so that the platform runs any of them in the same way.

``config`` holds what a run is, ``state`` how far it is and why it failed, and ``adapter`` what
each model has to provide. ``registry`` lists the models. See ``docs/solver-interface.md``.
"""

from .adapter import SolverAdapter, execute, inside
from .config import RunConfig
from .registry import MODELS, Model, ModelInfo, adapter_for, catalogue
from .sfincs import SfincsAdapter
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
from .wetspa_ensemble import WetSpaEnsemble

__all__ = [
    "MODELS",
    "ErrorCode",
    "Model",
    "ModelInfo",
    "OutputFile",
    "Progress",
    "RunConfig",
    "RunError",
    "RunOutputs",
    "RunState",
    "RunStatus",
    "SfincsAdapter",
    "SolverAdapter",
    "SolverError",
    "WetSpaAdapter",
    "WetSpaEnsemble",
    "adapter_for",
    "catalogue",
    "execute",
    "inside",
]

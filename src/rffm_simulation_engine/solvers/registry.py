"""The models that the platform offers, for its model selector and for starting a run.

``docs/models.json`` is this list as a file, for the API and the website.
"""

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .adapter import SolverAdapter
from .config import Name, RunConfig, SolverId
from .sfincs import VERSION, SfincsAdapter, SfincsOptions
from .state import ErrorCode, SolverError
from .wetspa import Options, WetSpaAdapter

FORMAT = "rffm-models"
SCHEMA = 1


class ModelInfo(BaseModel):
    """What the model selector shows of a model, and what a form for its settings needs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: SolverId = Field(description="The `solver` of a run config")
    name: str
    type: Literal["hydrological", "hydraulic"]
    version: str = Field(description="Version of the model that the schemas belong to")
    description: str
    config_schema: dict[str, Any] = Field(description="JSON Schema of the model's settings file")
    options_schema: dict[str, Any] = Field(
        description="JSON Schema of `options` in a run config: the settings that a run can change"
    )
    experimental: list[Name] = Field(
        [], description="Settings, also those in `parameters`, that the website does not offer"
    )


@dataclass(frozen=True)
class Model:
    info: ModelInfo
    adapter: type[SolverAdapter]


def _wetspa() -> Model:
    # A copy, because the engine only needs the program rffm-wetspa and not its Python package.
    # tests/test_registry.py compares the two.
    file = resources.files(__package__) / "wetspa.schema.json"
    schema = json.loads(file.read_text(encoding="utf-8"))
    info = ModelInfo(
        id=WetSpaAdapter.solver,
        name="WetSpa",
        type="hydrological",
        version="2.0.0",
        description="Turns rainfall into river flow, for every grid cell or for each subbasin. "
        "Hourly steps suit floods and small basins, daily steps the long-term water balance.",
        config_schema=schema,
        options_schema=Options.model_json_schema(),
        # Decided in rffm-wetspa#17. m7 and m8 belong to the scheme "antecedent".
        experimental=["legacy_compat", "runoff_scheme", "m7", "m8"],
    )
    return Model(info, WetSpaAdapter)


def _sfincs() -> Model:
    text = {"type": "string"}
    number = {"type": "number"}
    info = ModelInfo(
        id=SfincsAdapter.solver,
        name="SFINCS",
        type="hydraulic",
        version=VERSION,
        description="Turns river flow into a map of the flooded area and the water depth. It takes "
        "the flow from a run of WetSpa, and needs a flood model of the place.",
        # Only what RFFM itself needs. SFINCS has many more keywords.
        config_schema={
            "title": "sfincs.inp",
            "description": "A text file with a line `keyword = value` for each setting. The "
            "manual of SFINCS describes all keywords.",
            "type": "object",
            "properties": {
                "mmax": {"type": "integer", "description": "Columns of the grid"},
                "nmax": {"type": "integer", "description": "Rows of the grid"},
                "dx": number | {"description": "Width of a cell (m)"},
                "dy": number | {"description": "Height of a cell (m)"},
                "x0": number | {"description": "Corner of the grid, east"},
                "y0": number | {"description": "Corner of the grid, north"},
                "epsg": {"type": "integer", "description": "Coordinate system"},
                "tstart": text | {"description": "Start of the run, such as 20040422 000000"},
                "tstop": text | {"description": "End of the run"},
                "mskfile": text | {"description": "Which cells are active"},
            },
            "required": ["mmax", "nmax", "dx", "dy", "epsg", "tstart", "tstop", "mskfile"],
        },
        options_schema=SfincsOptions.model_json_schema(),
    )
    return Model(info, SfincsAdapter)


MODELS: dict[str, Model] = {model.info.id: model for model in (_wetspa(), _sfincs())}


def adapter_for(config: RunConfig) -> type[SolverAdapter]:
    """The adapter that carries out this run."""
    model = MODELS.get(config.solver)
    if model is None:
        raise SolverError(
            ErrorCode.UNSUPPORTED,
            f'There is no model "{config.solver}".',
            f"Choose one of these: {', '.join(MODELS)}.",
        )
    return model.adapter


def catalogue() -> dict[str, Any]:
    """The list of models as JSON data."""
    models = [model.info.model_dump(mode="json") for model in MODELS.values()]
    return {"format": FORMAT, "schema": SCHEMA, "models": models}

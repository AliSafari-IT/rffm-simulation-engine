"""What a run is, for any model: the run config.

It checks the form only. Whether the files exist, and whether a model can do what is asked, is
found out by the adapter of that model.
"""

import re
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    JsonValue,
    model_validator,
)

FORMAT = "rffm-run"
SCHEMA = 1


def _relative_path(value: str) -> str:
    """The same rules as ``ConfigPath`` in rffm-backend-api."""
    if re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError("the path contains control characters")
    if "\\" in value or ":" in value:
        raise ValueError("use a relative path with forward slashes, such as basin/config.json")
    if value.startswith(("/", "~")):
        raise ValueError("the path must be relative to the workspace folder")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("the path must not contain '.', '..' or empty parts")
    return value


def _local_clock(value: datetime) -> datetime:
    if value.tzinfo is not None:
        raise ValueError("leave out the time zone: times follow the clock of the input data")
    return value


WorkspacePath = Annotated[
    str,
    Field(min_length=1, max_length=500, description="Path inside the workspace folder"),
    AfterValidator(_relative_path),
]
ClockTime = Annotated[datetime, AfterValidator(_local_clock)]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,64}$")]
SolverId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]


class _Part(BaseModel):
    # An unknown key is a typing mistake, or something this version would silently not do.
    model_config = ConfigDict(extra="forbid", frozen=True)


class Domain(_Part):
    """Where the model is: the area with its prepared maps or mesh."""

    path: WorkspacePath = Field(
        description="What the model starts from: its settings file (WetSpa) or its model folder "
        "(SFINCS)"
    )
    crs: Annotated[str, Field(pattern=r"^EPSG:[0-9]{4,6}$")] | None = Field(
        None, description="Coordinate system of the domain, when its files do not name it"
    )


class TimeWindow(_Part):
    """The simulated period, on the clock of the input data."""

    start: ClockTime = Field(description="Start of the first time step")
    end: ClockTime = Field(description="End of the last time step")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("the end must be after the start")
        return self


class InflowFile(_Part):
    """River flow at one or more points, from a file of ``rffm-flood inflow``.

    The file names the points, their places and the times itself.
    """

    type: Literal["inflow_file"]
    path: WorkspacePath


class SeriesBoundary(_Part):
    """Flow or water level at one place, constant or from a table."""

    type: Literal["discharge", "water_level"] = Field(
        description="discharge in m3/s into the model, water_level in m in the vertical datum of "
        "the domain"
    )
    name: Name
    at: Name | Annotated[list[FiniteFloat], Field(min_length=2, max_length=2)] = Field(
        description="[x, y] in the CRS of the domain, or the name of a place that the model knows, "
        "such as a cross-section"
    )
    value: FiniteFloat | None = Field(None, description="Constant during the whole run")
    path: WorkspacePath | None = Field(
        None, description="CSV file with the columns time and value, instead of a constant"
    )

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.value is None) == (self.path is None):
            raise ValueError("give either value or path")
        return self


Boundary = Annotated[InflowFile | SeriesBoundary, Field(discriminator="type")]


class SeriesOutput(_Part):
    """A value over time at places."""

    type: Literal["series"]
    variable: Literal["discharge", "water_level", "water_depth", "velocity"]
    at: list[Name] = Field([], description="Gauges of the domain. Empty: all of them")


class MapOutput(_Part):
    """One map over the domain, from a period of the run."""

    type: Literal["map"]
    variable: Literal[
        "water_depth",
        "water_level",
        "velocity",
        "runoff",
        "interflow",
        "recharge",
        "moisture",
        "evapotranspiration",
    ]
    statistic: Literal["max", "mean", "sum", "last"]
    window: TimeWindow | None = Field(None, description="Left out: the whole run")


Output = Annotated[SeriesOutput | MapOutput, Field(discriminator="type")]


class RunConfig(_Part):
    """One run of one model."""

    format: Literal["rffm-run"] = FORMAT
    schema_version: Literal[1] = Field(SCHEMA, alias="schema")
    solver: SolverId = Field(description="Id of the model, such as wetspa or sfincs")
    title: Annotated[str, Field(min_length=1, max_length=120)]
    domain: Domain
    inputs: dict[Name, WorkspacePath] = Field(
        {},
        description="Input files that replace those of the domain, by the name that the model "
        "gives them, such as precip_file",
    )
    boundaries: list[Boundary] = []
    time: TimeWindow | None = Field(
        None, description="Left out: the period that the domain and its inputs describe"
    )
    outputs: list[Output] = Field([], description="Empty: what the model writes by itself")
    options: dict[Name, JsonValue] = Field(
        {}, description="Settings that only this model has, checked by its adapter"
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        names = [b.name for b in self.boundaries if isinstance(b, SeriesBoundary)]
        if len(set(names)) != len(names):
            raise ValueError("two boundaries have the same name")
        for output in self.outputs:
            window = output.window if isinstance(output, MapOutput) else None
            if window and self.time:
                if window.start < self.time.start or window.end > self.time.end:
                    raise ValueError("the window of a map must lie inside the time of the run")
        return self

    def to_json(self) -> str:
        """The file that ``model_validate_json`` reads again."""
        return self.model_dump_json(by_alias=True, indent=2) + "\n"

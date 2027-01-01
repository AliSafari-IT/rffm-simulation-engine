"""WetSpa behind the common interface. It runs the program ``rffm-wetspa`` of this computer.

What each part of a run config means for WetSpa is in ``docs/solver-interface.md``.
"""

import csv
import json
import math
import re
import subprocess
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError, model_validator

from .. import __version__
from ..flood.inflow import FloodError, from_wetspa
from ..runner.failure import ENV_FILE, STEPS, failure_texts
from ..runner.privacy import PathRemover
from ..runner.process import LOG_LINES, Program
from ..runner.progress import ProgressReport
from .adapter import SolverAdapter, inside
from .config import MapOutput, Name, RunConfig, SeriesOutput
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
from .wetspa_inputs import hash_inputs, read_settings, used_paths

SETTINGS = "wetspa.json"
OUTPUT = "output"
INFLOW = "inflow.json"
CHECK_SECONDS = 1800
WAIT_SECONDS = 10

# Each table, and the grid that WetSpa uses instead of its values when the settings name one.
TABLES = {
    "precip_file": "precip_grid_file",
    "pet_file": "pet_grid_file",
    "temp_file": "temp_grid_file",
}
FILES = (*TABLES, *TABLES.values(), "obs_discharge_file")
FOLDERS = ("grid_dir",)

# The one statistic that WetSpa makes of each variable.
STATISTICS = {
    "runoff": "sum",
    "interflow": "sum",
    "recharge": "sum",
    "evapotranspiration": "sum",
    "moisture": "mean",
}
SCORES = ("nse", "kge", "pbias", "am")

# What the input check calls an error, but only a calibration needs.
ONLY_FOR_CALIBRATION = ("no_measured_flow", "same_series")

TOO_OLD = (
    "The rffm-wetspa on this computer is too old for this run.",
    "Update it as the README of the runner describes, and try again.",
)


InputName = Annotated[str, Field(pattern=r"^[a-z_]{1,40}(/[A-Za-z0-9_.-]{1,80})?$")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class AnalysisPoint(BaseModel):
    """The outlet of a subbasin, where a run writes the flow as at a gauge."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,32}$")]
    subbasin: Annotated[int, Field(ge=1)]


class OtherInputs(BaseModel):
    """An alternative of an experiment: the same model with other files."""

    model_config = ConfigDict(extra="forbid")

    inputs: dict[Name, Annotated[str, Field(min_length=1, max_length=500)]]
    """As ``inputs`` of the run config, in place of those."""
    input_sha256: Annotated[
        dict[InputName, Sha256],
        Field(max_length=200, json_schema_extra={"additionalProperties": False}),
    ] = {}


class Ensemble(BaseModel):
    """Many parameter sets, each with the input of this run and of every alternative."""

    model_config = ConfigDict(extra="forbid")

    parameters: Annotated[list[Name], Field(min_length=1, max_length=20)]
    sets: Annotated[
        list[Annotated[list[FiniteFloat], Field(min_length=1, max_length=20)]],
        Field(min_length=1, max_length=1000),
    ]
    """One value for each of ``parameters``. They replace those of ``parameters`` in the options."""
    others: Annotated[list[OtherInputs], Field(max_length=20)] = []
    warmup_days: Annotated[int, Field(ge=0, le=36_500)] = 365
    water_year_month: Annotated[int, Field(ge=1, le=12)] = 10
    time_label: Literal["start", "end"] = "start"
    """What a time in the input tables names: the start of its step or the end."""

    @model_validator(mode="after")
    def _one_value_each(self) -> "Ensemble":
        if len(set(self.parameters)) != len(self.parameters):
            raise ValueError("a parameter is named twice")
        if any(len(values) != len(self.parameters) for values in self.sets):
            raise ValueError("every set needs one value for each parameter")
        return self


class Options(BaseModel):
    """What a run config can set in ``options``. WetSpa itself checks the parameters."""

    model_config = ConfigDict(extra="forbid")

    model: Literal["distributed", "semi"] | None = None
    routing: Literal["outlet", "river"] | None = None
    runoff_scheme: Literal["original", "antecedent"] | None = None
    drainage_exponent: Literal["table", "brooks_corey"] | None = None
    parameters: dict[Name, FiniteFloat] = {}
    inflow_gauges: Annotated[list[Name], Field(max_length=200)] = []
    """Gauges whose flow goes into an inflow file, for the boundary of a flood model."""
    analysis_points: Annotated[list[AnalysisPoint], Field(max_length=200)] = []
    """More places where the results hold the flow, besides the gauges of the basin."""
    input_sha256: Annotated[
        dict[InputName, Sha256],
        Field(max_length=200, json_schema_extra={"additionalProperties": False}),
    ] = {}
    """What the inputs must be, by the names in the ``provenance`` of the results. When a file is
    another one, the run does not start."""
    ensemble: Ensemble | None = None
    """Many parameter sets in one job. The results hold a few numbers of each run, and no series."""

    @model_validator(mode="after")
    def _different_names(self) -> "Options":
        names = [point.name for point in self.analysis_points]
        if len(set(names)) != len(names):
            raise ValueError("two analysis points have the same name")
        return self


#: Options that the adapter carries out itself: WetSpa has no such setting.
OWN_OPTIONS = {"inflow_gauges", "analysis_points", "input_sha256", "ensemble"}


class WetSpaAdapter(SolverAdapter):
    solver = "wetspa"

    def __init__(
        self, config: RunConfig, workspace: Path, folder: Path, command: str = "rffm-wetspa"
    ) -> None:
        """``command`` is the command line program of the model: a name on PATH or a path."""
        super().__init__(config, workspace, folder)
        self._command = command
        self._clean = PathRemover(workspace, [folder, folder.resolve()])
        self._log: deque[str] = deque(maxlen=LOG_LINES)
        self._failure = folder / "failure.json"
        self._progress = ProgressReport(folder / "progress.json", False, self._clean)
        self._program: Program | None = None
        self._end: RunStatus | None = None

    # -- prepare --------------------------------------------------------------------------

    def prepare(self) -> None:
        self._options = self._checked_options()
        if self.config.boundaries:
            raise SolverError(
                ErrorCode.UNSUPPORTED,
                "WetSpa takes no boundaries: its water comes from the rainfall.",
                "Leave out the boundaries.",
            )
        for output in self.config.outputs:
            _check_output(output)
        settings = self._settings()
        whole = self._whole_settings(settings)
        if whole and self._options.analysis_points:
            settings["gauges"] = self._gauges(whole.get("gauges") or [])
        self._write(settings)
        basin = self._inspect()
        self._check_period(basin)
        self._check_gauges(basin)
        if not basin["measured"]:
            settings["obs_discharge_file"] = None  # WetSpa cannot score a table without values
        self._inputs = self._hash_inputs(whole | settings if whole else None)
        if self.config.outputs:
            settings["maps"] = [
                self._map(output, basin)
                for output in self.config.outputs
                if isinstance(output, MapOutput)
            ]
        self._write(settings)

    def _checked_options(self) -> Options:
        try:
            options = Options.model_validate(self.config.options)
        except ValidationError as error:
            problems = (f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
            raise SolverError(
                ErrorCode.INVALID_CONFIG,
                f"The options for WetSpa are not right. {'; '.join(problems)}.",
                f"WetSpa has the options {', '.join(Options.model_fields)}.",
            ) from None
        if options.inflow_gauges and self.config.domain.crs is None:
            raise SolverError(
                ErrorCode.INVALID_CONFIG,
                "An inflow file needs the coordinate system of the basin, because the maps of "
                "WetSpa do not name it.",
                "Give domain.crs, such as EPSG:32615.",
            )
        return options

    def _settings(self) -> dict[str, Any]:
        """Settings that start from those of the basin. WetSpa itself puts the two together."""
        domain = inside(self.workspace, self.config.domain.path)
        if not domain.is_file():
            raise SolverError(
                ErrorCode.INVALID_CONFIG,
                f"{self.config.domain.path} is not a file.",
                "For WetSpa, domain.path is the settings file of the basin.",
            )
        settings: dict[str, Any] = {
            "extends": str(domain),
            # WetSpa puts the title in its own files without escaping it.
            "title": re.sub(r"[^ -~]|['\"\\]", "-", self.config.title),
            "output_dir": str((self.folder / OUTPUT).resolve()),
        }
        for name, path in self.config.inputs.items():
            if name not in FILES + FOLDERS:
                raise SolverError(
                    ErrorCode.UNSUPPORTED,
                    f'WetSpa has no input "{name}".',
                    f"It has {', '.join(FILES + FOLDERS)}.",
                )
            found = inside(self.workspace, path)
            if not (found.is_dir() if name in FOLDERS else found.is_file()):
                kind = "folder" if name in FOLDERS else "file"
                raise SolverError(ErrorCode.INPUT_INVALID, f"{path} is not a {kind}.")
            settings[name] = str(found)
        for table, grid in TABLES.items():
            # Otherwise WetSpa would still take the values from the grid of the basin.
            if table in settings:
                settings.setdefault(grid, None)
        options = self._options.model_dump(exclude=OWN_OPTIONS, exclude_none=True)
        return settings | {name: value for name, value in options.items() if value != {}}

    def _whole_settings(self, settings: dict[str, Any]) -> dict[str, Any] | None:
        """With what the basin itself says. None when that cannot be read: the input check of
        WetSpa then tells what is wrong."""
        try:
            return read_settings(Path(settings["extends"])) | settings
        except (OSError, ValueError, RecursionError):
            return None

    def _gauges(self, own: list[Any]) -> list[dict[str, Any]]:
        """The gauges of the basin and the analysis points. A list in the settings of the run
        replaces that of the basin, so it must hold both."""
        # The input check of WetSpa, which comes later, tells what is wrong with other gauges.
        subbasins = {
            g["name"]: g.get("subbasin")
            for g in own
            if isinstance(g, dict) and isinstance(g.get("name"), str)
        }
        more = []
        for point in self._options.analysis_points:
            if point.name not in subbasins:
                more.append(point.model_dump())
            elif subbasins[point.name] != point.subbasin:
                raise SolverError(
                    ErrorCode.INVALID_CONFIG,
                    f'The basin has a gauge "{point.name}" at subbasin '
                    f"{subbasins[point.name]}, not {point.subbasin}.",
                    "Give the analysis point another name.",
                )
        return [*own, *more]

    @property
    def inputs(self) -> dict[str, str]:
        """The SHA-256 of each input, once it is prepared."""
        return self._inputs

    def check_unchanged(self) -> None:
        """Whether the inputs are still the same as when this run was prepared. For a run that the
        caller carries out, from the settings that ``prepare`` wrote."""
        self._compare_inputs(lambda: read_settings(self.folder / SETTINGS))

    def _hash_inputs(self, settings: dict[str, Any] | None) -> dict[str, str]:
        try:
            if settings is None:
                raise ValueError
            found = hash_inputs(settings)
        except (OSError, ValueError):
            raise SolverError(
                ErrorCode.INPUT_MISSING, "The input files could not be read to identify them."
            ) from None
        expected = self._options.input_sha256
        wrong = sorted(name for name, sha256 in expected.items() if found.get(name) != sha256)
        if wrong:
            raise SolverError(
                ErrorCode.INPUT_INVALID,
                f"These inputs are not the files that this run was planned with: "
                f"{', '.join(wrong[:10])}.",
                "Put the files back, or plan the run again with the files of now.",
            )
        return found

    def _write(self, settings: dict[str, Any]) -> None:
        text = json.dumps(settings, indent=2) + "\n"
        (self.folder / SETTINGS).write_text(text, encoding="utf-8")

    def _inspect(self) -> dict[str, Any]:
        """The input check of WetSpa. It reads all tables and maps, and runs no model."""
        file = self.folder / "inspection.json"
        reading = Progress(step="reading", done=0, total=100)
        self._carry_out("inspect", "-o", str(file), progress=reading)
        self._program = None  # from here on it is the model run
        report = _read_json(file)
        try:
            basin, findings = report["basin"], report["findings"]
            errors = [f for f in findings if f["severity"] == "error" and _stops_a_run(f)]
            if errors:
                missing = any(f["code"] == "missing_file" for f in errors)
                raise SolverError(
                    ErrorCode.INPUT_MISSING if missing else ErrorCode.INPUT_INVALID,
                    self._clean(" ".join(f["message"] for f in errors[:5])),
                    "Correct the tables or maps of the basin, then start again.",
                )
            step = timedelta(hours=basin["dt_hours"])
            # WetSpa names a time step by its end.
            return {
                "step": step,
                "start": datetime.fromisoformat(basin["start"]) - step,
                "end": datetime.fromisoformat(basin["end"]),
                "gauges": list(basin["gauges"]),
                "measured": all(f["code"] != "no_measured_flow" for f in findings),
            }
        except (KeyError, TypeError, ValueError):
            raise SolverError(ErrorCode.SOLVER_MISSING, *TOO_OLD) from None

    def _check_period(self, basin: dict[str, Any]) -> None:
        time = self.config.time
        if time and (time.start, time.end) != (basin["start"], basin["end"]):
            raise SolverError(
                ErrorCode.UNSUPPORTED,
                f"WetSpa always runs the whole period of its tables, {basin['start']} to "
                f"{basin['end']}, and not {time.start} to {time.end}.",
                "Leave out the time, or give tables of the period that you want.",
            )

    def _check_gauges(self, basin: dict[str, Any]) -> None:
        names = list(self._options.inflow_gauges)
        for output in self.config.outputs:
            if isinstance(output, SeriesOutput):
                names += output.at
        for name in names:
            if name not in basin["gauges"]:
                known = ", ".join(basin["gauges"]) or "none"
                raise SolverError(
                    ErrorCode.INVALID_CONFIG,
                    f'The basin has no gauge "{name}".',
                    f"Its gauges: {known}. The flow at the outlet is always written.",
                )

    def _map(self, output: MapOutput, basin: dict[str, Any]) -> dict[str, str]:
        start, end, step = basin["start"], basin["end"], basin["step"]
        if window := output.window:
            whole_steps = not (window.start - start) % step and not (window.end - start) % step
            if window.start < start or window.end > end or not whole_steps:
                raise SolverError(
                    ErrorCode.INVALID_CONFIG,
                    f"WetSpa cannot make the {output.variable} map of {window.start} to "
                    f"{window.end}.",
                    f"The period must lie within {start} to {end}, and start and end with a time "
                    f"step of {step // timedelta(hours=1)} h.",
                )
            start, end = window.start, window.end
        # WetSpa takes the steps that end from the first to the last of these hours. One hour
        # after the start excludes the step before, also in tables that write midnight as 24.
        first = start + timedelta(hours=1)
        return {"variable": output.variable, "start": first.isoformat(), "end": end.isoformat()}

    # -- run ------------------------------------------------------------------------------

    def run(self) -> None:
        if self._end is None:
            self._start("run", "--progress", str(self._progress.file))

    def _carry_out(self, step: str, *arguments: str, progress: Progress | None) -> None:
        """Start a short step and wait for its end. ``progress`` is what to tell meanwhile."""
        self._start(step, *arguments)
        end = time.monotonic() + CHECK_SECONDS
        try:
            while (code := self._program.wait(WAIT_SECONDS)) is None:
                if time.monotonic() > end:
                    raise SolverError(
                        ErrorCode.TIMEOUT,
                        f"The program took too long for {STEPS[step]}.",
                        "Look if the computer is busy with something else, then start again.",
                    )
                log = list(self._log)
                self.on_wait(RunStatus(state=RunState.RUNNING, progress=progress, log=log))
        except BaseException:
            self._program.stop()
            raise
        if code:
            raise self._why(step, code)

    def _start(self, step: str, *arguments: str) -> None:
        # Absolute, because the program runs in the run folder.
        settings = str((self.folder / SETTINGS).resolve())
        paths = [str(Path(a).resolve()) if not a.startswith("-") else a for a in arguments]
        self._failure.unlink(missing_ok=True)
        try:
            self._program = Program(
                [self._command, step, settings, *paths],
                self.folder,
                self._log,
                {ENV_FILE: str(self._failure.resolve())},
            )
        except OSError as error:
            raise SolverError(
                ErrorCode.SOLVER_MISSING,
                f"The model program did not start: {error.strerror}.",
                "Look if rffm-wetspa is installed on this computer, then start again.",
            ) from None

    def status(self) -> RunStatus:
        if self._end:
            return self._end
        if self._program is None:
            return RunStatus(state=RunState.QUEUED)
        code = self._program.wait(0)
        found: dict[str, Any] = {"progress": self._how_far(), "log": list(self._log)}
        if code is None:
            return RunStatus(state=RunState.RUNNING, **found)
        error = self._why("run", code).error if code else self._impossible()
        state = RunState.FAILED if error else RunState.SUCCEEDED
        self._end = RunStatus(state=state, error=error, **found)
        return self._end

    def cancel(self) -> None:
        if self._end:
            return
        if self._program:
            if self._program.wait(0) is None:
                self._program.stop()
            else:
                return  # it ended by itself, and status() tells how
        self._end = RunStatus(state=RunState.CANCELLED, log=list(self._log))

    def _how_far(self) -> Progress | None:
        data = self._progress.news().get("progress")
        if not data:
            return None
        return Progress(
            step=data["step"],
            model=data.get("model"),
            done=min(data["done"], data["total"]),
            total=data["total"],
            seconds_left=data.get("seconds_left"),
            warnings=data.get("warnings", []),
        )

    def _why(self, step: str, code: int) -> SolverError:
        known = self._failure.is_file()
        if code == 2 and not known:
            # The program explains every other error in the failure file. This one is about the
            # command line itself: a step or an option that it does not have.
            return SolverError(ErrorCode.SOLVER_MISSING, *TOO_OLD)
        what, todo = failure_texts(step, code, self._failure, list(self._log))
        return SolverError(_code(what, step, known), self._clean(what), self._clean(todo))

    def _impossible(self) -> RunError | None:
        try:
            possible = _read_json(self.folder / OUTPUT / "run.json").get("flow_possible")
        except SolverError as problem:
            return problem.error
        if possible is not False:
            return None
        return SolverError(
            ErrorCode.UNSTABLE,
            "The model gave impossible flow, with more water than fell as rain.",
            "Correct the parameters, then start again.",
        ).error

    # -- outputs --------------------------------------------------------------------------

    def collect_outputs(self) -> RunOutputs:
        output = self.folder / OUTPUT
        run = _read_json(output / "run.json")
        self._check_inputs(output)
        files = [
            _output_file("discharge", "series", "discharge.csv", "text/csv"),
            _output_file("balance", "series", "balance.csv", "text/csv"),
        ]
        if run.get("gauges"):
            files.append(_output_file("gauges", "series", "gauges.csv", "text/csv"))
        for path in sorted((output / "maps").glob("*.asc")):
            variable, _, number = path.stem.rpartition("_")
            name = f"{variable}_{STATISTICS.get(variable, 'map')}"
            name += "" if number == "1" else f"_{number}"
            files.append(_output_file(name, "map", f"maps/{path.name}", "text/plain"))
        files.append(_output_file("run", "report", "run.json", "application/json"))
        for file in files:
            path = self.folder / file.path
            if not path.is_file() or not path.stat().st_size:
                raise _damaged(path.name)
        if self._options.inflow_gauges:
            files.append(self._inflow(output))
        return RunOutputs(files=files, summary=self._summary(output, run))

    def _inflow(self, output: Path) -> OutputFile:
        try:
            inflow = from_wetspa(output, self.config.domain.crs, self._options.inflow_gauges)
            inflow.save(self.folder / INFLOW)
        except FloodError as problem:
            raise SolverError(
                ErrorCode.OUTPUT_INVALID,
                f"The inflow file could not be made. {self._clean(str(problem))}",
            ) from None
        return OutputFile(name="inflow", type="inflow", path=INFLOW, media_type="application/json")

    def pack_results(self, file: Path, observed: bool) -> None:
        more = ["--include-observed"] if observed and self._has_observed() else []
        last = self._end.progress if self._end else None
        self._carry_out("bundle", "-o", str(file), *more, progress=last)
        if not file.is_file():
            raise _damaged("results file")
        results = _read_json(file)
        results["provenance"] = {
            "schema": 1,
            "runner": __version__,
            "inputs": self._inputs,
            "analysis_points": [p.model_dump() for p in self._options.analysis_points],
        }
        text = json.dumps(results, separators=(",", ":"), ensure_ascii=False)
        file.write_text(text + "\n", encoding="utf-8")

    def _check_inputs(self, output: Path) -> None:
        """What the model read must be what was identified before it started."""
        self._compare_inputs(lambda: used_paths(output / "config.nml"))

    def _compare_inputs(self, settings: Callable[[], dict[str, Any]]) -> None:
        try:
            same = hash_inputs(settings()) == self._inputs
        except (OSError, ValueError):  # also a file that is not UTF-8
            same = False
        if not same:
            raise SolverError(
                ErrorCode.INPUT_INVALID,
                "The input files changed while the model ran, so its results belong to no known "
                "input.",
                "Start the run again, and leave the files as they are until it ends.",
            )

    def _has_observed(self) -> bool:
        with (self.folder / OUTPUT / "discharge.csv").open(encoding="utf-8") as file:
            return "q_obs_m3s" in file.readline()

    def _summary(self, output: Path, run: dict[str, Any]) -> dict[str, float | int | str | None]:
        names = ("version", "variant", "time_steps", "dt_hours", "runtime_seconds")
        summary = {name: run.get(name) for name in names}
        try:
            with (output / "discharge.csv").open(newline="", encoding="utf-8") as file:
                rows = csv.DictReader(file)
                flows = [float(row["q_m3s"]) for row in rows]
        except (KeyError, TypeError, ValueError):
            raise _damaged("discharge.csv") from None
        if len(flows) != run.get("time_steps") or not all(map(math.isfinite, flows)):
            raise _damaged("discharge.csv")
        summary["max_q_m3s"] = max(flows)
        summary["mean_q_m3s"] = sum(flows) / len(flows)
        return summary | self._scores(output / "discharge.csv")

    def _scores(self, discharge: Path) -> dict[str, float]:
        """How well the flow at the outlet fits the measured flow, when there is any."""
        if not self._has_observed():
            return {}
        try:
            answer = subprocess.run(
                [self._command, "evaluate", str(discharge.resolve())],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=CHECK_SECONDS,
            )
            scores = json.loads(answer.stdout)
            return {name: scores[name] for name in SCORES if math.isfinite(scores[name])}
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
            return {}  # the flow itself is there, and that is what the run is for


def _check_output(output: SeriesOutput | MapOutput) -> None:
    if isinstance(output, SeriesOutput):
        if output.variable != "discharge":
            raise SolverError(
                ErrorCode.UNSUPPORTED,
                f"WetSpa does not calculate the {output.variable} over time.",
                "It gives the discharge. Water levels and velocities need a flood model.",
            )
        return
    statistic = STATISTICS.get(output.variable)
    if statistic != output.statistic:
        raise SolverError(
            ErrorCode.UNSUPPORTED,
            f"WetSpa makes no map of {output.variable} with the statistic {output.statistic}.",
            f"It makes {', '.join(f'{name} ({kind})' for name, kind in STATISTICS.items())}.",
        )


def _stops_a_run(finding: dict[str, Any]) -> bool:
    # WetSpa skips measured flow below zero, and it does not change the simulation.
    skipped = finding["table"] == "flow" and finding["code"] == "values_negative"
    return finding["code"] not in ONLY_FOR_CALIBRATION and not skipped


def _code(what: str, step: str, explained: bool) -> ErrorCode:
    """The failure file of WetSpa has texts for people and no code."""
    text = what.lower()
    if "memory is full" in text or "out of memory" in text or "not enough memory" in text:
        return ErrorCode.OUT_OF_MEMORY
    if not explained:
        return ErrorCode.SOLVER_FAILED
    if "disk is full" in text:
        return ErrorCode.DISK_FULL
    if "wetspa executable not found" in text or "rffm_wetspa_bin" in text:
        return ErrorCode.SOLVER_MISSING
    if "not found" in text:
        if f"{OUTPUT}/" in text:  # the model ended well, and left something out
            return ErrorCode.OUTPUT_INVALID
        return ErrorCode.INPUT_MISSING
    if "settings of the basin" in text or "json file" in text:
        return ErrorCode.INVALID_CONFIG
    return ErrorCode.INPUT_INVALID if step == "inspect" else ErrorCode.SOLVER_FAILED


def _output_file(name: str, kind: str, path: str, media_type: str) -> OutputFile:
    return OutputFile(name=name, type=kind, path=f"{OUTPUT}/{path}", media_type=media_type)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise _damaged(path.name)
    return data


def _damaged(name: str) -> SolverError:
    return SolverError(
        ErrorCode.OUTPUT_INVALID,
        f"The model wrote no usable {name}.",
        "Look if the disk is full, then start again.",
    )

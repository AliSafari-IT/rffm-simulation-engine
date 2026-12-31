"""SFINCS behind the common interface: a flood map from the river flow of WetSpa.

SFINCS is a program of Deltares. It runs in its Docker image, or as a program of this computer.
What each part of a run config means for SFINCS is in ``docs/solver-interface.md``.
"""

import os
import re
import shutil
import subprocess
import uuid
from collections import deque
from datetime import timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..flood import missing_packages, sfincs
from ..flood.inflow import FloodError, Inflow
from ..flood.series import Series, constant, read_series
from ..flood.sfincs import SETTINGS, Given, read_settings, with_setting
from ..runner.privacy import PathRemover
from ..runner.process import LOG_LINES, Program
from .adapter import SolverAdapter, inside
from .config import InflowFile, MapOutput, RunConfig, SeriesBoundary, SeriesOutput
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

DOCKER = "docker"
VERSION = "2.5.0"
# Version 2.5.0 of Deltares, for ordinary processors.
IMAGE = (
    "deltares/sfincs-cpu@sha256:ad4f57175b317ec51b8fe6bc3af5079f958c206ffe1308fbce5bc7e8abc479f3"
)
MODEL = "model"  # the copy of the flood model, inside the run folder
DOCKER_SECONDS = 60
DOCKER_FAILED = 125  # and up to 127: docker itself failed, and not the program in it

# Files with values over time. They count from tref, so tref cannot move when a model has one.
TIMED = re.compile(r"(bzs|bca|bzi|dis|wnd|spw|prcp?|precip|am[a-z]+|net[a-z]+)file")
GIVEN = "given values"  # instead of the model that calculated the flow
PERCENT = re.compile(r"\s*(\d+)% complete,\s*([\d.]+|-) s remaining")
CHART_STEPS = 20_000  # of the chart with the flow that went in, at most
MAPS = ("water_depth", "water_level", "velocity")


class SfincsOptions(BaseModel):
    """What a run config can set in ``options``."""

    model_config = ConfigDict(extra="forbid")

    advection: bool | None = Field(
        None, description="Take the momentum of the flowing water into account"
    )
    alpha: float | None = Field(
        None, ge=0.1, le=0.75, description="Lower makes the time steps shorter and more stable"
    )


class SfincsAdapter(SolverAdapter):
    solver = "sfincs"

    def __init__(
        self, config: RunConfig, workspace: Path, folder: Path, command: str = DOCKER
    ) -> None:
        """``command`` is "docker", or the program of SFINCS: a name on PATH or a path."""
        super().__init__(config, workspace, folder)
        self._command = command
        self._clean = PathRemover(workspace, [folder, folder.resolve()])
        self._log: deque[str] = deque(maxlen=LOG_LINES)
        self._program: Program | None = None
        self._container = f"rffm-sfincs-{uuid.uuid4().hex}"
        self._progress: Progress | None = None
        self._end: RunStatus | None = None
        self._inflow: Inflow | None = None
        self._rivers: dict[str, Series] = {}
        self._found: Any = None

    # -- prepare --------------------------------------------------------------------------

    def prepare(self) -> None:
        if missing := missing_packages():
            raise SolverError(
                ErrorCode.SOLVER_MISSING,
                f"This runner cannot read the results of SFINCS, because {missing[0]} is missing.",
                "Install the runner with its part for SFINCS, as its README describes.",
            )
        options = self._options()
        for output in self.config.outputs:
            _check_output(output)
        if self.config.inputs:
            raise SolverError(
                ErrorCode.UNSUPPORTED,
                "A run of SFINCS cannot replace files of the flood model.",
                "Leave out the inputs, and change the folder of the flood model.",
            )
        source = inside(self.workspace, self.config.domain.path)
        if not (source / SETTINGS).is_file():
            raise SolverError(
                ErrorCode.INVALID_CONFIG,
                f"{self.config.domain.path} has no {SETTINGS}.",
                "For SFINCS, domain.path is the folder of the flood model.",
            )
        try:
            self._about = sfincs.read_about(source)
            self._copy(source)
            self._change_settings(options)
            self._add_boundaries()
        except FloodError as problem:
            raise SolverError(ErrorCode.INPUT_INVALID, self._clean(str(problem))) from None

    def _options(self) -> SfincsOptions:
        try:
            return SfincsOptions.model_validate(self.config.options)
        except ValidationError as error:
            problems = (f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
            raise SolverError(
                ErrorCode.INVALID_CONFIG,
                f"The options for SFINCS are not right. {'; '.join(problems)}.",
                f"SFINCS has the options {', '.join(SfincsOptions.model_fields)}.",
            ) from None

    def _copy(self, source: Path) -> None:
        """Only the files that the settings name, so the folder can also hold old runs."""
        self._model = self.folder / MODEL
        self._model.mkdir()
        text = (source / SETTINGS).read_bytes()
        (self._model / SETTINGS).write_bytes(text)
        self._settings = read_settings(text.decode("latin-1"))
        for key, name in self._settings.items():
            if not key.endswith("file") or name in ("", "none"):
                continue
            if Path(name).name != name:
                raise FloodError(
                    f'"{key}" in {SETTINGS} is {name}. The files must be in the folder of the '
                    "flood model, and named without a folder."
                )
            found = inside(self.workspace, f"{self.config.domain.path}/{name}")
            if not found.is_file():
                raise FloodError(f'"{key}" in {SETTINGS} is {name}, which is not a file.')
            shutil.copyfile(found, self._model / name)

    def _change_settings(self, options: SfincsOptions) -> None:
        settings, crs = self._settings, self.config.domain.crs
        changes: dict[str, Any] = {}
        if "epsg" not in settings:
            raise FloodError(
                f"{SETTINGS} does not name the coordinate system of the flood model. Add a line "
                'such as "epsg = 32615".'
            )
        if crs and crs != f"EPSG:{settings['epsg']}":
            raise FloodError(f"The flood model is in EPSG:{settings['epsg']}, and not in {crs}.")
        self._start = sfincs.time_of(settings, "tstart")
        self._stop = sfincs.time_of(settings, "tstop")
        if self.config.time:
            timed = [k for k, v in settings.items() if TIMED.fullmatch(k) and v not in ("", "none")]
            reference = settings.get("tref", settings["tstart"]) if timed else None
            self._start, self._stop = self.config.time.start, self.config.time.end
            changes["tstart"] = f"{self._start:%Y%m%d %H%M%S}"
            changes["tstop"] = f"{self._stop:%Y%m%d %H%M%S}"
            changes["tref"] = reference or changes["tstart"]
        if self._stop <= self._start:
            raise FloodError(f"In {SETTINGS}, tstop is not after tstart.")
        # One map of the highest values, over the whole run.
        changes["dtmaxout"] = int((self._stop - self._start).total_seconds())
        changes["outputformat"] = "net"
        # With detail inside the cells, the depth is the water in a cell divided by its area.
        changes["storehsubgrid"] = changes["storehmean"] = 1
        if any(isinstance(o, MapOutput) and o.variable == "velocity" for o in self.config.outputs):
            changes["storevelmax"] = 1
        if options.advection is not None:
            changes["advection"] = int(options.advection)
        if options.alpha is not None:
            changes["alpha"] = options.alpha
        path = self._model / SETTINGS
        text = path.read_bytes().decode("latin-1")
        for key, value in changes.items():
            text = with_setting(text, key, str(value))
        path.write_bytes(text.encode("latin-1"))
        self._settings = read_settings(text)

    def _add_boundaries(self) -> None:
        given = self.config.boundaries
        files = [b for b in given if isinstance(b, InflowFile)]
        rivers = [b for b in given if isinstance(b, SeriesBoundary) and b.type == "discharge"]
        levels = [b for b in given if isinstance(b, SeriesBoundary) and b.type == "water_level"]
        if len(files) > 1 or (files and rivers):
            raise SolverError(
                ErrorCode.UNSUPPORTED,
                "SFINCS takes one inflow file, or discharge at one or more places, and not both.",
                "Make one inflow file with all gauges, in one run of WetSpa, or give a discharge "
                "for each river.",
            )
        self._volumes: dict[str, float] = {}
        if files:
            self._inflow = Inflow.load(inside(self.workspace, files[0].path))
            placed = sfincs.place(self._inflow, self._about)
            self._volumes = sfincs.write(placed, self._model).volumes_m3
        elif rivers:
            self._add_rivers(rivers)
        elif self._about.inflow and self._settings.get("srcfile", "none") in ("", "none"):
            raise SolverError(
                ErrorCode.INVALID_CONFIG,
                "This flood model needs river flow, and the run gives none.",
                f"Give the flow at {', '.join(self._about.inflow)}, from a run of WetSpa or as "
                "discharge.",
            )
        if levels:
            self._add_levels(levels)
        self._settings = read_settings((self._model / SETTINGS).read_bytes().decode("latin-1"))

    def _add_rivers(self, rivers: list[SeriesBoundary]) -> None:
        named = [river.at for river in rivers if isinstance(river.at, str)]
        known = self._about.inflow
        if named and sorted(named) != sorted(known):
            raise FloodError(
                f"The run gives the flow at {', '.join(named)}. "
                + (
                    f"This flood model takes it at {', '.join(known)}, each of them once."
                    if known
                    else "This flood model has no places with a name, so give x and y instead."
                )
            )
        places = []
        for river in rivers:
            series = self._series(river, lowest=0)
            self._rivers[river.name] = series
            self._volumes[river.name] = series.sums([self._start, self._stop])[-1]
            cells = known[river.at] if isinstance(river.at, str) else [river.at]
            # Shared equally by the cells of a wide river, as for an inflow file.
            part = Series(series.times, [value / len(cells) for value in series.values])
            for number, (x, y) in enumerate(cells, 1):
                name = river.name if len(cells) == 1 else f"{river.name[:59]}_{number}"
                places.append(Given(name, x, y, part))
        sfincs.write_flows(places, self._model)

    def _add_levels(self, levels: list[SeriesBoundary]) -> None:
        for level in levels:
            if isinstance(level.at, str):
                raise SolverError(
                    ErrorCode.UNSUPPORTED,
                    f'SFINCS does not know the place "{level.at}" of the water level {level.name}.',
                    "Give x and y in the coordinate system of the flood model.",
                )
        places = [Given(level.name, *level.at, self._series(level)) for level in levels]
        sfincs.write_levels(places, self._model)

    def _series(self, boundary: SeriesBoundary, lowest: float = float("-inf")) -> Series:
        """The values during the run, with a row at its start and its end."""
        if boundary.value is not None:
            if boundary.value < lowest:
                raise FloodError(f"The value of {boundary.name} must not be below {lowest:g}.")
            return constant(boundary.value, self._start, self._stop)
        series = read_series(inside(self.workspace, boundary.path), boundary.path, lowest)
        first, last = series.times[0], series.times[-1]
        if first > self._start or last < self._stop:
            raise FloodError(
                f"The run goes from {self._start} to {self._stop}, but the values of "
                f"{boundary.name} go from {first} to {last}. Choose another period, or a longer "
                "series."
            )
        return series.during(self._start, self._stop)

    # -- run ------------------------------------------------------------------------------

    def run(self) -> None:
        if self._end is not None:
            return
        self._progress = Progress(step="reading", done=0, total=100)
        folder = self._model.resolve()
        command = [self._command]
        if self._command == DOCKER:
            # --init passes a stop signal on, which SFINCS as the first program would ignore.
            command += ["run", "--rm", "--init", "--name", self._container, "--network", "none"]
            command += ["--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{folder}:/data", IMAGE]
        try:
            self._program = Program(command, folder, self._log)
        except OSError as error:
            raise SolverError(
                ErrorCode.SOLVER_MISSING,
                f"SFINCS did not start: {error.strerror}.",
                "Look at sfincs_command in the settings of the runner.",
            ) from None

    def status(self) -> RunStatus:
        if self._end:
            return self._end
        if self._program is None:
            return RunStatus(state=RunState.QUEUED)
        code = self._program.wait(0)
        log = list(self._log)
        self._progress = _how_far(log) or self._progress
        if code is None:
            return RunStatus(state=RunState.RUNNING, progress=self._progress, log=log)
        error = self._why(code, log)
        state = RunState.FAILED if error else RunState.SUCCEEDED
        self._end = RunStatus(state=state, progress=self._progress, error=error, log=log)
        return self._end

    def cancel(self) -> None:
        if self._end:
            return
        if self._program:
            if self._program.wait(0) is not None:
                return  # it ended by itself, and status() tells how
            self._program.stop()
            if self._command == DOCKER:
                # When docker itself had to be killed, the container would go on without it.
                command = [DOCKER, "rm", "--force", self._container]
                _quietly(command)
        self._end = RunStatus(state=RunState.CANCELLED, log=list(self._log))

    def _why(self, code: int, log: list[str]) -> RunError | None:
        text = "\n".join(log)
        if "Minimum time step of" in text:
            return SolverError(
                ErrorCode.UNSTABLE,
                "The calculation of SFINCS became unstable, with water that flows too fast.",
                "Look for steep steps in the ground where the river enters, or lower the option "
                "alpha. Then start again.",
            ).error
        if code == 0:
            if "Simulation finished" in text:
                return None
            code_text = "without finishing the simulation"
        elif self._command == DOCKER and DOCKER_FAILED <= code <= DOCKER_FAILED + 2:
            return SolverError(
                ErrorCode.SOLVER_MISSING,
                f"Docker could not start SFINCS. {self._clean(log[-1]) if log else ''}",
                "Look if Docker runs on this computer, and if you may use it without sudo.",
            ).error
        elif code in (-9, 137):
            return SolverError(
                ErrorCode.OUT_OF_MEMORY,
                "The computer stopped SFINCS. This usually happens when the memory is full.",
                "Close other programs, then start again.",
            ).error
        else:
            code_text = f"with the exit code {code}"
        errors = [line.split(":", 1)[1].strip() for line in log if line.startswith("Error   :")]
        what = f"SFINCS stopped {code_text}."
        if errors:
            what = f"SFINCS stopped: {self._clean(errors[-1])}"
        return SolverError(
            ErrorCode.SOLVER_FAILED,
            what,
            "Read the last lines of the technical log, correct the flood model and start again.",
        ).error

    # -- outputs --------------------------------------------------------------------------

    def _results(self) -> Any:
        if self._found is None:
            from ..flood.results import Results

            try:
                self._found = Results(self._model, self._settings, self._start)
            except (OSError, KeyError, IndexError, ValueError):
                raise _damaged() from None
        return self._found

    def collect_outputs(self) -> RunOutputs:
        results = self._results()
        files = []
        try:
            if results.gauges:
                results.write_levels(self._model / "water_level.csv")
                files.append(_file("water_level", "series", "water_level.csv", "text/csv"))
            if results.sections:
                results.write_flows(self._model / "discharge.csv")
                files.append(_file("discharge", "series", "discharge.csv", "text/csv"))
            # The form of these maps knows only square cells to the north.
            if not results.angle and results.size[0] == results.size[1]:
                for variable, values in self._maps(results):
                    name = f"{variable}_max"
                    results.write_grid(values, self._model / f"{name}.asc")
                    files.append(_file(name, "map", f"{name}.asc", "text/plain"))
        except OSError:
            raise _damaged() from None
        for name in ("sfincs_map", "sfincs_his"):
            if (self._model / f"{name}.nc").is_file():
                files.append(_file(name, "netcdf", f"{name}.nc", "application/x-netcdf"))
        files.append(_file("settings", "report", SETTINGS, "text/plain"))
        summary = {"version": VERSION if self._command == DOCKER else None}
        if self._volumes:
            summary["inflow_million_m3"] = round(sum(self._volumes.values()) / 1e6, 3)
        return RunOutputs(files=files, summary=summary | results.summary())

    def _maps(self, results: Any) -> list[tuple[str, Any]]:
        asked = [o.variable for o in self.config.outputs if isinstance(o, MapOutput)]
        found = {
            "water_depth": results.depth,
            "water_level": results.level,
            "velocity": results.velocity,
        }
        return [(name, found[name]) for name in dict.fromkeys(["water_depth", *asked])]

    def pack_results(self, file: Path, observed: bool) -> None:
        """A flood map of the website, with the flow that went in. SFINCS has no measured values."""
        from ..flood.results import dump

        results = self._results()
        data = {
            "format": "rffm-flood-map",
            "schema": 1,
            "title": self.config.title,
            "model": "SFINCS",
            "vertical_datum": self._about.vertical_datum or "the datum of the flood model",
            "start": self._start.isoformat(timespec="minutes"),
            "end": self._stop.isoformat(timespec="minutes"),
            "summary": results.summary(),
            "inflow": self._inflow_part(),
            # The river at its usual flow is not known.
            "river": {"type": "MultiPolygon", "coordinates": []},
            **results.flood_map(),
        }
        try:
            dump(data, file)
        except (OSError, ValueError):
            raise _damaged() from None

    def _inflow_part(self) -> dict[str, Any] | None:
        """The flow at each gauge during the run, as the hydrological model gave it."""
        if self._rivers:
            return self._given_flow()
        if (inflow := self._inflow) is None:
            return None
        step = (inflow.end - inflow.start) / len(inflow.points[0].q_m3s)
        first = (self._start - inflow.start) // step
        last = -((inflow.start - self._stop) // step)
        return {
            "title": inflow.title,
            "model": inflow.model,
            "start": (inflow.start + first * step).isoformat(timespec="minutes"),
            "dt_hours": inflow.dt_hours,
            "points": [
                {"name": p.name, "q_m3s": [float(f"{q:.5g}") for q in p.q_m3s[first:last]]}
                for p in inflow.points
            ],
        }

    def _given_flow(self) -> dict[str, Any]:
        """The discharge that the run itself gave, as the mean of each step."""
        length = self._stop - self._start
        hours = 1 + (length // timedelta(hours=1)) // CHART_STEPS
        step = timedelta(hours=hours)
        count = -(-length // step)
        times = [min(self._start + n * step, self._stop) for n in range(count + 1)]
        seconds = [(b - a).total_seconds() for a, b in zip(times, times[1:], strict=False)]
        points = []
        for name, series in self._rivers.items():
            sums = series.sums(times)
            parts = zip(sums, sums[1:], seconds, strict=False)
            flows = [float(f"{(b - a) / s:.5g}") for a, b, s in parts]
            points.append({"name": name, "q_m3s": flows})
        return {
            "title": "Discharge of this run",
            "model": GIVEN,
            "start": self._start.isoformat(timespec="minutes"),
            "dt_hours": hours,
            "points": points,
        }


def _check_output(output: SeriesOutput | MapOutput) -> None:
    if isinstance(output, SeriesOutput):
        if output.variable not in ("water_level", "discharge") or output.at:
            raise SolverError(
                ErrorCode.UNSUPPORTED,
                "SFINCS gives the water_level at all points of its obsfile, and the discharge "
                "through all lines of its crsfile. A run cannot choose others.",
                'Leave out "at", and put the places into the flood model.',
            )
    elif output.variable not in MAPS or output.statistic != "max" or output.window:
        raise SolverError(
            ErrorCode.UNSUPPORTED,
            f"SFINCS makes no such map of {output.variable} ({output.statistic}).",
            f"It makes the highest (max) {', '.join(MAPS)} of the whole run.",
        )


def _how_far(log: list[str]) -> Progress | None:
    for line in reversed(log):
        if found := PERCENT.match(line):
            left = None if found[2] == "-" else round(float(found[2]))
            return Progress(
                step="simulation", done=min(int(found[1]), 100), total=100, seconds_left=left
            )
    return None


def _file(name: str, kind: str, path: str, media_type: str) -> OutputFile:
    return OutputFile(name=name, type=kind, path=f"{MODEL}/{path}", media_type=media_type)


def _damaged() -> SolverError:
    return SolverError(
        ErrorCode.OUTPUT_INVALID,
        "The output of SFINCS is missing or damaged.",
        "Look if the disk is full, then start again.",
    )


def _quietly(command: list[str]) -> int | None:
    """The exit code of a short command, or None when it could not run."""
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=DOCKER_SECONDS,
        ).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None

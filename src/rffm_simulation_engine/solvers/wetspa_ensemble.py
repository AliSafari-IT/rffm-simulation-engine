"""Many WetSpa runs in one job: a list of parameter sets, each with the same inputs as the others.

An experiment compares a baseline with alternatives that differ in their input. Here every
parameter set runs with the input of the baseline **and** with that of each alternative, so the
effect of an alternative is known for each set by itself. The sets come from outside, already
drawn: nothing here is random, and the same config gives the same results.

Only a few numbers of each run are kept, because hundreds of series would be too large.
"""

import csv
import json
import math
import shutil
import threading
from bisect import bisect_left
from collections import deque
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from pathlib import Path
from statistics import fmean
from typing import Any

from .. import __version__
from ..runner.failure import ENV_FILE, failure_texts
from ..runner.process import LOG_LINES, STOP_SECONDS, Program
from .config import RunConfig
from .state import (
    ErrorCode,
    OutputFile,
    Progress,
    RunOutputs,
    RunState,
    RunStatus,
    SolverError,
)
from .wetspa import OUTPUT, SETTINGS, TOO_OLD, Ensemble, WetSpaAdapter

FORMAT = "rffm-ensemble"
SCHEMA = 1
RESULTS = "ensemble.json"
OUTLET = "basin_outlet"
#: When all of the first runs fail, the others would too.
GIVE_UP_AFTER = 10


class WetSpaEnsemble(WetSpaAdapter):
    """Runs the sets of the option ``ensemble``, ``workers`` at the same time."""

    def __init__(
        self,
        config: RunConfig,
        workspace: Path,
        folder: Path,
        command: str = "rffm-wetspa",
        workers: int = 1,
    ) -> None:
        super().__init__(config, workspace, folder, command)
        self._workers = workers
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._running: set[Program] = set()
        self._tasks: list[Future[None]] = []
        self._done = 0

    def prepare(self) -> None:
        """Check the inputs of the baseline and of each alternative, as for a single run."""
        options = self._checked_options()
        if options.ensemble is None:
            raise SolverError(ErrorCode.INVALID_CONFIG, "This run has no parameter sets.")
        if self.config.outputs or options.inflow_gauges:
            raise SolverError(
                ErrorCode.UNSUPPORTED,
                "Runs with many parameter sets write no maps and no inflow files.",
                "Leave out the outputs and the inflow gauges.",
            )
        self._plan: Ensemble = options.ensemble
        self._places = [OUTLET, *(point.name for point in options.analysis_points)]
        self._parts: list[WetSpaAdapter] = []
        own = {k: v for k, v in self.config.options.items() if k != "ensemble"}
        for number in range(len(self._plan.others) + 1):
            inputs, options_ = dict(self.config.inputs), dict(own)
            if number:
                other = self._plan.others[number - 1]
                inputs, options_["input_sha256"] = dict(other.inputs), dict(other.input_sha256)
            folder = self.folder / f"part-{number}"
            folder.mkdir()
            part = WetSpaAdapter(
                self.config.model_copy(update={"inputs": inputs, "options": options_}),
                self.workspace,
                folder,
                self._command,
            )
            part.on_wait = self.on_wait
            part.prepare()
            self._parts.append(part)
        self._values: list[list[dict[str, Any] | None]] = [
            [None] * len(self._parts) for _ in self._plan.sets
        ]
        self._errors: list[str | None] = [None] * len(self._plan.sets)

    def run(self) -> None:
        if self._tasks:
            return
        self._pool = ThreadPoolExecutor(self._workers)
        for number in range(len(self._plan.sets)):
            self._tasks.append(self._pool.submit(self._one_set, number))
        self._pool.shutdown(wait=False)

    @property
    def _total(self) -> int:
        return len(self._plan.sets) * len(self._parts)

    def _one_set(self, number: int) -> None:
        """The same parameters with each input. One failure makes the whole set useless, because
        an effect needs both runs."""
        for part in range(len(self._parts)):
            if self._stop.is_set():
                return
            if self._errors[number] is None:
                try:
                    self._values[number][part] = self._one_run(number, part)
                except SolverError as problem:
                    self._errors[number] = self._clean(problem.error.what)[:300]
            with self._lock:
                self._done += 1

    def _one_run(self, number: int, part: int) -> dict[str, Any]:
        folder = self.folder / f"set-{number}-{part}"
        folder.mkdir()
        failure = folder / "failure.json"
        settings = {
            "extends": str((self._parts[part].folder / SETTINGS).resolve()),
            "output_dir": str((folder / OUTPUT).resolve()),
            "parameters": dict(zip(self._plan.parameters, self._plan.sets[number], strict=True)),
        }
        (folder / SETTINGS).write_text(json.dumps(settings), encoding="utf-8")
        log: deque[str] = deque(maxlen=LOG_LINES)
        try:
            program = Program(
                [self._command, "run", str((folder / SETTINGS).resolve())],
                folder,
                log,
                {ENV_FILE: str(failure.resolve())},
            )
            with self._lock:
                self._running.add(program)
            try:
                while (code := program.wait(1)) is None:
                    if self._stop.is_set():
                        program.stop()
                        raise SolverError(ErrorCode.SOLVER_FAILED, "The run was stopped.")
            finally:
                with self._lock:
                    self._running.discard(program)
            if code == 2 and not failure.is_file():
                raise SolverError(ErrorCode.SOLVER_MISSING, *TOO_OLD)
            if code:
                raise SolverError(
                    ErrorCode.SOLVER_FAILED, *failure_texts("run", code, failure, list(log))
                )
            return measures(folder / OUTPUT, self._places, self._plan)
        except (OSError, KeyError, ValueError) as problem:
            text = f"The results of this run cannot be read ({type(problem).__name__})."
            raise SolverError(ErrorCode.OUTPUT_INVALID, text) from None
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def status(self) -> RunStatus:
        if self._end:
            return self._end
        if not self._tasks:
            return RunStatus(state=RunState.QUEUED)
        with self._lock:
            done = self._done
        # The website counts the runs of a calibration in the same way.
        found: dict[str, Any] = {
            "progress": Progress(step="ensemble", done=done, total=self._total),
            "log": list(self._log),
        }
        failed = [error for error in self._errors if error]
        finished = sum(task.done() for task in self._tasks)
        hopeless = finished >= GIVE_UP_AFTER and len(failed) >= finished
        if finished < len(self._tasks) and not hopeless:
            return RunStatus(state=RunState.RUNNING, **found)
        if hopeless:
            self._halt()
        for task in self._tasks:
            if task.done() and not task.cancelled() and (problem := task.exception()):
                raise problem  # a mistake in RFFM itself
        error = None
        if failed and (hopeless or len(failed) == len(self._tasks)):
            error = SolverError(
                ErrorCode.SOLVER_FAILED,
                f"The model failed with each of the first {len(failed)} parameter sets. "
                f"The first time: {failed[0]}",
                "Look if the baseline runs by itself, and if the ranges of the parameters fit.",
            ).error
        state = RunState.FAILED if error else RunState.SUCCEEDED
        self._end = RunStatus(state=state, error=error, **found)
        return self._end

    def cancel(self) -> None:
        for part in getattr(self, "_parts", []):
            part.cancel()
        super().cancel()
        self._halt()
        if not self._end:
            self._end = RunStatus(state=RunState.CANCELLED, log=list(self._log))

    def _halt(self) -> None:
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        with self._lock:
            running = list(self._running)
        for program in running:
            program.stop()
        wait(self._tasks, timeout=STOP_SECONDS)  # so that the folder can be deleted

    def collect_outputs(self) -> RunOutputs:
        for part in self._parts:
            part.check_unchanged()
        failed = sum(error is not None for error in self._errors)
        results = {
            "format": FORMAT,
            "schema": SCHEMA,
            "generator": f"rffm-simulation-engine {__version__}",
            "parameters": self._plan.parameters,
            "places": self._places,
            "settings": self._plan.model_dump(
                include={"warmup_days", "water_year_month", "time_label"}
            ),
            "inputs": [part.inputs for part in self._parts],
            "members": [
                {"values": values, "error": error, "runs": None if error else runs}
                for values, error, runs in zip(
                    self._plan.sets, self._errors, self._values, strict=True
                )
            ],
        }
        text = json.dumps(results, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        (self.folder / RESULTS).write_text(text + "\n", encoding="utf-8")
        file = OutputFile(
            name="ensemble", type="ensemble", path=RESULTS, media_type="application/json"
        )
        return RunOutputs(files=[file], summary={"sets": len(self._errors), "failed": failed})

    def pack_results(self, file: Path, observed: bool) -> None:
        """``observed`` does not matter: only scores are in it, and no measured flow."""
        shutil.copyfile(self.folder / RESULTS, file)


# --- The numbers of one run -----------------------------------------------------------------


def measures(output: Path, places: Sequence[str], plan: Ensemble) -> dict[str, Any]:
    """Of each place, by the definitions of docs/experiments.md in rffm-backend-api: a flow is
    the mean of its step, and a quantile has straight lines between the ranked values."""
    run = json.loads((output / "run.json").read_text(encoding="utf-8"))
    if run.get("flow_possible") is False:
        raise SolverError(
            ErrorCode.UNSTABLE, "The model gave impossible flow, with more water than fell as rain."
        )
    step = timedelta(hours=run["dt_hours"])
    times, flow = _columns(output / "discharge.csv", ["q_m3s"], ["q_obs_m3s"])
    flows = {OUTLET: flow["q_m3s"]}
    if len(places) > 1:
        names = [f"{name}_q_m3s" for name in places[1:]]
        _, more = _columns(output / "gauges.csv", names, [])
        flows |= {name: more[f"{name}_q_m3s"] for name in places[1:]}
    begins = times if plan.time_label == "start" else [t - step for t in times]
    first = bisect_left(begins, begins[0] + timedelta(days=plan.warmup_days))
    if len(begins) - first < 2:
        raise SolverError(
            ErrorCode.INVALID_CONFIG, "The warm-up is as long as the runs, so nothing is left."
        )
    begins = begins[first:]
    years = whole_years(begins, step, plan.water_year_month)
    found: dict[str, Any] = {"places": []}
    for name in places:
        q = flows[name][first:]
        if len(q) != len(begins) or not all(map(math.isfinite, q)):
            raise ValueError("a flow is missing")
        found["places"].append(
            {
                "max_m3s": max(q),
                "mean_m3s": fmean(q),
                "q95_m3s": quantile(q, 0.95),
                "q50_m3s": quantile(q, 0.50),
                "q05_m3s": quantile(q, 0.05),
                "annual_maximum": fmean(max(q[a:b]) for a, b in years) if years else None,
            }
        )
    observed = flow.get("q_obs_m3s")
    found["scores"] = scores(flows[OUTLET][first:], observed[first:]) if observed else None
    return found


def _columns(
    path: Path, needed: list[str], wanted: list[str]
) -> tuple[list[datetime], dict[str, list[float]]]:
    with path.open(newline="", encoding="utf-8") as file:
        rows = csv.reader(file)
        header = [name.strip() for name in next(rows)]
        places = {name: header.index(name) for name in needed}
        places |= {name: header.index(name) for name in wanted if name in header}
        times: list[datetime] = []
        found: dict[str, list[float]] = {name: [] for name in places}
        for row in rows:
            times.append(datetime.fromisoformat(row[0].strip()))
            for name, place in places.items():
                found[name].append(float(row[place]))
    return times, found


def quantile(values: list[float], share: float) -> float:
    ranked = sorted(values)
    place = share * (len(ranked) - 1)
    low = math.floor(place)
    high = min(low + 1, len(ranked) - 1)
    return ranked[low] + (ranked[high] - ranked[low]) * (place - low)


def whole_years(begins: list[datetime], step: timedelta, month: int) -> list[tuple[int, int]]:
    """First step of each whole water year, and the one after its last."""
    found = []
    end = begins[-1] + step
    number = begins[0].year - 1
    while (start := datetime(number, month, 1)) < end:
        stop = datetime(number + 1, month, 1)
        if begins[0] <= start and stop <= end:
            found.append((bisect_left(begins, start), bisect_left(begins, stop)))
        number += 1
    return found


def scores(q: list[float], observed: list[float]) -> dict[str, float] | None:
    """NSE and KGE (2009) where flow was measured. WetSpa writes a missing value below zero."""
    pairs = [(s, o) for s, o in zip(q, observed, strict=True) if o >= 0]
    if len(pairs) < 2:
        return None
    mean_s, mean_o = fmean(s for s, _ in pairs), fmean(o for _, o in pairs)
    square_s = math.fsum((s - mean_s) ** 2 for s, _ in pairs)
    square_o = math.fsum((o - mean_o) ** 2 for _, o in pairs)
    if not square_s or not square_o or not mean_o:
        return None
    both = math.fsum((s - mean_s) * (o - mean_o) for s, o in pairs)
    correlation = both / math.sqrt(square_s * square_o)
    spread, volume = math.sqrt(square_s / square_o), mean_s / mean_o
    return {
        "nse": 1 - math.fsum((s - o) ** 2 for s, o in pairs) / square_o,
        "kge": 1 - math.hypot(correlation - 1, spread - 1, volume - 1),
    }

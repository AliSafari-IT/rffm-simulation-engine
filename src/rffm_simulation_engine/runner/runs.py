"""Carry out a run config of any model, through the common interface in ``solvers``."""

import logging
import shutil
from collections import deque
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from ..solvers import (
    MODELS,
    ErrorCode,
    RunConfig,
    RunOutputs,
    RunState,
    RunStatus,
    SolverAdapter,
    SolverError,
    WetSpaEnsemble,
    adapter_for,
    execute,
)
from ..solvers.config import InflowFile
from .api import Api, ApiRefused, ApiUnavailable, AttemptEnded, Job
from .calibration import NotAllowed, new_output_folder
from .failure import JobFailed
from .settings import Settings
from .uploads import fetch_uploads

RUNS = "runs"

logger = logging.getLogger("rffm-runner")


def model_features(settings: Settings) -> tuple[str, ...]:
    """What the runner tells the API: for each model that it can run, one name."""
    able = (name for name in MODELS if name != "sfincs" or settings.sfincs_command)
    return tuple(f"model_{name}" for name in able)


def run_model(
    job: Job,
    settings: Settings,
    api: Api,
    folder: Path,
    log: deque[str],
    clean: Callable[[str], str],
    every: float,
    max_bytes: int,
) -> Path:
    """Run the model in ``folder``, and return the results file for the website."""
    show_progress = True

    def tell(status: RunStatus) -> None:
        nonlocal show_progress
        log.clear()
        log.extend(status.log)
        lines = [clean(line) for line in status.log]
        progress = status.progress and status.progress.model_dump(exclude_defaults=True)
        news = {"progress": progress} if progress and show_progress else {}
        try:
            answer = api.heartbeat(job, lines, news)
        except ApiUnavailable as problem:
            # The model keeps running, because the connection may be back before the end.
            logger.warning("Job %s: heartbeat not sent. %s", job.id, problem)
            return
        except ApiRefused as problem:
            # A run must not be lost because of what is only shown.
            if problem.status != 422 or not news:
                raise
            logger.warning("Job %s: the progress is not shown. %s", job.id, problem)
            show_progress = False
            return tell(status)
        if answer.get("cancelled") is True:
            raise AttemptEnded("The run was cancelled.")

    tell(RunStatus(state=RunState.RUNNING))  # hears at once about a run that was cancelled
    results = folder / "results.json"
    try:
        config = _config(job)
        fetch_uploads(config, settings.workspace, api)
        adapter = _adapter(config, settings, folder / "run")
        outputs = execute(adapter, tell, every)
        observed = settings.include_observed and not _is_private(config, settings)
        adapter.pack_results(results, observed)
        if observed and results.stat().st_size > max_bytes:
            logger.warning("Job %s: too large with the measured flow, so it is left out.", job.id)
            adapter.pack_results(results, observed=False)
    except SolverError as problem:
        error = problem.error
        raise JobFailed(error.what, error.todo, error.code.value) from None
    _keep(outputs, config, settings.workspace, folder / "run", job)
    return results


def _config(job: Job) -> RunConfig:
    try:
        return RunConfig.model_validate(job.options)
    except ValidationError as error:
        first = error.errors()[0]
        raise SolverError(
            ErrorCode.INVALID_CONFIG,
            f"This runner cannot read the run. {'.'.join(map(str, first['loc']))}: {first['msg']}.",
            "Update the runner as its README describes, and try again.",
        ) from None


def _adapter(config: RunConfig, settings: Settings, folder: Path) -> SolverAdapter:
    folder.mkdir()
    # The owner of the computer names the programs in the settings.
    more = {}
    if config.solver == "wetspa":
        more = {"command": settings.model_command}
        if config.options.get("ensemble") is not None:
            workers = settings.workers
            return WetSpaEnsemble(config, settings.workspace, folder, workers=workers, **more)
    elif config.solver == "sfincs":
        if not settings.sfincs_command:
            raise SolverError(
                ErrorCode.SOLVER_MISSING,
                "SFINCS is not switched on for this computer.",
                "Set sfincs_command in the settings of the runner, as its README describes.",
            )
        more = {"command": settings.sfincs_command}
    return adapter_for(config)(config, settings.workspace, folder, **more)


def _is_private(config: RunConfig, settings: Settings) -> bool:
    """Whether anything that the run reads is in a private basin."""
    paths = [config.domain.path, *config.inputs.values()]
    for boundary in config.boundaries:
        if isinstance(boundary, InflowFile) or boundary.path:
            paths.append(boundary.path)
    return any(settings.is_private(settings.workspace / path) for path in paths)


def _keep(outputs: RunOutputs, config: RunConfig, workspace: Path, run: Path, job: Job) -> None:
    """Copy what the model wrote to a new folder beside the basin.

    The results are safe already, so a full disk here does not fail the run.
    """
    domain = (workspace / config.domain.path).resolve()
    try:
        basin = domain if domain.is_dir() else domain.parent
        kept = new_output_folder(basin, workspace, job.id, RUNS)
        (kept / "run-config.json").write_text(config.to_json(), encoding="utf-8")
        for file in outputs.files:
            target = kept / Path(file.path).name
            shutil.copyfile(run / file.path, target)
        logger.info("Job %s: the files of the model are in %s", job.id, kept)
    except (OSError, NotAllowed) as problem:
        logger.warning("Job %s: the files of the model are not kept. %s", job.id, problem)

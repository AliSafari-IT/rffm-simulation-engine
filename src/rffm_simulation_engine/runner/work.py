"""Ask for jobs, run them, and send back the results."""

import logging
import tempfile
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .api import Api, ApiRefused, ApiUnavailable, AttemptEnded, Job
from .privacy import PathRemover
from .process import LOG_LINES, run_program
from .settings import Settings

POLL_SECONDS = 10
HEARTBEAT_SECONDS = 30
RETRY_SECONDS = 5
MAX_WAIT_SECONDS = 300
MAX_RESULTS_BYTES = 50 * 1024 * 1024

logger = logging.getLogger("rffm-runner")


class JobFailed(Exception):
    """The job cannot be carried out. The text is sent to the API, so it names no folders."""


class Runner:
    def __init__(
        self, settings: Settings, api: Api, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._settings = settings
        self._api = api
        self._sleep = sleep

    def run_forever(self) -> None:
        wait = POLL_SECONDS
        while True:
            try:
                worked = self.run_next()
            except (ApiUnavailable, ApiRefused) as problem:
                logger.warning("%s Next try in %d seconds.", problem, wait)
                self._sleep(wait)
                wait = min(wait * 2, MAX_WAIT_SECONDS)
                continue
            wait = POLL_SECONDS
            if not worked:
                self._sleep(POLL_SECONDS)

    def run_next(self) -> bool:
        """Carry out one job. Returns False when none is waiting."""
        job = self._api.take_next(self._settings.name)
        if job is None:
            return False
        logger.info("Job %s: started (%s)", job.id, job.config_path)
        log: deque[str] = deque(maxlen=LOG_LINES)
        with tempfile.TemporaryDirectory(prefix="rffm-runner-") as folder:
            clean = PathRemover(self._settings.workspace, [Path(folder)])
            try:
                try:
                    content = self._run_model(job, Path(folder) / "results.json", log, clean)
                    self._deliver(lambda: self._api.send_results(job, content))
                    logger.info("Job %s: finished", job.id)
                except (JobFailed, ApiRefused) as problem:
                    error = clean(str(problem))
                    logger.warning("Job %s: failed. %s", job.id, error)
                    lines = [clean(line) for line in list(log)]
                    self._deliver(lambda: self._api.send_failure(job, error, lines))
            except AttemptEnded as reason:
                logger.info("Job %s: stopped. %s", job.id, reason)
        return True

    def _run_model(
        self, job: Job, results: Path, log: deque[str], clean: Callable[[str], str]
    ) -> bytes:
        if job.type != "run_package":
            raise JobFailed("This runner only knows the job type run_package.")
        config = find_config(self._settings.workspace, job.config_path)

        def heartbeat() -> None:
            try:
                cancelled = self._api.heartbeat(job, [clean(line) for line in list(log)])
            except ApiUnavailable as problem:
                # The model keeps running, because the connection may be back before the end.
                logger.warning("Job %s: heartbeat not sent. %s", job.id, problem)
            else:
                if cancelled:
                    raise AttemptEnded("The run was cancelled.")

        def model(step: str, *arguments: str) -> None:
            command = [self._settings.model_command, step, *arguments]
            try:
                code = run_program(command, config.parent, log, heartbeat, HEARTBEAT_SECONDS)
            except OSError as error:
                raise JobFailed(f"The model program did not start: {error.strerror}.") from None
            if code != 0:
                raise JobFailed(f"rffm-wetspa {step} stopped with exit code {code}.")

        heartbeat()  # hears at once about a run that was cancelled in the meantime
        model("run", str(config))
        observed = ["--include-observed"] if self._settings.include_observed else []
        model("bundle", str(config), "-o", str(results), *observed)
        try:
            if results.stat().st_size > MAX_RESULTS_BYTES:
                raise JobFailed("The results file is over 50 MB.")
            return results.read_bytes()
        except OSError:
            raise JobFailed("The model wrote no results file.") from None

    def _deliver(self, send: Callable[[], None]) -> None:
        """Send the outcome of a run, and keep trying while the API cannot be reached."""
        wait = RETRY_SECONDS
        while True:
            try:
                return send()
            except ApiUnavailable as problem:
                logger.warning("%s The outcome is kept; next try in %d seconds.", problem, wait)
                self._sleep(wait)
                wait = min(wait * 2, MAX_WAIT_SECONDS)


def find_config(workspace: Path, config_path: str) -> Path:
    """The configuration file, only if it really lies inside the workspace folder."""
    try:
        # Follows links, so a link inside the workspace cannot lead out of it.
        config = (workspace / config_path).resolve(strict=True)
        inside = config.is_relative_to(workspace.resolve())
        is_file = config.is_file()
    except (OSError, ValueError, RuntimeError):
        raise JobFailed("The configuration was not found in the workspace folder.") from None
    if not inside:
        raise JobFailed("The configuration is outside the workspace folder.")
    if not is_file:
        raise JobFailed("The configuration is not a file.")
    return config

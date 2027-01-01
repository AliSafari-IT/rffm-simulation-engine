"""Ask for jobs, run them, and send back the results."""

import json
import logging
import subprocess
import tempfile
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .api import Api, ApiRefused, ApiUnavailable, AttemptEnded, Job
from .basins import BasinReport
from .calibration import (
    SETUP,
    NotAllowed,
    expected_fingerprint,
    new_output_folder,
    option_arguments,
    suffix_arguments,
)
from .failure import ENV_FILE, JobFailed, model_failure
from .installed import wetspa_id
from .mapsteps import FEATURE, ProjectReport, failed_step, find_project, step_choices, step_result
from .privacy import PathRemover
from .process import LOG_LINES, run_program
from .progress import ProgressReport
from .runs import model_features, run_model
from .settings import Settings, SettingsError

POLL_SECONDS = 10
HEARTBEAT_SECONDS = 30
RUN_HEARTBEAT_SECONDS = 10  # a single model run may take only a minute
RETRY_SECONDS = 5
HELP_SECONDS = 60
MAX_WAIT_SECONDS = 300
MAX_RESULTS_BYTES = 50 * 1024 * 1024
JOB_TYPES = ("run_model", "run_package", "calibrate_basin", "inspection", "map_step")

logger = logging.getLogger("rffm-runner")


class Runner:
    def __init__(
        self,
        settings: Settings,
        api: Api,
        sleep: Callable[[float], None] = time.sleep,
        reload: Callable[[], Settings] | None = None,
    ) -> None:
        self._settings = settings
        self._api = api
        self._sleep = sleep
        self._reload = reload
        self._problem = ""
        self._lists = self._reports()

    def _reports(self) -> list[BasinReport]:
        lists = [BasinReport(self._settings, self._api)]
        if self._settings.maps_command:
            lists.append(ProjectReport(self._settings, self._api))
        return lists

    def run_forever(self) -> None:
        wait = POLL_SECONDS
        worked = False
        while True:
            if self._use_new_settings():
                wait = POLL_SECONDS
            for report in self._lists:
                report.tell(now=worked)  # a calibration leaves new settings behind
            worked = False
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

    def _use_new_settings(self) -> bool:
        """A computer that was linked again has a new token, and the old one gets no runs."""
        if self._reload is None:
            return False
        try:
            settings = self._reload()
        except SettingsError as problem:
            # Somebody may be writing the file right now, so the old settings stay.
            if str(problem) != self._problem:
                logger.warning("The changed settings are not used. %s", problem)
            self._problem = str(problem)
            return False
        self._problem = ""
        if settings == self._settings:
            return False
        self._settings = settings
        self._api = Api(settings.api_url, settings.token)
        self._lists = self._reports()
        logger.info("The settings or the token changed. The new ones are used from now on.")
        return True

    def run_next(self) -> bool:
        """Carry out one job. Returns False when none is waiting."""
        maps = (FEATURE,) if self._settings.maps_command else ()
        # Looked up each time, because it can be updated while the runner is on.
        wetspa = wetspa_id(self._settings.model_command)
        job = self._api.take_next((*model_features(self._settings), *maps), wetspa)
        if job is None:
            return False
        logger.info("Job %s: started (%s)", job.id, job.config_path)
        log: deque[str] = deque(maxlen=LOG_LINES)
        with tempfile.TemporaryDirectory(prefix="rffm-runner-") as folder:
            clean = PathRemover(self._settings.workspace, [Path(folder)])
            try:
                try:
                    content = self._run_model(job, Path(folder), log, clean)
                    self._deliver(lambda: self._api.send_results(job, content))
                    logger.info("Job %s: finished", job.id)
                except (JobFailed, ApiRefused) as problem:
                    error = clean(str(problem))
                    logger.warning("Job %s: failed. %s", job.id, error)
                    lines = [clean(line) for line in list(log)]
                    code = getattr(problem, "code", None)
                    self._deliver(lambda: self._api.send_failure(job, error, lines, code))
            except AttemptEnded as reason:
                logger.info("Job %s: stopped. %s", job.id, reason)
        return True

    def _run_model(
        self, job: Job, temporary: Path, log: deque[str], clean: Callable[[str], str]
    ) -> bytes:
        if job.type not in JOB_TYPES:
            raise JobFailed(
                f"This runner only knows the job types {', '.join(JOB_TYPES)}. Update the runner."
            )
        if job.type == "run_model":
            limits = RUN_HEARTBEAT_SECONDS, MAX_RESULTS_BYTES
            return read_results(
                run_model(job, self._settings, self._api, temporary, log, clean, *limits)
            )
        results = temporary / "results.json"
        failure = temporary / "failure.json"
        if job.type == "map_step":
            config = find_project(self._settings.workspace, job.config_path, job.options)
        else:
            config = find_config(self._settings.workspace, job.config_path)
        private = self._settings.is_private(config)
        monthly = self._settings.share_monthly_values and not private
        progress = ProgressReport(temporary / "progress.json", monthly, clean)
        stop_file: Path | None = None  # set once this model can end its search early

        def report() -> None:
            lines = [clean(line) for line in list(log)]
            can_stop = {"can_stop": stop_file is not None}
            while True:
                news = progress.news()
                try:
                    answer = self._api.heartbeat(job, lines, news | can_stop)
                    break
                except ApiRefused as problem:
                    # Hours of model runs must not be lost because of what is only shown.
                    if problem.status != 422 or not news or not progress.leave_out_details():
                        raise
                    logger.warning("Job %s: progress with less details. %s", job.id, problem)
            progress.arrived(news, answer.get("scores"))
            if answer.get("cancelled") is True:
                raise AttemptEnded("The run was cancelled.")
            if answer.get("stop") is True and stop_file:
                stop_file.touch()  # the model finishes with the best values so far

        def heartbeat() -> None:
            try:
                report()
            except ApiUnavailable as problem:
                # The model keeps running, because the connection may be back before the end.
                logger.warning("Job %s: heartbeat not sent. %s", job.id, problem)

        def model(
            step: str, *arguments: str, every: float = HEARTBEAT_SECONDS, program: str = ""
        ) -> None:
            command = [program or self._settings.model_command, step, *arguments]
            try:
                code = run_program(
                    command, config.parent, log, heartbeat, every, {ENV_FILE: str(failure)}
                )
            except OSError as error:
                raise not_started(error) from None
            if code != 0:
                try:
                    heartbeat()  # so that the page shows how far it really came
                except ApiRefused as problem:
                    logger.warning("Job %s: last progress not sent. %s", job.id, problem)
                raise model_failure(step, code, failure, list(log))

        heartbeat()  # hears at once about a run that was cancelled in the meantime
        if job.type == "map_step":
            step, choices, maps = step_choices(job.options)
            chosen, reason = temporary / "choices.json", temporary / "step-failure.json"
            chosen.write_text(json.dumps(choices), encoding="utf-8")
            files = ["--choices", str(chosen), "-o", str(results), "--failure", str(reason)]
            shown = [f"--map={name}" for name in maps]
            try:
                model("step", str(config), step, *files, *shown, program=self._maps_program())
            except JobFailed:
                if told := failed_step(reason):
                    raise JobFailed(told) from None
                raise
            return step_result(read_results(results), clean)

        def bundle(step: str, source: Path) -> bytes:
            """Pack the results, with the observed discharge when it may and can be sent."""
            pack = (step, str(source), "-o", str(results))
            if self._settings.include_observed and not private and has_observed(config):
                model(*pack, "--include-observed")
                if not results.is_file() or results.stat().st_size <= MAX_RESULTS_BYTES:
                    return read_results(results)
                logger.warning(
                    "Job %s: the results are too large with the observed discharge, so it is "
                    "left out.",
                    job.id,
                )
            model(*pack)
            return read_results(results)

        if job.type == "run_package":
            follow = ["--progress", str(progress.file)] if self._knows("run", "--progress") else []
            model("run", str(config), *follow, every=RUN_HEARTBEAT_SECONDS)
            heartbeat()  # packing the results takes a moment too
            return bundle("bundle", config)

        def inspect(suffix: list[str], *more: str) -> bytes:
            self._check_model("inspect")
            model("inspect", str(config), "-o", str(results), *suffix, *more)
            return read_results(results)

        if job.type == "inspection":
            try:
                suffix = suffix_arguments(job.options)
            except NotAllowed as problem:
                raise JobFailed(str(problem)) from None
            content = inspect(suffix, *(["--monthly"] if monthly else []))
            return cleaned_inspection(content, clean, monthly)

        try:
            options = option_arguments(job.options)
            fingerprint = expected_fingerprint(job.options)
            suffix = suffix_arguments({"validation_suffix": job.options.get("validation_suffix")})
        except NotAllowed as problem:
            raise JobFailed(str(problem)) from None
        if any(job.options.get(name) is not None for name in SETUP):
            self._check_model("calibrate-basin", "--no-validation")
        if fingerprint and read_inspection(inspect(suffix)).get("fingerprint") != fingerprint:
            raise JobFailed(
                "The input data or the settings file changed after the input check. "
                "Check the input data again, and then start the calibration."
            )
        try:
            output = new_output_folder(config.parent, self._settings.workspace, job.id)
        except NotAllowed as problem:
            raise JobFailed(str(problem)) from None
        except OSError as error:
            raise JobFailed(f"Cannot make the output folder: {error.strerror}.") from None
        workers = f"--workers={self._settings.workers}"
        files = ["-o", str(output), "--progress", str(progress.file)]
        if monthly and self._knows("calibrate-basin", "--progress-monthly"):
            files.append("--progress-monthly")
        if self._knows("calibrate-basin", "--stop-file"):
            stop_file = temporary / "stop"
            files += ["--stop-file", str(stop_file)]
        model("calibrate-basin", str(config), *files, workers, *options)
        # The last runs of the search ended after the last heartbeat.
        before = None
        while progress.stored != before:
            before = progress.stored
            self._deliver(report)
        content = bundle("bundle-calibration", output)
        folder = output.relative_to(self._settings.workspace.resolve())
        return add_folder(content, folder)

    def _maps_program(self) -> str:
        if not self._settings.maps_command:
            raise JobFailed(
                "The program that prepares the maps is not installed on this computer.",
                "Install rffm-data-pipeline as the README of the runner describes.",
            )
        return self._settings.maps_command

    def _check_model(self, step: str, option: str = "") -> None:
        """Stop when the installed model does not know this step, or this option of it."""
        if not self._knows(step, option):
            raise JobFailed(
                "The rffm-wetspa on this computer is too old for this job. "
                "Update it as the README of the runner describes, and try again."
            )

    def _knows(self, step: str, option: str) -> bool:
        try:
            answer = subprocess.run(
                [self._settings.model_command, step, "--help"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=HELP_SECONDS,
            )
        except OSError as error:
            raise not_started(error) from None
        except subprocess.TimeoutExpired:
            raise JobFailed(
                "The model program does not answer.",
                "Restart the computer or install the model again, then start again.",
            ) from None
        return answer.returncode == 0 and option.encode() in answer.stdout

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


def not_started(error: OSError) -> JobFailed:
    return JobFailed(
        f"The model program did not start: {error.strerror}.",
        "Look if model_command in the settings of the runner is right, and if the model is "
        "installed. Then start again.",
    )


def has_observed(config: Path) -> bool:
    """Whether the basin has observed discharge at the outlet. Without it the model refuses to
    pack a run with observations."""
    try:
        return bool(json.loads(config.read_text(encoding="utf-8")).get("obs_discharge_file"))
    except (OSError, ValueError, AttributeError):
        return False


def read_results(file: Path) -> bytes:
    try:
        if file.stat().st_size > MAX_RESULTS_BYTES:
            raise JobFailed(
                "The results file is over 50 MB.",
                "Use a shorter record. Long hourly records make the largest files.",
            )
        return file.read_bytes()
    except OSError:
        raise JobFailed("The model wrote no results file.") from None


def add_folder(content: bytes, folder: Path) -> bytes:
    """Tell where the calibration is, inside the workspace, so that the modeler can find it."""
    try:
        data = json.loads(content)
        data["folder"] = folder.as_posix()
    except (ValueError, TypeError, RecursionError):
        raise JobFailed("The results file of the calibration is damaged.") from None
    return json.dumps(data, separators=(",", ":")).encode()


def read_inspection(content: bytes) -> dict:
    try:
        data = json.loads(content)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise JobFailed("The file of the input check is damaged.")
    return data


def cleaned_inspection(content: bytes, clean: Callable[[str], str], monthly: bool) -> bytes:
    """The input check without folder names, and without measured values unless they are shared."""

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        return value

    data = walk(read_inspection(content))
    if not monthly:
        data["monthly"] = None
    return json.dumps(data, separators=(",", ":")).encode()


def find_config(workspace: Path, config_path: str) -> Path:
    """The configuration file, only if it really lies inside the workspace folder."""
    try:
        # Follows links, so a link inside the workspace cannot lead out of it.
        config = (workspace / config_path).resolve(strict=True)
        inside = config.is_relative_to(workspace.resolve())
        is_file = config.is_file()
    except (OSError, ValueError, RuntimeError):
        raise JobFailed(
            "The configuration was not found in the workspace folder.",
            "Choose the basin from the list, or look if its folder was moved or renamed.",
        ) from None
    if not inside:
        raise JobFailed(
            "The configuration is outside the workspace folder.",
            "Put the real folder of the basin in the workspace. A link to another place is not "
            "followed.",
        )
    if not is_file:
        raise JobFailed("The configuration is not a file.")
    return config

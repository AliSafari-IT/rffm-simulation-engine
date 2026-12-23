"""The command ``rffm-runner``."""

import argparse
import logging
import signal
import sys
from pathlib import Path

from .api import Api, ApiRefused, ApiUnavailable
from .settings import DEFAULT_PATH, SettingsError, load_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rffm-runner",
        description="Runs the model on this computer when you start a run in RFFM.",
    )
    parser.add_argument("--settings", type=Path, default=DEFAULT_PATH, help="default: %(default)s")
    parser.add_argument("--once", action="store_true", help="carry out one waiting run, then stop")
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    try:
        import fcntl
    except ImportError:
        return _error("The runner works on Linux and macOS. On Windows, use WSL.")

    from .work import Runner, logger

    path = arguments.settings.expanduser()
    try:
        settings = load_settings(path)
    except SettingsError as problem:
        return _error(str(problem))

    # systemd stops a service with SIGTERM. Handled like Ctrl+C, so the model is stopped too.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with path.open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return _error("A runner with these settings is already running.")
        api = Api(settings.api_url, settings.token)
        runner = Runner(settings, api, reload=lambda: load_settings(path))
        logger.info("The runner asks %s for runs. Stop with Ctrl+C.", settings.api_url)
        try:
            if arguments.once:
                if not runner.run_next():
                    logger.info("No run is waiting.")
            else:
                runner.run_forever()
        except (ApiUnavailable, ApiRefused) as problem:
            return _error(str(problem))
        except KeyboardInterrupt:
            logger.info("Stopped.")
    return 0


def _error(message: str) -> int:
    print(f"rffm-runner: error: {message}", file=sys.stderr)
    return 1

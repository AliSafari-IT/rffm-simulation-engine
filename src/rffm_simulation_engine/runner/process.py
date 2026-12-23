"""Run a program, keep its last log lines, and stop it with everything it started."""

import os
import signal
import subprocess
import threading
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

LOG_LINES = 50
LINE_LENGTH = 1000
STOP_SECONDS = 10


def run_program(
    arguments: Sequence[str],
    folder: Path,
    log: deque[str],
    on_wait: Callable[[], None],
    wait_seconds: float,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Run the program and return its exit code. ``environment`` adds to the runner's own.

    ``on_wait`` is called every ``wait_seconds``. When it raises, or the runner itself is
    stopped, the program and all processes it started are stopped too.
    """
    # A list of arguments and no shell: nothing in them is ever read as a command. The new
    # session puts the program and its children in one group, which can be stopped as a whole.
    process = subprocess.Popen(
        list(arguments),
        cwd=folder,
        env=os.environ | (environment or {}),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    reader = threading.Thread(target=_read_lines, args=(process, log), daemon=True)
    reader.start()
    try:
        while True:
            try:
                code = process.wait(timeout=wait_seconds)
                break
            except subprocess.TimeoutExpired:
                on_wait()
    except BaseException:
        _stop_group(process)
        raise
    # A child that outlived the program could hold the pipe open, so do not wait for ever.
    reader.join(timeout=5)
    return code


def _read_lines(process: subprocess.Popen, log: deque[str]) -> None:
    with process.stdout as stream:
        while line := stream.readline(LINE_LENGTH):
            if text := line.decode("utf-8", "replace").rstrip():
                log.append(text)


def _stop_group(process: subprocess.Popen) -> None:
    _signal_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=STOP_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    # Also when the program itself has ended: a child may have ignored the first signal.
    _signal_group(process, signal.SIGKILL)
    process.wait()


def _signal_group(process: subprocess.Popen, number: signal.Signals) -> None:
    try:
        os.killpg(process.pid, number)
    except (ProcessLookupError, PermissionError):
        pass  # nothing is left in the group (macOS answers with a permission error)

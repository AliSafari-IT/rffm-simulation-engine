import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from rffm_simulation_engine.runner.settings import Settings

TOKEN = "rffm_" + "t" * 40

# Stands in for rffm-wetspa. The configuration tells it how to behave.
FAKE_MODEL = """#!/usr/bin/env python3
import json, os, subprocess, sys, time
from pathlib import Path
step, config = sys.argv[1], Path(sys.argv[2])
if sys.argv[2] == "--help":
    if step == "inspect" and Path(__file__).with_name("old").exists():
        sys.exit(2)
    print("usage:")
    if not Path(__file__).with_name("old").exists():
        print("--no-validation --progress --progress-monthly --stop-file")
    sys.exit(0)
if step == "list-basins":
    Path(sys.argv[4]).write_text(Path(__file__).with_name("list.json").read_text())
    sys.exit(0)
if step == "bundle-calibration":
    config = config.parent.parent / "config.json"
plan = json.loads(config.read_text())
with open(config.parent / "calls.txt", "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
print(f"{step} {config}", flush=True)
if "--progress" in sys.argv and "progress" in plan:
    Path(sys.argv[sys.argv.index("--progress") + 1]).write_text(plan["progress"])
if step in ("run", "calibrate-basin"):
    if plan.get("child"):
        # The child ignores the polite signal, like a program that hangs.
        code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        child = subprocess.Popen([sys.executable, "-c", code])
        (config.parent / "pids.txt").write_text(f"{os.getpid()} {child.pid}")
    if plan.get("until_stopped"):
        stop = Path(sys.argv[sys.argv.index("--stop-file") + 1])
        while not stop.exists():
            time.sleep(0.05)
    time.sleep(plan.get("seconds", 0))
    if plan.get("killed"):
        os.kill(os.getpid(), 9)
    if "failure" in plan:
        Path(os.environ["RFFM_FAILURE_FILE"]).write_text(plan["failure"])
        sys.exit(1)
    if plan.get("fail"):
        print("rffm-wetspa: error: bad soil class in /srv/private/soil.asc", file=sys.stderr)
        sys.exit(2)
elif step == "inspect":
    monthly = {"flow_m3s": [1.25]} if "--monthly" in sys.argv or plan.get("leaks") else None
    problem = {"message": f"Cannot read {config.parent}/P.txt", "start": None}
    results = {"format": "rffm-inspection", "schema": 1, "fingerprint": "a" * 64}
    results |= {"findings": [problem], "monthly": monthly}
    Path(sys.argv[sys.argv.index("-o") + 1]).write_text(json.dumps(results))
elif not plan.get("no_results"):
    kind = "rffm-results" if step == "bundle" else "rffm-calibration"
    results = {"format": kind, "schema": 1, "observed": "--include-observed" in sys.argv}
    if results["observed"] and "padding" in plan:
        results["padding"] = "x" * plan["padding"]
    Path(sys.argv[sys.argv.index("-o") + 1]).write_text(json.dumps(results))
"""


# Stands in for rffm-maps.
FAKE_MAPS = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
if sys.argv[1] == "list-projects":
    print(Path(__file__).with_name("projects.json").read_text())
    sys.exit(0)
project, step = Path(sys.argv[2]), sys.argv[3]
value = lambda name: Path(sys.argv[sys.argv.index(name) + 1])
choices = json.loads(value("--choices").read_text())
(project.parent / "step.json").write_text(json.dumps([sys.argv[1:4], choices, sys.argv[10:]]))
print("working", flush=True)
if step == "fill":
    value("--failure").write_text(json.dumps({"error": f"no file {project.parent}/dem.asc"}))
    sys.exit(1)
if step == "slope":
    sys.exit(3)
note = f"written to {project}"
preview = {"name": "flowdir", "data": "/ab/cd/ef"}
result = {"format": "rffm-map-step", "schema": 1, "note": note, "previews": [preview]}
value("-o").write_text(json.dumps(result))
"""


class FakeApi:
    """Answers like rffm-backend-api, and can be told to misbehave."""

    def __init__(self) -> None:
        self.jobs: list[dict] = []
        self.scores: list[list] = []
        self.removed: list[str] = []
        self.stop_after: int | None = None
        self.tokens: set[str | None] = set()
        self.received: list[tuple[str, dict]] = []
        # What a request for an uploaded file gets, one after the other.
        self.files: dict[str, list[tuple[int, bytes]]] = {}
        self.answers: dict[str, list[tuple[int, dict | None]]] = {}
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                message = self.path.rsplit("/", 1)[1]
                api.received.append((message, body))
                api.tokens.add(self.headers["Authorization"])
                if api.answers.get(message):
                    status, answer = api.answers[message].pop(0)
                elif message == "next" and api.jobs:
                    status, answer = 200, api.jobs.pop(0)
                elif message == "heartbeat":
                    if new := body.get("scores"):
                        assert new["first"] == len(api.scores)
                        api.scores += new["values"]
                    stop = api.stop_after is not None and len(api.scores) >= api.stop_after
                    answer = {"cancelled": False, "stop": stop, "scores": len(api.scores)}
                    status = 200
                else:
                    status, answer = 204, None
                content = b"" if answer is None else json.dumps(answer).encode()
                self.send_response(status)
                if status != 204:
                    self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            do_PUT = do_POST

            def do_GET(self) -> None:
                status, content = api.files[self.path.rsplit("/", 1)[1]].pop(0)
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def do_DELETE(self) -> None:
                api.removed.append(self.path)
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def add_job(
        self, config_path: str, job_type: str = "run_package", options: object = None
    ) -> None:
        job = {"id": "job", "attempt_id": "attempt", "type": job_type, "config_path": config_path}
        self.jobs.append(job | {"options": options})

    def of(self, message: str) -> list[dict]:
        return [body for name, body in self.received if name == message]


@pytest.fixture
def api() -> Iterator[FakeApi]:
    fake = FakeApi()
    thread = threading.Thread(target=fake.server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def model(tmp_path: Path) -> Path:
    path = tmp_path / "fake-wetspa"
    path.write_text(FAKE_MODEL)
    path.chmod(0o755)
    return path


@pytest.fixture
def maps(tmp_path: Path) -> Path:
    path = tmp_path / "fake-maps"
    path.write_text(FAKE_MAPS)
    path.chmod(0o755)
    return path


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "my models"
    (folder / "basin").mkdir(parents=True)
    return folder.resolve()


@pytest.fixture
def settings(workspace: Path, model: Path, api: FakeApi) -> Settings:
    return Settings(workspace=workspace, token=TOKEN, api_url=api.url, model_command=str(model))

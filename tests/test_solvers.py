import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from rffm_simulation_engine.solvers import (
    ErrorCode,
    OutputFile,
    Progress,
    RunConfig,
    RunError,
    RunOutputs,
    RunState,
    RunStatus,
    SolverAdapter,
    SolverError,
    execute,
    inside,
)

ROOT = Path(__file__).parent.parent
EXAMPLES = sorted((ROOT / "examples/run-configs").glob("*.json"))
SCHEMA = ROOT / "docs/run-config.schema.json"

# A model of one line: every hour a tenth of the water in the reservoir flows out.
MODEL = """
import sys, time
storage, hours, wait = float(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
if storage < 0:
    sys.exit("negative storage")
time.sleep(wait)
with open("q.csv", "w") as file:
    for hour in range(hours):
        file.write(f"{hour},{storage * 0.1}\\n")
        storage *= 0.9
"""


class Reservoir(SolverAdapter):
    """The smallest complete adapter, with a real program behind it."""

    solver = "reservoir"
    process = None
    cancelled = False

    def prepare(self):
        if self.config.boundaries:
            raise SolverError(ErrorCode.UNSUPPORTED, "The reservoir takes no boundaries.")
        self.storage = inside(self.workspace, self.config.domain.path).read_text()
        (self.folder / "model.py").write_text(MODEL)

    def run(self):
        hours = (self.config.time.end - self.config.time.start).total_seconds() / 3600
        wait = self.config.options.get("wait", 0)
        command = [sys.executable, "model.py", self.storage, str(int(hours)), str(wait)]
        self.process = subprocess.Popen(command, cwd=self.folder, stderr=subprocess.DEVNULL)

    def status(self):
        if self.cancelled:
            return RunStatus(state="cancelled")
        code = self.process.poll()
        if code is None:
            return RunStatus(state="running", progress=Progress(step="run", done=0, total=1))
        if code:
            error = RunError(code="solver_failed", what="The reservoir stopped.", todo="Fill it.")
            return RunStatus(state="failed", error=error)
        return RunStatus(state="succeeded")

    def cancel(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
            self.cancelled = True

    def collect_outputs(self):
        file = OutputFile(name="discharge", type="series", path="q.csv", media_type="text/csv")
        return RunOutputs(files=[file])

    def pack_results(self, file, observed):
        flow = (self.folder / "q.csv").read_text().split()
        results = {"format": "rffm-results", "schema": 1, "flow": flow, "observed": observed}
        file.write_text(json.dumps(results))


def config(**changes) -> RunConfig:
    data = {
        "solver": "reservoir",
        "title": "Test",
        "domain": {"path": "basin/storage.txt"},
        "time": {"start": "2022-05-01T00:00", "end": "2022-05-01T05:00"},
    }
    return RunConfig.model_validate(data | changes)


@pytest.fixture
def places(tmp_path: Path) -> tuple[Path, Path]:
    workspace, folder = tmp_path / "workspace", tmp_path / "run"
    (workspace / "basin").mkdir(parents=True)
    (workspace / "basin/storage.txt").write_text("100")
    folder.mkdir()
    return workspace, folder


def test_a_run_from_start_to_end(places) -> None:
    states = []
    outputs = execute(Reservoir(config(), *places), lambda s: states.append(s.state), every=0.02)
    assert states[-1] == "succeeded"
    lines = (places[1] / outputs.files[0].path).read_text().splitlines()
    assert len(lines) == 5 and lines[0] == "0,10.0"


def test_a_failed_run_tells_why(places) -> None:
    (places[0] / "basin/storage.txt").write_text("-1")
    with pytest.raises(SolverError, match="The reservoir stopped.\n\nFill it.") as problem:
        execute(Reservoir(config(), *places), every=0.02)
    assert problem.value.error.code is ErrorCode.SOLVER_FAILED


def test_the_model_stops_when_the_caller_does(places) -> None:
    adapter = Reservoir(config(options={"wait": 60}), *places)

    def cancelled(status: RunStatus) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        execute(adapter, cancelled)
    assert adapter.process.poll() is not None
    assert adapter.status().state is RunState.CANCELLED


def test_a_run_that_was_cancelled_has_no_outputs(places) -> None:
    adapter = Reservoir(config(options={"wait": 60}), *places)
    with pytest.raises(SolverError, match="ended as cancelled"):
        execute(adapter, sleep=lambda seconds: adapter.cancel())


def test_problems_before_the_start(places) -> None:
    with pytest.raises(SolverError) as problem:
        Reservoir(config(solver="wetspa"), *places)
    assert problem.value.error.code is ErrorCode.INVALID_CONFIG
    with pytest.raises(SolverError) as problem:
        execute(Reservoir(config(domain={"path": "basin/none.txt"}), *places))
    assert problem.value.error.code is ErrorCode.INPUT_MISSING


def test_a_link_cannot_lead_out_of_the_workspace(places) -> None:
    workspace, folder = places
    (workspace / "out").symlink_to(folder)
    with pytest.raises(SolverError, match="outside the workspace"):
        inside(workspace, "out")


@pytest.mark.parametrize("file", EXAMPLES, ids=lambda file: file.stem)
def test_examples(file: Path) -> None:
    run = RunConfig.model_validate_json(file.read_text())
    assert run.solver == file.stem
    assert RunConfig.model_validate_json(run.to_json()) == run


def test_the_published_schema_is_up_to_date() -> None:
    """To write it again: python tests/test_solvers.py"""
    assert json.loads(SCHEMA.read_text()) == RunConfig.model_json_schema()


LEVEL = {"type": "water_level", "name": "sea", "at": "mouth"}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"domain": {"path": "../secret"}}, "must not contain"),
        ({"domain": {"path": "/etc/passwd"}}, "must be relative"),
        ({"domain": {"path": "basin", "crs": "32615"}}, "pattern"),
        ({"inputs": {"precip_file": "C:/rain.txt"}}, "forward slashes"),
        ({"time": {"start": "2022-05-02T00:00", "end": "2022-05-01T00:00"}}, "after the start"),
        ({"time": {"start": "2022-05-01T00:00Z", "end": "2022-05-02T00:00Z"}}, "time zone"),
        ({"boundaries": [LEVEL]}, "either value or path"),
        ({"boundaries": [LEVEL | {"value": 1, "path": "a.csv"}]}, "either value or path"),
        ({"boundaries": [LEVEL | {"value": 1}] * 2}, "same name"),
        ({"schema": 2}, "Input should be 1"),
        ({"workers": 4}, "Extra inputs"),
        (
            {
                "outputs": [
                    {
                        "type": "map",
                        "variable": "runoff",
                        "statistic": "sum",
                        "window": {"start": "2022-04-01T00:00", "end": "2022-05-01T02:00"},
                    }
                ]
            },
            "inside the time",
        ),
    ],
)
def test_refused_configs(changes: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        config(**changes)


def test_states() -> None:
    assert [state for state in RunState if state.ended] == ["succeeded", "failed", "cancelled"]
    assert RunState.RUNNING.can_become(RunState.QUEUED)
    assert not RunState.SUCCEEDED.can_become(RunState.RUNNING)


def test_only_a_failed_run_has_an_error() -> None:
    with pytest.raises(ValidationError):
        RunStatus(state="failed")
    with pytest.raises(ValidationError):
        RunStatus(state="running", error=RunError(code="internal", what="No."))


def test_a_long_error_fits_in_the_api() -> None:
    error = SolverError(ErrorCode.INTERNAL, "a" * 5000, "b" * 5000).error
    assert len(error.text) == 2000
    assert SolverError(ErrorCode.INTERNAL, " ").error.what


if __name__ == "__main__":
    SCHEMA.write_text(json.dumps(RunConfig.model_json_schema(), indent=2) + "\n")

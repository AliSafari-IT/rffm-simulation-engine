"""Right and wrong run configs, and which check refuses each wrong one.

``docs/run-config-cases.json`` is shared: rffm-backend-api has its own copy of ``RunConfig``, and
tests it with the same cases. The JSON Schema cannot hold every rule, so comparing schemas alone
does not show that the two agree.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from rffm_simulation_engine.solvers import MODELS, RunConfig, SolverError, adapter_for

ROOT = Path(__file__).parent.parent
CASES = json.loads((ROOT / "docs/run-config-cases.json").read_text())["cases"]
SCHEMA = Draft202012Validator(json.loads((ROOT / "docs/run-config.schema.json").read_text()))
# The order in which the checks are made.
CHECKS = ("json_schema", "run_config", "registry", "options_schema", "adapter")


def merged(target: Any, change: Any) -> Any:
    """JSON merge patch (RFC 7396): null removes a key."""
    if not isinstance(change, dict):
        return change
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in change.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merged(result.get(key), value)
    return result


def refused_by(data: dict, workspace: Path, folder: Path) -> tuple[str | None, str | None]:
    """The first check that refuses the config, and the error code when it has one."""
    if not SCHEMA.is_valid(data):
        with pytest.raises(ValidationError):  # RunConfig refuses all that its schema refuses
            RunConfig.model_validate(data)
        return "json_schema", None
    try:
        config = RunConfig.model_validate(data)
    except ValidationError:
        return "run_config", None
    if config.solver not in MODELS:
        with pytest.raises(SolverError) as problem:
            adapter_for(config)
        return "registry", problem.value.error.code
    allowed = Draft202012Validator(MODELS[config.solver].info.options_schema)
    try:
        adapter_for(config)(config, workspace, folder).prepare()
        code = None
    except SolverError as problem:
        code = problem.error.code
    if not allowed.is_valid(config.model_dump(mode="json")["options"]):
        return "options_schema", code
    # The workspace is empty, so a right config goes as far as its first file.
    return (None, None) if code == "input_missing" else ("adapter", code)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_a_case(case: dict, tmp_path: Path) -> None:
    pytest.importorskip("netCDF4", reason="the adapter of SFINCS needs the extra sfincs")
    example = json.loads((ROOT / f"examples/run-configs/{case['example']}.json").read_text())
    workspace, folder = tmp_path / "workspace", tmp_path / "run"
    workspace.mkdir()
    folder.mkdir()
    found = refused_by(merged(example, case["change"]), workspace, folder)
    assert found == (case["refused_by"], case.get("code"))


def test_the_cases_cover_every_check() -> None:
    assert {case["refused_by"] for case in CASES} == {None, *CHECKS}
    names = [case["name"] for case in CASES]
    assert len(set(names)) == len(names)

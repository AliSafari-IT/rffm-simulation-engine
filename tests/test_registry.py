import json
from pathlib import Path

import pytest

from rffm_simulation_engine.solvers import MODELS, RunConfig, SolverError, adapter_for, catalogue
from rffm_simulation_engine.solvers.wetspa import OWN_OPTIONS

ROOT = Path(__file__).parent.parent
LIST = ROOT / "docs/models.json"
WETSPA = ROOT / "src/rffm_simulation_engine/solvers/wetspa.schema.json"


def run_config(solver: str) -> RunConfig:
    return RunConfig(solver=solver, title="Test", domain={"path": "basin/wetspa.json"})


def test_wetspa_is_the_first_model() -> None:
    info = next(iter(MODELS.values())).info
    assert (info.id, info.name, info.type) == ("wetspa", "WetSpa", "hydrological")
    assert info.config_schema["properties"]["routing"]["default"] == "river"


@pytest.mark.parametrize("model", MODELS.values(), ids=MODELS)
def test_each_model_fits_its_adapter(model) -> None:
    info = model.info
    assert adapter_for(run_config(info.id)) is model.adapter
    assert model.adapter.solver == info.id


def test_the_schemas_of_wetspa_belong_together() -> None:
    info = MODELS["wetspa"].info
    settings = info.config_schema["properties"]
    parameters = info.config_schema["$defs"]["Parameters"]["properties"]
    options = info.options_schema["properties"]
    # The adapter carries these out, so WetSpa itself has no settings for them.
    assert set(options) - set(settings) == OWN_OPTIONS
    assert set(info.experimental) <= set(settings) | set(parameters)


def test_an_unknown_model_is_refused() -> None:
    with pytest.raises(SolverError, match='no model "other"') as problem:
        adapter_for(run_config("other"))
    assert problem.value.error.code == "unsupported"


def test_the_published_list_is_up_to_date() -> None:
    """To write it again: python tests/test_registry.py"""
    assert json.loads(LIST.read_text()) == catalogue()


def test_wetspa_is_described_as_it_is() -> None:
    """Needs the package rffm-wetspa. To copy its schema again: python tests/test_registry.py"""
    rffm_wetspa = pytest.importorskip("rffm_wetspa")
    info = MODELS["wetspa"].info
    assert info.version == rffm_wetspa.__version__
    assert info.config_schema == rffm_wetspa.WetSpaConfig.model_json_schema()


def write(file: Path, data: dict) -> None:
    file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    import subprocess
    import sys

    if "list" in sys.argv:
        write(LIST, catalogue())
    else:
        from rffm_wetspa import WetSpaConfig

        write(WETSPA, WetSpaConfig.model_json_schema())
        # The list is made in a new process, which reads the schema that was just written.
        subprocess.run([sys.executable, __file__, "list"], check=True)

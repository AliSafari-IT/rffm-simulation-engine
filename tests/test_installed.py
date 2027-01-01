import sys
from pathlib import Path

import pytest

from rffm_simulation_engine.runner.installed import OWN_MODEL, wetspa_id

CODE = "rffm_wetspa/cli.py,sha256=aaa,10\n"
MODEL = "rffm_wetspa/bin/wetspa,sha256=bbb,20\n"


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(OWN_MODEL, raising=False)
    command = tmp_path / "bin/rffm-wetspa"
    folder = tmp_path / "lib/python3.12/site-packages/rffm_wetspa-2.0.0.dist-info"
    folder.mkdir(parents=True)

    def write(record: str) -> str | None:
        (folder / "RECORD").write_text(record)
        return wetspa_id(str(command))

    return write


def test_the_id_follows_the_files_and_not_what_pip_adds(install) -> None:
    first = install(CODE + MODEL)
    # Also the id that rffm-backend-api must make of this package: its tests hold the same one.
    assert first == "ace2158843765c310666069381dc40b838fd2af6bf0517ed2b5b2a0673b3fb25"
    added = "../../../bin/rffm-wetspa,sha256=ccc,5\nrffm_wetspa/__pycache__/cli.pyc,,\n"
    assert install(MODEL + added + CODE) == first
    assert install(CODE + MODEL.replace("bbb", "ddd")) not in (first, None)


def test_what_an_older_python_left_behind_does_not_count(
    install, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = install(CODE + MODEL)
    now = f"python{sys.version_info.major}.{sys.version_info.minor}"
    folder = tmp_path / "lib" / now / "site-packages/rffm_wetspa-2.0.0.dist-info"
    (tmp_path / "lib/python3.12").rename(tmp_path / "lib/python3.1")
    folder.mkdir(parents=True)
    (folder / "RECORD").write_text(CODE + MODEL.replace("bbb", "ddd"))
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert wetspa_id(str(tmp_path / "bin/rffm-wetspa")) not in (left, None)


def test_a_model_of_ones_own_has_no_id(install, monkeypatch: pytest.MonkeyPatch) -> None:
    assert install(CODE) is None
    assert wetspa_id("/no/such/bin/rffm-wetspa") is None
    monkeypatch.setenv(OWN_MODEL, "/home/me/wetspa")
    assert install(CODE + MODEL) is None

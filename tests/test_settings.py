import fcntl
from pathlib import Path

import pytest

from rffm_simulation_engine.runner.cli import main
from rffm_simulation_engine.runner.privacy import PathRemover
from rffm_simulation_engine.runner.settings import SettingsError, load_settings


def write(tmp_path: Path, model: Path, workspace: Path, extra: str = "") -> Path:
    path = tmp_path / "runner.toml"
    path.write_text(f'workspace = "{workspace}"\nmodel_command = "{model}"\n{extra}')
    return path


def test_defaults(tmp_path: Path, model: Path, workspace: Path) -> None:
    settings = load_settings(write(tmp_path, model, workspace))
    assert settings.workspace == workspace
    assert settings.api_url == "http://127.0.0.1:8000"
    assert settings.include_observed is False
    assert settings.name


def test_the_example_file_has_only_known_settings() -> None:
    example = Path(__file__).parents[1] / "packaging" / "runner.example.toml"
    with pytest.raises(SettingsError, match="does not exist"):  # the example's workspace
        load_settings(example)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ('api_url = "https://rffm.cloud"', "must look like"),
        ('api_url = "http://rffm.cloud"', "on this computer"),
        ('api_url = "http://127.0.0.1.example.com"', "on this computer"),
        ('api_url = "http://localhost@example.com"', "on this computer"),
        ('api_url = "nonsense"', "must look like"),
        ('include_observed = "no"', "true or false"),
        ("name = 5", "must be text"),
        ('workspce = "/tmp"', "Unknown setting"),
        ("name =", "Cannot read"),
    ],
)
def test_wrong_settings_are_explained(
    tmp_path: Path, model: Path, workspace: Path, extra: str, message: str
) -> None:
    with pytest.raises(SettingsError, match=message):
        load_settings(write(tmp_path, model, workspace, extra))


def test_missing_files_are_explained(tmp_path: Path, model: Path, workspace: Path) -> None:
    with pytest.raises(SettingsError, match="no settings file"):
        load_settings(tmp_path / "none.toml")
    with pytest.raises(SettingsError, match="does not exist"):
        load_settings(write(tmp_path, model, tmp_path / "none"))
    with pytest.raises(SettingsError, match="model program"):
        load_settings(write(tmp_path, tmp_path / "none", workspace))


def test_command(
    tmp_path: Path, model: Path, workspace: Path, api, capsys: pytest.CaptureFixture
) -> None:
    assert main(["--settings", str(tmp_path / "none.toml")]) == 1
    assert "no settings file" in capsys.readouterr().err

    path = write(tmp_path, model, workspace, f'api_url = "{api.url}"')
    (workspace / "config.json").write_text("{}")
    api.add_job("config.json")
    assert main(["--settings", str(path), "--once"]) == 0
    assert len(api.of("results")) == 1

    with path.open() as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        assert main(["--settings", str(path), "--once"]) == 1
    assert "already running" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("reading /data/my models/basin/P.txt", "reading basin/P.txt"),
        ("wrote /data/my models", "wrote (folder)"),
        ("error in '/srv/secret/soil.asc': bad", "error in 'soil.asc': bad"),
        ("[Errno 2] No such file: /opt/x/y.nml", "[Errno 2] No such file: y.nml"),
        ("/tmp/run-1/results.json", "results.json"),
        ("see https://rffm.cloud/a/b", "see https://rffm.cloud/a/b"),
        ("rain 3/4 mm/day on 2001/10/01", "rain 3/4 mm/day on 2001/10/01"),
    ],
)
def test_local_paths_are_removed(text: str, expected: str) -> None:
    clean = PathRemover(Path("/data/my models"), [Path("/tmp/run-1")])
    assert clean(text) == expected


def test_the_home_folder_is_removed() -> None:
    clean = PathRemover(Path("/data"))
    assert clean(f"{Path.home()}/private/basin.asc") == "private/basin.asc"

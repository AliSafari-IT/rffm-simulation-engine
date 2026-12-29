import fcntl
import http.client
from pathlib import Path

import pytest
from conftest import TOKEN

from rffm_simulation_engine.runner.api import Api
from rffm_simulation_engine.runner.cli import main
from rffm_simulation_engine.runner.privacy import PathRemover
from rffm_simulation_engine.runner.settings import SettingsError, load_settings


def write(tmp_path: Path, model: Path, workspace: Path, extra: str = "") -> Path:
    path = tmp_path / "runner.toml"
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    token.chmod(0o600)
    path.write_text(f'workspace = "{workspace}"\nmodel_command = "{model}"\n{extra}')
    return path


def test_defaults(tmp_path: Path, model: Path, workspace: Path) -> None:
    settings = load_settings(write(tmp_path, model, workspace))
    assert settings.workspace == workspace
    assert settings.api_url == "http://localhost:8000"
    assert settings.include_observed is True
    assert settings.private_basins == ()
    assert settings.share_monthly_values is False
    assert settings.workers == 1
    assert settings.token == TOKEN
    assert TOKEN not in repr(settings)


def test_private_basins(tmp_path: Path, model: Path, workspace: Path) -> None:
    (workspace / "other").mkdir()
    settings = load_settings(write(tmp_path, model, workspace, 'private_basins = ["basin"]'))
    assert settings.is_private(workspace / "basin" / "calibrations" / "1" / "calibrated.json")
    assert not settings.is_private(workspace / "other" / "config.json")
    (workspace / "link").symlink_to(workspace / "basin")
    assert settings.is_private(workspace / "link" / "config.json")


def test_the_example_file_has_only_known_settings() -> None:
    example = Path(__file__).parents[1] / "packaging" / "runner.example.toml"
    with pytest.raises(SettingsError, match="does not exist"):  # the example's workspace
        load_settings(example)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ('api_url = "http://rffm.cloud"', "must start with https"),
        ('api_url = "https://rffm.cloud/api"', "must look like"),
        ('api_url = "http://127.0.0.1.example.com"', "must start with https"),
        ('api_url = "http://localhost@example.com"', "must look like"),
        ('api_url = "nonsense"', "must look like"),
        ('include_observed = "no"', "true or false"),
        ('private_basins = "basin"', "a list of folders"),
        ("private_basins = [1]", "a list of folders"),
        ('private_basins = ["basn"]', '"basn", which is not in the workspace'),
        ('private_basins = [""]', "not in the workspace"),
        ('private_basins = [".."]', "not in the workspace"),
        ("share_monthly_values = 1", "true or false"),
        ("api_url = 5", "must be text"),
        ('sfincs_command = "no-such-program"', "Cannot find the program of SFINCS"),
        ('workers = "4"', "a whole number"),
        ("workers = true", "a whole number"),
        ("workers = 0", "from 1 to"),
        ('token = "secret"', "Unknown setting"),
        ('token_file = "token"', "full path"),
        ('workspce = "/tmp"', "Unknown setting"),
        ("api_url =", "Cannot read"),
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


def test_the_token_file_is_checked(tmp_path: Path, model: Path, workspace: Path) -> None:
    path = write(tmp_path, model, workspace)
    token = tmp_path / "token"
    token.chmod(0o644)
    with pytest.raises(SettingsError, match="chmod 600"):
        load_settings(path)
    token.chmod(0o600)
    token.write_text("two words\n")
    with pytest.raises(SettingsError, match="does not hold a token"):
        load_settings(path)
    token.unlink()
    with pytest.raises(SettingsError, match="Link this computer"):
        load_settings(path)


def test_an_online_api_uses_https(tmp_path: Path, model: Path, workspace: Path) -> None:
    settings = load_settings(write(tmp_path, model, workspace, 'api_url = "https://rffm.cloud/"'))
    assert settings.api_url == "https://rffm.cloud"
    api = Api(settings.api_url, settings.token)
    assert (api._connection, api._port) == (http.client.HTTPSConnection, 443)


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

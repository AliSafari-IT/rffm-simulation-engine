"""Settings of the runner, from a TOML file that only this computer's owner can change."""

import platform
import shutil
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_PATH = Path("~/.config/rffm/runner.toml")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class SettingsError(Exception):
    """A problem with the settings, worded for the person who wrote the file."""


@dataclass(frozen=True)
class Settings:
    workspace: Path
    api_url: str = "http://127.0.0.1:8000"
    # Shown in the job list, so that a modeler sees which computer runs the model.
    name: str = ""
    # The model's command line program: a name on PATH, or a full path.
    model_command: str = "rffm-wetspa"
    # Off by default: the results then hold the scores but not the observed discharge itself.
    include_observed: bool = False


def load_settings(path: Path) -> Settings:
    path = path.expanduser()
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise SettingsError(f"There is no settings file {path}. See the README.") from None
    except (OSError, ValueError) as error:
        raise SettingsError(f"Cannot read {path}: {error}") from None

    types = {field.name: field.type for field in fields(Settings)}
    for key, value in data.items():
        if key not in types:
            raise SettingsError(f'Unknown setting "{key}". Known: {", ".join(types)}.')
        if type(value) is not (bool if types[key] is bool else str):
            raise SettingsError(
                f'"{key}" must be {"true or false" if types[key] is bool else "text"}.'
            )
    if not data.get("workspace"):
        raise SettingsError('"workspace" is missing: the folder that holds your model setups.')

    workspace = Path(data.pop("workspace")).expanduser()
    if not workspace.is_absolute():
        raise SettingsError('"workspace" must be a full path.')
    if not workspace.is_dir():
        raise SettingsError(f"The workspace folder {workspace} does not exist.")

    settings = Settings(workspace=workspace.resolve(), **data)
    _check_api_url(settings.api_url)
    command = shutil.which(Path(settings.model_command).expanduser())
    if command is None:
        raise SettingsError(f'Cannot find the model program "{settings.model_command}".')
    name = (settings.name or platform.node() or "runner")[:100]
    return Settings(
        workspace=settings.workspace,
        api_url=settings.api_url.rstrip("/"),
        name=name,
        model_command=str(Path(command).absolute()),
        include_observed=settings.include_observed,
    )


def _check_api_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        valid = parts.scheme == "http" and parts.hostname and parts.port != 0
    except ValueError:
        valid = False
    if not valid or parts.path.strip("/") or parts.query:
        raise SettingsError('"api_url" must look like http://127.0.0.1:8000.')
    if parts.hostname not in LOCAL_HOSTS:
        # The API has no sign-in yet (rffm-backend-api#9): anyone there could start runs here.
        raise SettingsError('"api_url" must be on this computer until the API has a sign-in.')

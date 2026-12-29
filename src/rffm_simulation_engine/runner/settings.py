"""Settings of the runner, from a TOML file that only this computer's owner can change."""

import re
import shutil
import stat
import sys
import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from urllib.parse import urlsplit

from ..flood import missing_packages

DEFAULT_PATH = Path("~/.config/rffm/runner.toml")
MAX_WORKERS = 64
MAPS_COMMAND = "rffm-maps"
DOCKER = "docker"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class SettingsError(Exception):
    """A problem with the settings, worded for the person who wrote the file."""


@dataclass(frozen=True)
class Settings:
    workspace: Path
    # Proves to the API whose computer this is. Read from the token file, never shown.
    token: str = field(repr=False)
    api_url: str = "http://localhost:8000"
    # The model's command line program: a name on PATH, or a full path.
    model_command: str = "rffm-wetspa"
    # The program that prepares the maps (rffm-data-pipeline). Empty: it is not installed, and
    # this computer gets no map steps.
    maps_command: str = ""
    # SFINCS, the flood model: "docker" for the image of Deltares, or the name or path of a program.
    # Empty: this computer runs no flood model. The owner decides, because SFINCS has a license of
    # its own.
    sfincs_command: str = ""
    # On by default: the results hold the observed discharge, to compare it with the simulation.
    # When off, they hold only the scores.
    include_observed: bool = True
    # Folders or settings files in the workspace whose measured flow and monthly values are never
    # sent, whatever the other settings say. Full paths, with links followed.
    private_basins: tuple[Path, ...] = ()
    # Off by default: an input check then sends no measured values. When on, it sends the monthly
    # rainfall, evaporation and flow for the charts.
    share_monthly_values: bool = False
    # On by default: the names and titles of the settings files in the workspace, so that the
    # modeler can choose one on the website. Never what is in the tables.
    share_basin_list: bool = True
    # Model runs at the same time during a calibration.
    workers: int = 1

    def is_private(self, config: Path) -> bool:
        """Whether the measured values of this settings file stay on this computer."""
        config = config.resolve()
        return any(config.is_relative_to(basin) for basin in self.private_basins)


def load_settings(path: Path) -> Settings:
    path = path.expanduser()
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise SettingsError(f"There is no settings file {path}. See the README.") from None
    except (OSError, ValueError) as error:
        raise SettingsError(f"Cannot read {path}: {error}") from None

    types = {f.name: f.type for f in fields(Settings) if f.name != "token"} | {"token_file": str}
    for key, value in data.items():
        if key not in types:
            raise SettingsError(f'Unknown setting "{key}". Known: {", ".join(types)}.')
        if key == "private_basins":
            if type(value) is not list or not all(type(item) is str for item in value):
                raise SettingsError('"private_basins" must be a list of folders: ["my-basin"].')
            continue
        kind = types[key] if types[key] in (bool, int) else str
        if type(value) is not kind:
            names = {bool: "true or false", int: "a whole number", str: "text"}
            raise SettingsError(f'"{key}" must be {names[kind]}.')
    if not 1 <= data.get("workers", 1) <= MAX_WORKERS:
        raise SettingsError(f'"workers" must be from 1 to {MAX_WORKERS}.')
    if not data.get("workspace"):
        raise SettingsError('"workspace" is missing: the folder that holds your model setups.')

    workspace = Path(data.pop("workspace")).expanduser()
    if not workspace.is_absolute():
        raise SettingsError('"workspace" must be a full path.')
    if not workspace.is_dir():
        raise SettingsError(f"The workspace folder {workspace} does not exist.")

    workspace = workspace.resolve()
    private = tuple(_private_basin(workspace, name) for name in data.pop("private_basins", []))

    token = _read_token(data.pop("token_file", None) or path.with_name("token"))
    settings = Settings(workspace=workspace, token=token, private_basins=private, **data)
    _check_api_url(settings.api_url)
    command = shutil.which(Path(settings.model_command).expanduser())
    if command is None:
        raise SettingsError(f'Cannot find the model program "{settings.model_command}".')
    maps = settings.maps_command or _beside_this_program(MAPS_COMMAND)
    maps_command = shutil.which(Path(maps).expanduser())
    if maps_command is None and settings.maps_command:
        raise SettingsError(f'Cannot find the map program "{settings.maps_command}".')
    return replace(
        settings,
        sfincs_command=_sfincs_command(settings.sfincs_command),
        maps_command=str(Path(maps_command).absolute()) if maps_command else "",
        api_url=settings.api_url.rstrip("/"),
        model_command=str(Path(command).absolute()),
    )


def _sfincs_command(name: str) -> str:
    if not name:
        return ""
    command = shutil.which(Path(name).expanduser())
    if command is None:
        raise SettingsError(f'Cannot find the program of SFINCS "{name}".')
    if missing := missing_packages():
        raise SettingsError(
            f'"sfincs_command" is set, but {", ".join(missing)} is missing. Install the runner '
            "with its part for SFINCS, as its README describes."
        )
    return DOCKER if name == DOCKER else str(Path(command).absolute())


def _private_basin(workspace: Path, name: str) -> Path:
    """An entry that names nothing is an error: a typing mistake would send private values."""
    try:
        path = (workspace / Path(name).expanduser()).resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        path = None
    if not name.strip() or path is None or not path.is_relative_to(workspace):
        raise SettingsError(f'"private_basins" names "{name}", which is not in the workspace.')
    return path


def _beside_this_program(name: str) -> str:
    """The program in the same Python environment, or else its name, to be found on PATH."""
    path = Path(sys.executable).with_name(name)
    return str(path) if path.exists() else name


def _read_token(file: str | Path) -> str:
    path = Path(file).expanduser()
    if not path.is_absolute():
        raise SettingsError('"token_file" must be a full path.')
    try:
        mode = path.stat().st_mode
        token = path.read_text().strip()
    except FileNotFoundError:
        raise SettingsError(
            f"There is no token file {path}. Link this computer in RFFM and save the token there."
        ) from None
    except (OSError, ValueError) as error:
        raise SettingsError(f"Cannot read {path}: {type(error).__name__}.") from None
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SettingsError(f"Other users of this computer can open {path}. Run: chmod 600 {path}")
    if not re.fullmatch(r"[\w-]{20,200}", token, re.ASCII):
        raise SettingsError(f"{path} does not hold a token.")
    return token


def _check_api_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        valid = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
    except ValueError:
        valid = False
    if not valid or parts.path.strip("/") or parts.query or parts.username is not None:
        raise SettingsError('"api_url" must look like https://rffm.cloud.')
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        # The token would cross the network where others can read it.
        raise SettingsError('"api_url" must start with https://, except on this computer.')

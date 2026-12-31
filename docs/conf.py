"""Sphinx configuration of the public documentation, built by Read the Docs.

The pages in ``_generated/`` are written at every build: from sections of the README, from
``solver-interface.md`` and the README of the pilot, and from the package. So every text is kept
in one place, and the site cannot go out of date.
"""

import argparse
import os
import re
from pathlib import Path
from unittest import mock

from pydantic import BaseModel

import rffm_simulation_engine
from rffm_simulation_engine.flood import cli as flood_cli
from rffm_simulation_engine.runner import cli as runner_cli
from rffm_simulation_engine.solvers import MODELS

DOCS = Path(__file__).parent
ROOT = DOCS.parent
OUT = DOCS / "_generated"
GITHUB = "https://github.com/AliSafari-IT/rffm-simulation-engine"

project = "RFFM simulation engine"
author = copyright = "Ali Safari"
release = version = rffm_simulation_engine.__version__

extensions = [
    "myst_parser",
    "sphinx.ext.autodoc",
    "sphinx.ext.viewcode",
    "sphinxcontrib.mermaid",
]
# These are written for GitHub. The site has copies with links that work here.
exclude_patterns = ["_build", "requirements.txt", "solver-interface.md", "adr"]
myst_heading_anchors = 3
myst_fence_as_directive = ["mermaid"]
autodoc_member_order = "bysource"

html_theme = "furo"
html_title = f"RFFM simulation engine {release}"
html_baseurl = os.environ.get("READTHEDOCS_CANONICAL_URL", "")
# No "view source" button: the pages in _generated/ do not exist on GitHub.
html_theme_options = {"top_of_page_buttons": []}

# Where a file of the repository, or a heading of the README, is on the site.
PAGES = {
    "README.md#flood-maps": "runner.md#flood-maps",
    "README.md#from-wetspa-to-a-flood-model": "flood-models.md",
    "docs/adr/0001-flood-solvers.md": "flood-solvers.md",
    "docs/solver-interface.md": "solver-interface.md",
    "pilots/illinois-watts/README.md": "pilot.md",
}


def with_links(text: str, source: str) -> str:
    """``text`` of the file ``source``, with its relative links made to work on the site."""
    folder = (ROOT / source).parent

    def link(match: re.Match) -> str:
        target = match[1]
        if re.match(r"[a-z]+:", target):
            return match[0]
        path, _, heading = target.partition("#")
        file = (folder / path).resolve().relative_to(ROOT).as_posix() if path else source
        anchor = f"#{heading}" if heading else ""
        if page := PAGES.get(file + anchor):
            return f"]({page})"
        if page := PAGES.get(file):
            return f"]({page}{anchor})"
        if not (ROOT / file).exists():
            raise ValueError(f"{source} links to {target}, which does not exist")
        return f"]({GITHUB}/blob/main/{file}{anchor})"

    return re.sub(r"\]\(([^)\s]+)\)", link, text)


def file_page(path: str) -> str:
    return with_links((ROOT / path).read_text(encoding="utf-8"), path)


def readme_section(title: str) -> str:
    """One ``##`` section of the README as a page of its own, its headings one level up."""
    lines, fenced, found = [], False, False
    for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            found = line == f"## {title}"
        if found:
            lines.append(line[1:] if not fenced and line.startswith("##") else line)
    if not lines:
        raise ValueError(f"README.md has no section {title!r}")
    return with_links("\n".join(lines) + "\n", "README.md")


def _parser(main) -> argparse.ArgumentParser:
    """The parser that a command builds, caught just before it reads the arguments."""

    class Caught(Exception):
        pass

    def catch(self, *args, **kwargs):
        raise Caught(self)

    with mock.patch.object(argparse.ArgumentParser, "parse_args", catch):
        try:
            main([])
        except Caught as caught:
            return caught.args[0]
    raise RuntimeError("the command did not parse any arguments")


def commands_page() -> str:
    os.environ["COLUMNS"] = "90"  # the width argparse wraps its help to
    os.environ["NO_COLOR"] = "1"
    lines = ["# Commands", "", "What the programs print with `--help`."]

    def add(level: str, parser: argparse.ArgumentParser) -> None:
        text = parser.format_help().rstrip().replace(str(Path.home()), "~")
        lines.extend(["", f"{level} {parser.prog}", "", "```text", text, "```"])
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for step in action.choices.values():
                    add(level + "#", step)

    add("##", _parser(runner_cli.main))
    add("##", _parser(flood_cli.main))
    return "\n".join(lines) + "\n"


def models_table() -> str:
    lines = ["| Model | Id | Type | Version | What it does |", "|---|---|---|---|---|"]
    for model in MODELS.values():
        info = model.info
        lines.append(
            f"| {info.name} | `{info.id}` | {info.type} | {info.version} | {info.description} |"
        )
    return "\n".join(lines) + "\n"


OUT.mkdir(exist_ok=True)
for _name, _text in {
    "runner.md": readme_section("The runner"),
    "flood-models.md": readme_section("From WetSpa to a flood model"),
    "solver-interface.md": file_page("docs/solver-interface.md"),
    "flood-solvers.md": file_page("docs/adr/0001-flood-solvers.md"),
    "pilot.md": file_page("pilots/illinois-watts/README.md"),
    "commands.md": commands_page(),
    "models.inc": models_table(),
}.items():
    (OUT / _name).write_text(_text, encoding="utf-8")


def _signature(app, what, name, obj, options, signature, returns):
    """No constructor for the data classes: their keys are described in the guide."""
    if what == "class" and issubclass(obj, BaseModel):
        return "", None
    return None


def setup(app) -> None:
    app.connect("autodoc-process-signature", _signature)

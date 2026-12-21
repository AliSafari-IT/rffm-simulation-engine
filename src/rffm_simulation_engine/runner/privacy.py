"""Take local folder paths out of text before it leaves this computer."""

import re
from collections.abc import Iterable
from pathlib import Path

# An absolute path with at least one folder. Not a web address, a date or a fraction.
_ABSOLUTE = re.compile(r"(?<![\w.:/~-])/(?:[^\s/'\"<>|:;,()\[\]]+/)+")


class PathRemover:
    """Shows files in the workspace by their relative path, and others by their name only."""

    def __init__(self, workspace: Path, others: Iterable[Path] = ()) -> None:
        folders = {
            str(f).rstrip("/") for f in (workspace, workspace.resolve(), *others, Path.home())
        }
        # Longest first, because one folder can lie inside another. Replaced as plain text, so
        # that folder names with spaces, which the pattern cannot recognise, are covered too.
        self._folders = sorted(filter(None, folders), key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for folder in self._folders:
            text = text.replace(folder + "/", "")
            text = re.sub(re.escape(folder) + r"(?![\w.-])", "(folder)", text)
        return _ABSOLUTE.sub("", text)

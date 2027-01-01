"""Which WetSpa is installed here, so that the website can tell when there is a newer one."""

import csv
import hashlib
import os
import sys
from pathlib import Path

PACKAGE = "rffm_wetspa/"
OWN_MODEL = "RFFM_WETSPA_BIN"


def wetspa_id(model_command: str) -> str | None:
    """Names the files of the installed WetSpa package from rffm.cloud. None: it is not that one.

    The version in the package stays the same between two packages, so it cannot tell them apart.
    Python keeps a list with the SHA-256 of every file that it installed (RECORD), and the package
    has the same list inside. rffm-backend-api (``programs.py``) makes this id from that one, so the
    two must stay the same.
    """
    if os.environ.get(OWN_MODEL):
        return None  # a model that the owner compiled
    environment = Path(model_command).resolve().parent.parent
    python = "python*"
    if environment == Path(sys.prefix).resolve():
        # A newer Python leaves the packages of the one before it in the environment.
        python = f"python{sys.version_info.major}.{sys.version_info.minor}"
    records = list(environment.glob(f"lib/{python}/site-packages/rffm_wetspa-*.dist-info/RECORD"))
    if len(records) != 1:
        return None
    try:
        return record_id(records[0].read_text(encoding="utf-8"))
    except (OSError, ValueError, csv.Error):
        return None


def record_id(record: str) -> str | None:
    files = sorted(
        f"{row[0]} {row[1]}"
        for row in csv.reader(record.splitlines())
        if len(row) == 3 and row[0].startswith(PACKAGE) and row[1]
    )
    # Without a model inside it is the package of somebody who works on WetSpa.
    if not any(file.startswith(f"{PACKAGE}bin/") for file in files):
        return None
    return hashlib.sha256("\n".join(files).encode()).hexdigest()

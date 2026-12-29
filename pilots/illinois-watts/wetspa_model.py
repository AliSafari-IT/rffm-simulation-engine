"""Make the SFINCS model of the pilot for runs with the river flow of WetSpa.

    python wetspa_model.py data path/to/workspace/illinois-river/flood-watts

The folder has no inflow of its own. A run config adds it, from a WetSpa run of the example basin
of rffm-wetspa (testbasins/examples) with its gauge siloam_springs. The period is the largest
flood in the record of that basin, and a run can choose another one.
"""

import argparse
import json
from datetime import datetime
from pathlib import Path

from pilot import add_model_options, make_model

START, STOP = datetime(2004, 4, 22), datetime(2004, 4, 27)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", type=Path, help="folder that fetch.py filled")
    parser.add_argument("folder", type=Path, help="new folder for the model")
    add_model_options(parser)
    options = parser.parse_args()
    cells = make_model(options.data, options.folder, options, START, STOP)
    about = {
        "title": "Illinois River, Siloam Springs to Watts",
        "vertical_datum": "NAVD88",
        "inflow": {"siloam_springs": cells},
    }
    (options.folder / "rffm-flood.json").write_text(json.dumps(about, indent=1) + "\n")


if __name__ == "__main__":
    main()

"""Hands the river flow of WetSpa to flood models.

A finished WetSpa run becomes an inflow file that belongs to no flood model (``inflow``), and
a writer for each flood model turns that file into its input (``sfincs``). ``results`` reads what
SFINCS wrote.
"""

import importlib.util

PACKAGES = ("numpy", "netCDF4", "pyproj")


def missing_packages() -> list[str]:
    """What ``results`` needs and is not installed. The extra "sfincs" of this package has it."""
    return [name for name in PACKAGES if importlib.util.find_spec(name) is None]

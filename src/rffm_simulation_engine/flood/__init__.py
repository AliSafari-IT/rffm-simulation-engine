"""Hands the river flow of WetSpa to flood models.

A finished WetSpa run becomes an inflow file that belongs to no flood model (``inflow``), and
a writer for each flood model turns that file into its input (``sfincs``).
"""

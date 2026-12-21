"""The local runner: carries out model runs on the modeler's own computer.

A person starts a run through the RFFM API. The runner asks the API for work, runs the model
here and sends back the results. It never starts a run by itself, and the API never connects
to this computer.
"""

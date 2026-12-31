# RFFM simulation engine

The simulation engine runs the models of the RFFM (River Flow & Flood Modelling) Platform,
[rffm.cloud](https://rffm.cloud). It hides what differs between the models behind one interface,
so that the platform can start any of them, follow it, stop it and collect its results.

```{include} _generated/models.inc
```

- [The runner](_generated/runner.md): the program on your own computer that carries out the runs
  you start on the website. Your model and its data stay there.
- [From WetSpa to a flood model](_generated/flood-models.md): use the river flow of a WetSpa run
  in a flood model.
- [One interface for all models](_generated/solver-interface.md): what a run is, and what a model
  has to provide.
- [Examples of a run](examples.md): a run config for each model.
- [Pilot on the Illinois River](_generated/pilot.md): a flood model of a real river, compared with
  measured levels.
- [Which flood solver for what](_generated/flood-solvers.md): SFINCS, LISFLOOD-FP and HEC-RAS on the same floods.
- [Commands](_generated/commands.md) and [Python package](python.md).

```{note}
The repositories rffm-wetspa, rffm-data-pipeline and rffm-backend-api are not public. Links to them
open only for people who have access. The
[documentation of WetSpa](https://rffm-wetspa.readthedocs.io) is public.
```

```{toctree}
:hidden:
:caption: Guide

_generated/runner
_generated/flood-models
_generated/pilot
_generated/flood-solvers
```

```{toctree}
:hidden:
:caption: Interface

_generated/solver-interface
examples
```

```{toctree}
:hidden:
:caption: Reference

_generated/commands
python
Source code <https://github.com/AliSafari-IT/rffm-simulation-engine>
```

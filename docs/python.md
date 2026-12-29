# Python package

`rffm_simulation_engine.solvers` is the interface that all models share. How the parts work
together is on the page [One interface for all models](_generated/solver-interface.md).

## Run config

The keys are explained [here](_generated/solver-interface.md#run-config).

```{eval-rst}
.. automodule:: rffm_simulation_engine.solvers.config
   :members: RunConfig, Domain, TimeWindow, InflowFile, SeriesBoundary, SeriesOutput, MapOutput
   :exclude-members: model_config
```

## Adapter

```{eval-rst}
.. automodule:: rffm_simulation_engine.solvers.adapter
   :members:
```

## States, errors and outputs

```{eval-rst}
.. automodule:: rffm_simulation_engine.solvers.state
   :members:
   :exclude-members: model_config
```

## List of models

```{eval-rst}
.. automodule:: rffm_simulation_engine.solvers.registry
   :members: ModelInfo, Model, adapter_for, catalogue
   :exclude-members: model_config
```

## Inflow file

```{eval-rst}
.. automodule:: rffm_simulation_engine.flood.inflow
   :members: FloodError, Point, Inflow, from_wetspa
```

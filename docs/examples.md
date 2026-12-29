# Examples of a run

A run config says which model runs, on what, and what it has to give back. The page
[One interface for all models](_generated/solver-interface.md#run-config) explains every key.

The two examples belong together: the second takes the river flow that a run like the first makes.

## WetSpa

```{literalinclude} ../examples/run-configs/wetspa.json
:language: json
```

## SFINCS

```{literalinclude} ../examples/run-configs/sfincs.json
:language: json
```

## JSON Schema

For programs that make or check a run config:

```{literalinclude} run-config.schema.json
:language: json
```

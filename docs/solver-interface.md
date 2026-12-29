# One interface for all models

`rffm_simulation_engine.solvers` lets the platform run any model in the same way. It has three parts:

| Module | What it holds |
|---|---|
| `config` | `RunConfig`: what a run is |
| `state` | the states of a run, its progress, its errors and its outputs |
| `adapter` | `SolverAdapter`: what each model provides, and `execute`, which carries out a run |

No model has an adapter yet. WetSpa comes first (#6), then the flood models (#3). Until then the runner starts WetSpa in
its own way, and nothing changes for its users.

## Run config

A JSON file. [run-config.schema.json](run-config.schema.json) is its JSON Schema, for the API and the website. Examples:
[WetSpa](../examples/run-configs/wetspa.json) and [SFINCS](../examples/run-configs/sfincs.json). They show the form; the
paths and the water level in them are made up.

| Key | Meaning |
|---|---|
| `format`, `schema` | `rffm-run` and `1`. The number changes when a key is removed or gets another meaning |
| `solver` | id of the model |
| `title` | name of the run |
| `domain` | `path`: the settings file (WetSpa) or model folder (SFINCS) that the model starts from. `crs`: EPSG code, when the files do not name it |
| `inputs` | input files that replace those of the domain, by the name that the model gives them |
| `boundaries` | what enters at the edge: an `inflow_file` of `rffm-flood inflow`, or a `discharge` (m³/s) or `water_level` (m) at one place, constant or from a CSV file with the columns `time` and `value` |
| `time` | `start` of the first and `end` of the last time step. Left out: the period of the inputs |
| `outputs` | `series` at gauges, and `map` over a period with a statistic. Empty: what the model writes by itself |
| `options` | settings that only this model has |

Rules:

- Every path is inside the workspace folder, with the same rules as in the API. The adapter looks each one up with
  `inside()`, which refuses links that lead out.
- Times have no time zone. They follow the clock of the input data, because WetSpa tables do not name a zone.
- Unknown keys are refused.
- The config says nothing about the computer, such as the number of processors. Its owner decides that in the settings
  of the runner.

## Adapter

One adapter object is one run. A model provides five methods:

| Method | What it does |
|---|---|
| `prepare()` | checks the config and the inputs, and writes the files of the model into the run folder. It refuses what the model cannot do, and never leaves it out silently |
| `run()` | starts the model and returns at once |
| `status()` | returns the state, the progress and the last log lines |
| `cancel()` | stops the model and everything it started |
| `collect_outputs()` | lists the files and single values that the run made |

`cancel()` is not in the original list of the issue. Without it nobody could stop a run without knowing the model.

```python
config = RunConfig.model_validate_json(file.read_text())
outputs = execute(adapters[config.solver](config, workspace, run_folder), on_status=tell_the_api)
```

`tests/test_solvers.py` has the smallest complete adapter.

## States

The words are those of the job status in rffm-backend-api.

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    queued --> cancelled
    queued --> failed: the run cannot start
    running --> succeeded
    running --> failed
    running --> cancelled
    running --> queued: the computer went silent
```

## Errors

An error has a `code` for programs, and `what` and `todo` in plain words for the person who started the run. Adapters
raise it as `SolverError`. `RunError.text` puts both texts together as the API stores them, within its 2000 characters.

| Code | When |
|---|---|
| `invalid_config` | the config or an option of the model is wrong |
| `unsupported` | this model cannot do what the config asks |
| `input_missing` | a file is not in the workspace or cannot be read |
| `input_invalid` | a file holds something that cannot be used |
| `solver_missing` | the program is not installed, does not start or is too old |
| `solver_failed` | the model stopped with an error or crashed |
| `unstable` | the calculation became unstable or gave impossible values |
| `out_of_memory`, `disk_full` | the computer had no room left |
| `timeout` | the run took longer than allowed |
| `output_invalid` | the output is missing, damaged or too large |
| `lost` | the computer went silent too often. Only the API sets this |
| `internal` | a mistake in RFFM itself |

`may_pass` tells whether starting the same run again can help: only for `out_of_memory`, `disk_full` and `lost`.

## What the API has to do

The states, the path rules, the length of an error and the names in the progress already fit rffm-backend-api. These
parts are new for it, and belong to its issues #1, #2 and #6:

- take a run config, and check it against the JSON Schema;
- store the error code beside the text;
- accept other names of a progress `step` than those of WetSpa.

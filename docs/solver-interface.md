# One interface for all models

`rffm_simulation_engine.solvers` lets the platform run any model in the same way. It has these parts:

| Module | What it holds |
|---|---|
| `config` | `RunConfig`: what a run is |
| `state` | the states of a run, its progress, its errors and its outputs |
| `adapter` | `SolverAdapter`: what each model provides, and `execute`, which carries out a run |
| `wetspa` | `WetSpaAdapter`: the first model behind the interface |
| `registry` | `MODELS`: the models that the platform offers, each with its adapter |

The flood models follow (#3). The runner still starts WetSpa in its own way until the API takes run configs, so nothing
changes for its users.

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
outputs = execute(adapter_for(config)(config, workspace, run_folder), on_status=tell_the_api)
```

`tests/test_solvers.py` has the smallest complete adapter.

## List of models

[models.json](models.json) is the registry as a file, for the model selector of the website. The API serves a copy of it.
Each model has:

| Key | Meaning |
|---|---|
| `id` | the `solver` of a run config |
| `name`, `description` | what the selector shows |
| `type` | `hydrological` or `hydraulic` |
| `version` | the version of the model that the schemas belong to. A computer can have another one installed |
| `config_schema` | JSON Schema of the settings file of the model. For WetSpa: `WetSpaConfig.model_json_schema()` |
| `options_schema` | JSON Schema of `options` in a run config: what a run can change |
| `experimental` | settings and parameters that work, but that the website does not offer |

To add a model, write its adapter and add an entry to `MODELS` in `registry.py`. After a change of an entry or of the
settings of WetSpa, install the new `rffm-wetspa`, run `python tests/test_registry.py`, and copy `models.json` to the API.
CI fails when the list differs from the newest WetSpa.

## WetSpa

`WetSpaAdapter` runs the program `rffm-wetspa` of the computer, which has to be installed as for the runner. It writes a
settings file into the run folder that starts from the one of the basin (`extends`), so WetSpa itself puts the two
together. The folder of the basin is only read.

| Part of the run config | For WetSpa |
|---|---|
| `domain.path` | the settings file of the basin |
| `domain.crs` | only needed for an inflow file |
| `inputs` | `precip_file`, `pet_file`, `temp_file`, `precip_grid_file`, `pet_grid_file`, `temp_grid_file`, `obs_discharge_file`, `grid_dir`. A new table is also used when the basin had a grid for it |
| `boundaries` | none: refused |
| `time` | only the whole period of the tables, because WetSpa cannot run a part of it. Another period is refused |
| `outputs`, `series` | `discharge`. The files always hold the outlet and all gauges |
| `outputs`, `map` | the sum of `runoff`, `interflow`, `recharge` or `evapotranspiration`, and the mean of `moisture`. Without `outputs`, the maps in the settings of the basin are made |
| `options` | `model`, `routing`, `runoff_scheme`, `drainage_exponent`, `parameters` (each replaces that of the basin) and `inflow_gauges` |

- `prepare()` carries out the input check of WetSpa (`rffm-wetspa inspect`), which reads all tables and maps. For
  11 years of hourly values it takes about 20 seconds, and `on_status` hears nothing in that time. An error in the
  tables or maps stops the run, except what only a calibration needs.
- A run with impossible flow, more water than fell as rain, fails with `unstable`. The runner lets such a run succeed
  with a warning.
- With `inflow_gauges` the run also makes `inflow.json`, the [inflow file](../README.md#from-wetspa-to-a-flood-model)
  for the boundary of a flood model. Copy it into the workspace and name it in a boundary of the type `inflow_file`.
- The outputs hold the measured flow when the basin has it. Whoever sends them away has to respect `include_observed`
  and `private_basins` of the runner.
- `summary` has the highest and mean flow at the outlet, and with measured flow the scores `nse`, `kge`, `pbias` and
  `am`.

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

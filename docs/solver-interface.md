# One interface for all models

`rffm_simulation_engine.solvers` lets the platform run any model in the same way. It has these parts:

| Module | What it holds |
|---|---|
| `config` | `RunConfig`: what a run is |
| `state` | the states of a run, its progress, its errors and its outputs |
| `adapter` | `SolverAdapter`: what each model provides, and `execute`, which carries out a run |
| `wetspa` | `WetSpaAdapter`: the first model behind the interface |
| `sfincs` | `SfincsAdapter`: the first flood model |
| `registry` | `MODELS`: the models that the platform offers, each with its adapter |

The runner carries out a job of the type `run_model` through this interface. It still knows
the older `run_package`, which starts WetSpa directly.

## Run config

A JSON file. [run-config.schema.json](run-config.schema.json) is its JSON Schema, for the API and the website. Examples:
[WetSpa](../examples/run-configs/wetspa.json) and [SFINCS](../examples/run-configs/sfincs.json). They belong together:
the second takes the river flow that a run like the first makes.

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

### What the JSON Schema cannot check

A form or a program that only uses the JSON Schema lets some wrong configs through. `RunConfig` also refuses:

| Rule | Example of what is refused |
|---|---|
| paths stay inside the workspace, and use forward slashes | `../P.txt`, `/data/P.txt`, `C:\P.txt` |
| names under `inputs` and `options` have only letters, digits and `_`, at most 64 | `precip file` |
| `end` is after `start` | a period of zero length |
| times have no time zone | `2004-04-22T00:00Z` |
| the `window` of a map lies inside `time` | a map of the days before the run |
| a `discharge` or `water_level` has either `value` or `path` | both, or neither |
| these boundaries have different names | two times `west` |

Units are fixed by the names, and a config cannot give others: `discharge` is in m³/s, and `water_level` in m in the
vertical datum of the domain. After `RunConfig`, `options` must fit the `options_schema` of the model, and the adapter
refuses what the model cannot do. Only the adapter sees the files.

[run-config-cases.json](run-config-cases.json) has right and wrong configs for every one of these checks, each as a change
(JSON merge patch, RFC 7396) of an example. `refused_by` names the first check that refuses it: `json_schema`,
`run_config`, `registry` (no such model), `options_schema` or `adapter`. rffm-backend-api tests its own copy of
`RunConfig` with the same file, so add a case when you add a rule.

## Adapter

One adapter object is one run. A model provides six methods:

| Method | What it does |
|---|---|
| `prepare()` | checks the config and the inputs, and writes the files of the model into the run folder. It refuses what the model cannot do, and never leaves it out silently |
| `run()` | starts the model and returns at once |
| `status()` | returns the state, the progress and the last log lines |
| `cancel()` | stops the model and everything it started |
| `collect_outputs()` | lists the files and single values that the run made |
| `pack_results()` | writes the results file that the website opens, with measured values only when asked |

`cancel()` and `pack_results()` are not in the original list of the issue. Without them, nobody could stop a run or show
its results without knowing the model.

`prepare()` and `pack_results()` can take a while. They call `on_wait` every few seconds, so that the API hears that the
run goes on, and so that the person can cancel it.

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
settings of WetSpa, install the new `rffm-wetspa`, run `python tests/test_registry.py`, and copy `models.json` to the API (see [The runner and the API](#the-runner-and-the-api)).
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
| `options` | `model`, `routing`, `runoff_scheme`, `drainage_exponent`, `parameters` (each replaces that of the basin), `inflow_gauges`, `analysis_points`, `input_sha256` and `ensemble` |

- `prepare()` carries out the input check of WetSpa (`rffm-wetspa inspect`), which reads all tables and maps. For
  11 years of hourly values it takes about 20 seconds, and `on_status` hears the step `reading` in that time. An error
  in the tables or maps stops the run, except what only a calibration needs.
- A run with impossible flow, more water than fell as rain, fails with `unstable`. A `run_package` job succeeds with a
  warning instead.
- With `inflow_gauges` the run also makes `inflow.json`, the [inflow file](../README.md#from-wetspa-to-a-flood-model)
  for the boundary of a flood model. Copy it into the workspace and name it in a boundary of the type `inflow_file`.
- The outputs hold the measured flow when the basin has it. The runner puts it into the results file only when
  `include_observed` and `private_basins` allow it, also for every file under `inputs`.
- `analysis_points` are more places where the results hold the flow, as `{"name": "town", "subbasin": 3}`: the outlet of
  that subbasin, where WetSpa routes the flow by river. The gauges of the basin stay.
- The results file has `provenance`: the version of the runner, and in `inputs` the SHA-256 of every table and map that
  the model read, as `precip_file` or `grid_dir/runoff_co.asc`, and
  `gauge_obs_file/<gauge>` for the measured flow of a gauge. They are taken before the run and again after it, from
  the paths that WetSpa gave to the model. When the two differ, the run fails. No path is in it. This tells in what two
  runs differ, which their settings cannot, because a file can change behind its path. It does not tell apart two builds
  of WetSpa with the same version number.
- `input_sha256` names inputs in the same way, and what they must be. When one is another file, the run stops before the
  model starts.
- `ensemble` turns the run into many: see [Many parameter sets in one job](#many-parameter-sets-in-one-job).
- `summary` has the highest and mean flow at the outlet, and with measured flow the scores `nse`, `kge`, `pbias` and
  `am`.

## SFINCS

`SfincsAdapter` runs SFINCS 2.5.0 of Deltares in its Docker image, or a program of the computer. It copies the files that
`sfincs.inp` names into the run folder, so the folder of the flood model is only read. It needs the extra `sfincs` of this
package.

| Part of the run config | For SFINCS |
|---|---|
| `domain.path` | the folder of the flood model, with `sfincs.inp` and a regular grid |
| `domain.crs` | not needed. When given, it must be that of the flood model |
| `inputs` | none: refused |
| `boundaries` | one `inflow_file`, or `discharge` at one or more places, and not both. `water_level` at one or more places beside them: see [below](#flow-and-water-level-that-a-run-gives) |
| `time` | any period that the inflow covers. Left out: `tstart` to `tstop` of the flood model |
| `outputs`, `series` | `water_level` at the points of `obsfile` and `discharge` through the lines of `crsfile`. Both are always written, for all places |
| `outputs`, `map` | the `max` of `water_depth` (always written), `water_level` or `velocity`, over the whole run. As `.asc` files, only for square cells without rotation |
| `options` | `advection` and `alpha` |

The folder of the flood model can hold a file `rffm-flood.json`:

```json
{
  "title": "Illinois River, Siloam Springs to Watts",
  "vertical_datum": "NAVD88",
  "inflow": {"siloam_springs": [[362550, 3996510], [362570, 3996510]]}
}
```

`inflow` names each gauge of the hydrological model, and the cells where its river enters. The flow of the gauge is shared
equally by them. This replaces the place in the inflow file, which is the middle of a coarser cell and can be beside the
river. The gauges in the inflow file must be exactly these. Without `rffm-flood.json`, the places in the inflow file count.

### Flow and water level that a run gives

A boundary of the type `discharge` or `water_level` holds for the whole run with `value`, or comes from a CSV file:

```text
time,value
2021-07-14T00:00,12.5
2021-07-14T01:00,18
```

- The file is UTF-8, with these two columns, commas between them and points in the numbers. Each time is after the one
  before, without a time zone. No value may be missing. Between two rows the value changes in a straight line.
- The file must cover the whole run.
- `at` of a `discharge` is x and y in the coordinate system of the flood model, in an active cell (mask value 1), or a
  name under `inflow` in `rffm-flood.json`. A run that uses such names must give the flow at all of them.
- `discharge` flows into the model and is never negative.
- `at` of a `water_level` is x and y. Every cell with the mask value 2 takes the level between the two nearest places, so
  a place can lie outside the grid. The level counts from the vertical datum of the flood model, and nothing can check
  that. A flood model without such cells is refused.
- A flood model that already names its own files for this (`srcfile`, `bndfile` and others) is refused, so that nothing is
  replaced without anyone seeing it.

### More about SFINCS

- With detail inside the cells (`sbgfile`), the depth is the volume of water in a cell divided by its area. In a cell at
  the edge of a river it is less than the depth in the river.
- When a run has another period than the flood model, `tref` moves with it, unless the model has other files with values
  over time. Those count from `tref`.
- The program uses all processor cores. Set `OMP_NUM_THREADS` for a program that is not in Docker to change that.
- Its results file has the format `rffm-flood-map`, which the map page of the website opens: the largest depths as a grey
  picture in web mercator, the highest levels at the points, `summary`, and in `inflow` the river flow that went in.
- `summary` has `inflow_million_m3`, `flooded_area_km2` and `max_depth_m` (both count water of 0.1 m or more), and the
  highest flow through each line.
- When the run itself gave the discharge, `inflow` holds its mean over each hour, and `model` is `given values`.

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

## Many parameter sets in one job

How sure is the effect of an alternative, when other parameter values fit the basin as well? The option `ensemble` of WetSpa
runs a list of parameter sets, each with the input of the run **and** with that of every alternative:

```json
{"ensemble": {
  "parameters": ["ki", "kg"],
  "sets": [[2.1, 0.012], [3.4, 0.008]],
  "others": [{"inputs": {"grid_dir": "basin/land-cover-alternatives/town/grids"}, "input_sha256": {}}],
  "warmup_days": 365, "water_year_month": 10, "time_label": "start"
}}
```

- The sets come ready. The runner draws nothing, so the same config gives the same results, with any number of `workers`.
- The input of the baseline and of each alternative is checked once, identified by SHA-256 as for a single run, and compared
  again at the end.
- A set where one run fails is useless, because an effect needs both. It gets an `error`, and the others go on. When each of
  the first ten sets fails, the job stops.
- The results have the format `rffm-ensemble`: for every set and input the highest and mean flow, three quantiles and the mean
  of the yearly maxima at the outlet and the analysis points, and NSE and KGE at the outlet when there is measured flow. They
  hold no series and no measured flow. The definitions are those of `docs/experiments.md` in rffm-backend-api.
- It writes no maps and no inflow files.

## The runner and the API

The API takes a run config as a job of the type `run_model`, and stores the error code beside the text. For each model
that a runner has, it names a feature such as `model_wetspa` when it asks for work. The API gives a run only to a runner
that names its model, so an older runner never gets one that it does not know.

rffm-backend-api keeps copies of `run-config.schema.json`, `run-config-cases.json`, `models.json` and the two examples, from
one commit of this repository that it names in `contracts/engine.json`. Its CI compares them with that commit, and carries out
both examples with the runner of that commit. After a change here, run `python tools/sync_engine.py <commit>` there.

The feature `ensemble` tells that the option `ensemble` of WetSpa is known.

The feature `provenance` tells that the results of WetSpa name their inputs, and that the options `analysis_points` and
`input_sha256` are known.

`model_sfincs` is only among them when the owner of the computer has set `sfincs_command`. Such a runner also adds the
flood models and the inflow files of the workspace to the list of basins, as `flood_models` and `inflows`: their paths,
titles, periods, coordinate systems and gauges, and never the flow.

A boundary can name a file that a person uploaded on the website, as `rffm-uploads/<SHA-256>.csv` or `.json`. The feature
`uploads` tells the API that this runner can get it. The runner asks `GET /api/runner/boundary-files/{sha256}` before the
run, compares the SHA-256, and keeps the file at that path in the workspace. You can delete the folder
`rffm-uploads` when no run is active: a run that needs a file gets it again.

The run happens in a temporary folder. At the end the runner copies the files of the model and `run-config.json` to a new
folder `runs/<date>-<job id>` beside the settings file of the basin, or in the folder of the flood model.

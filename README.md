# rffm-simulation-engine

Hydraulic model execution & orchestration for the **River Flow & Flood Modelling (RFFM) Platform**.

Documentation: **[rffm-simulation-engine.readthedocs.io](https://rffm-simulation-engine.readthedocs.io)**, built from
this README and [`docs/`](docs) on every push to `main`.

## Role in the platform

The engine runs the physics. It hides solver-specific details behind one interface so the rest of the
platform can ask for "run scenario X" without caring which model does the work:

- **Solver adapters** for hydrological and hydraulic models behind a common configuration schema. The flood solver is
  SFINCS. [Which flood solver for what](docs/adr/0001-flood-solvers.md) compares it with HEC-RAS and LISFLOOD-FP.
- **Execution & monitoring**: prepare run directories, launch solvers, stream progress, capture logs and failures.
- **Scale-out**: fan ensembles and scenario sweeps across distributed compute (Dask / batch workers).
- **Post-processing**: turn raw solver output into inundation extent, depth and velocity rasters plus summary statistics.

It reads model-ready inputs from [rffm-data-pipeline](https://github.com/AliSafari-IT/rffm-data-pipeline) and is
driven by jobs queued in [rffm-backend-api](https://github.com/AliSafari-IT/rffm-backend-api).

## The runner

`rffm-runner` is a small program on the modeler's own computer. A person starts a run in RFFM, and the runner
carries it out there and sends back the results. The model and its data stay on that computer, and the runner never
starts a run by itself.

Each computer is linked to one modeler and receives only that person's runs.

### Install on Linux

1. Get [rffm-wetspa](https://github.com/AliSafari-IT/rffm-wetspa) and build the model core as
   [its documentation](https://rffm-wetspa.readthedocs.io/en/latest/installation.html) describes. The model is not
   public yet, so you need access to that repository. This gives the program `build/wetspa`. The commands below expect `rffm-wetspa` and `rffm-simulation-engine` in your home folder.
2. Install the model's command line program and the runner together:

   ```bash
   python3 -m venv ~/rffm
   ~/rffm/bin/pip install ~/rffm-wetspa/python ~/rffm-simulation-engine
   ```

3. Copy the settings and change them. `workspace` is the folder that holds your model setups:

   ```bash
   mkdir -p ~/.config/rffm
   cp ~/rffm-simulation-engine/packaging/runner.example.toml ~/.config/rffm/runner.toml
   ```

4. Link this computer. Sign in to RFFM as a modeler, and add the computer with `POST /api/runners`. RFFM shows a token
   once. Save it in a file that only you can read:

   ```bash
   install -m 600 /dev/null ~/.config/rffm/token
   nano ~/.config/rffm/token
   ```

5. Start the runner, and stop it with Ctrl+C:

   ```bash
   export PATH=~/rffm/bin:$PATH RFFM_WETSPA_BIN=~/rffm-wetspa/build/wetspa
   rffm-runner
   ```

To try it, start the API on this computer (see
[rffm-backend-api](https://github.com/AliSafari-IT/rffm-backend-api)) and set `api_url = "http://localhost:8000"`. Create a test
catchment with `rffm-wetspa synthetic <workspace>/synthetic`, sign in as a modeler, and queue a run with
`{"type": "run_package", "config_path": "synthetic/config.json"}`. The results explorer on
[rffm.cloud](https://rffm.cloud/explorer) opens the downloaded results file.

On Windows, use WSL.

### Model runs

A run that names its model (`run_model`) goes through the [common interface](docs/solver-interface.md). The models
are WetSpa and the flood model SFINCS. For WetSpa, the runner checks the input data first, runs the model in a temporary folder, and keeps its files in a new
folder `runs/<date>-<job id>` beside the settings file of the basin. You can delete old ones. The older `run_package`
runs WetSpa directly and writes into the output folder that the settings file names.

### Flood maps

The runner can also run the flood model [SFINCS](https://sfincs.readthedocs.io) of Deltares with the river flow of a
WetSpa run. This is off until you switch it on, because their program has
[a license of its own](https://download.deltares.nl/sfincs). You need Docker and an x86-64 processor:

```bash
~/rffm/bin/pip install --upgrade "$HOME/rffm-simulation-engine[sfincs]"
echo 'sfincs_command = "docker"' >> ~/.config/rffm/runner.toml
systemctl --user restart rffm-runner
```

1. Put the folder of a flood model in the workspace, with `sfincs.inp` and a
   [`rffm-flood.json`](docs/solver-interface.md#sfincs) that names the gauges where the river enters.
2. Run WetSpa, and choose that flood model under "Also save the river flow for a flood model".
3. Run SFINCS with that flow. Instead, a run can give the flow of each river itself, and a water level at the edge
   ([how](docs/solver-interface.md#flow-and-water-level-that-a-run-gives)). The files are kept in `runs/<date>-<job id>` in the folder of the flood model.

With SFINCS switched on, the list of basins also names the flood models and the files with river flow (`inflow*.json`).

### Calibrations

A calibration started in RFFM runs `rffm-wetspa calibrate-basin` and can take hours. Other runs wait until it is
finished. Each calibration gets a new folder `calibrations/<date>-<job id>` beside the settings file of the basin, and
nothing in an earlier folder is changed. It holds the report (`report.md`) and the calibrated settings
(`calibrated.json`), which you can use for a model run. The runner adds the name of this folder, seen from the
workspace, to the results file as `folder`.

Set `workers` in the settings file to run several models at the same time, in a calibration and in a run of many parameter sets. The website cannot change it.

Before a calibration, the website asks for a check of the input data. The runner carries it out with
`rffm-wetspa inspect`, which only reads and runs no model. A check waits while a calibration runs. When the data or the
settings file changed after the check, the calibration does not start, and you are asked to check again.

The check sends the periods, the names of the tables, the number of stations and cells, the starting values of the
parameters and the problems it found. It sends no measured series. Set `share_monthly_values = true` in the settings
file to also send monthly rainfall, evaporation and measured flow, so that the calibration page can show them in charts.
During a calibration it then also sends the monthly measured flow and that of the best run, for the calibration years
only. The website cannot change this setting.

During a model run the runner sends about every 10 seconds how far the model is and how long it still needs.
During a calibration the runner sends the score of every run of the search, the best parameter values so far and the
sensitivity, so that you can follow it on the website.

### Preparing the maps step by step

On the website you can prepare the maps of a basin one step at a time, from your own `.asc` files to
a model that is ready to calibrate. The runner carries out each step with `rffm-maps` of
[rffm-data-pipeline](https://github.com/AliSafari-IT/rffm-data-pipeline) (`docs/steps.md` there).
Install it beside the runner:

```bash
git clone https://github.com/AliSafari-IT/rffm-data-pipeline ~/rffm-data-pipeline
~/rffm/bin/pip install ~/rffm-data-pipeline
```

The heavy steps are in Fortran, and `gfortran` compiles them at the first step. Then start the runner
again. Put your maps in a folder of the workspace, such as `my-basin/dem30.asc`, and choose that
folder on the website.

All maps are made and stay in that folder. What leaves the computer after a step is the status of
the steps, the names of the data files in the project, and a preview of each map of that step: the
map thinned to at most 480 cells a side. The list of map projects and of folders with maps is sent
like the list of basins, and `share_basin_list = false` keeps it here too.

A step waits while a calibration runs.

### When a run fails

The runner sends why the model stopped and what you can do, in plain words, and the last 50 lines of the log. The model
writes the reason to the file that `RFFM_FAILURE_FILE` names (see `docs/io-spec.md` of rffm-wetspa). When there is no
such file, for example because the memory was full, the runner tells what it knows itself. Folder names are removed.

Alerts of the model about parameters outside their usual range and about impossible flow go with the progress, as
`warnings`. They do not stop the run.

### Updates

Nothing updates by itself. When the runner asks for work, it tells RFFM its own version and a hash that names the
installed WetSpa package from rffm.cloud. RFFM compares them with the newest ones, and the website tells you when an
update is ready. A model that you compiled yourself is not checked.

### The list of basins

So that you can choose a basin on the website instead of typing its path, the runner looks for settings files in the
workspace folder with `rffm-wetspa list-basins`. It looks when it starts, after each run and about once a minute while it
waits, and sends the list when something changed. The list holds the path of each settings file inside the workspace, its
title, the endings of second sets of tables and what is wrong with a file that cannot be used. It holds nothing from the
tables and maps. Only you can see it.

Set `share_basin_list = false` in the settings file to keep the list on this computer. RFFM then removes the list it has,
and you type the path of the settings file yourself.

### Update the model and the runner

Do this when no run is active, because a run that is stopped starts again from the beginning:

```bash
systemctl --user stop rffm-runner        # or Ctrl+C
git -C ~/rffm-wetspa pull
git -C ~/rffm-simulation-engine pull
cmake -S ~/rffm-wetspa/core -B ~/rffm-wetspa/build -DCMAKE_BUILD_TYPE=Release
cmake --build ~/rffm-wetspa/build
~/rffm/bin/pip install ~/rffm-wetspa/python ~/rffm-simulation-engine
systemctl --user start rffm-runner
```

Settings and token stay as they are. When you change them, or link the computer again and save the new token, the runner
uses the new ones within a few seconds, or after the run that is going on. It does not have to be started again.

### Start it with your computer

```bash
mkdir -p ~/.config/systemd/user
cp ~/rffm-simulation-engine/packaging/rffm-runner.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now rffm-runner
journalctl --user -u rffm-runner -f     # follow what it does
```

It runs while you are signed in to the computer. `loginctl enable-linger` keeps it running after you sign out.

### What the runner allows

- It only runs the model, and only with a configuration inside the workspace folder. Links that lead out are refused.
- Observed discharge is sent with the results, so that the charts show it beside the simulated flow. Set
  `include_observed = false` in the settings file to keep it on the computer for all basins, or name single basins, for
  example `private_basins = ["my-basin"]`. A folder covers everything in it. The scores are always sent. Before version
  0.2.0 observed discharge was sent only with `include_observed = true`.
- Monthly values stay on the computer unless you set `share_monthly_values = true`, and always for the basins in
  `private_basins`.
- The API cannot change these settings.
- The names of the basins in the workspace are sent, unless you set `share_basin_list = false`.
- It writes a file from RFFM into the workspace only when a run names a file that you uploaded on the website. It goes
  into the folder `rffm-uploads`, under its SHA-256, and holds at most 10 MB. The runner never opens it as a program.
- Folder names are removed from log lines before they are sent.
- It connects to an API on the internet only over HTTPS. The token gives access to nothing except your own runs, and
  you can unlink the computer in RFFM at any time.
- It checks the options of a calibration itself, and passes each one to the model as a separate argument.
- You can also end only the search of a calibration. The best values so far are then kept, and the statistics, the
  validation and the results follow as usual. The runner hears of it within about half a minute.
- When a run is cancelled, or the runner stops, the model and everything it started are stopped too. The
  output folder of a calibration stays. A run that the runner had to leave goes back into the queue.
- When the connection drops, or the computer sleeps, the run continues afterwards. It stops only when
  another of your computers took the job in the meantime (possible after 2 minutes), or when the job was lost three times.

## From WetSpa to a flood model

`rffm-flood` hands the river flow of a finished WetSpa run to a flood model. The first one is
[SFINCS](https://sfincs.readthedocs.io) of Deltares. The runner does all of this by itself, see
[Flood maps](#flood-maps). These are the same steps by hand. The command changes the input of a SFINCS model that you already
have. It does not make that model and does not run it.

1. In the settings of the WetSpa basin, put a gauge on every river that enters the flood model, and run WetSpa.
2. Make the inflow file. WetSpa grids do not name their coordinate system, so give it:

   ```bash
   rffm-flood inflow path/to/output --crs EPSG:32615 --gauge upstream --gauge side_stream -o inflow.json
   ```

3. Add it to the folder of the SFINCS model, which holds `sfincs.inp`:

   ```bash
   rffm-flood sfincs inflow.json path/to/model
   ```

   This writes `wetspa.src` and `wetspa.dis`, names them in `sfincs.inp`, and prints the volume of water per point.

What to know:

- A gauge measures all water from upstream. Two gauges on the same river would count water twice, so that is refused.
- Water that enters the river between the gauges is not included, because WetSpa does not report it. Put gauges on the
  side streams to keep that part small.
- A point lies in the middle of the WetSpa cell where the gauge is. With a finer SFINCS grid that can be beside the
  river. Then correct `x` and `y` in the inflow file, or name the right cells in `rffm-flood.json` of the flood model.
- WetSpa gives the mean flow of each time step, and it is held during that step. Daily steps flatten a flood peak, so
  use hourly steps for floods.
- Both models must use the same clock. WetSpa tables do not name a time zone.
- The command stops when a point is outside the active cells, when the coordinate systems differ, or when the inflow
  does not cover `tstart` to `tstop`. SFINCS itself would continue in these cases.
- Only SFINCS models with a regular grid are supported, not those with a quadtree grid.

The inflow file is JSON and belongs to no flood model: `format` (`rffm-inflow`), `schema` (1), `title`, `model`, `crs`,
`start` (start of the first step), `dt_hours` and `points`, each with `name`, `x`, `y`, `area_km2` and `q_m3s`, the mean
flow of every step. It holds simulated flow only, and no folder names.

`pilots/illinois-watts` uses this on a real river, with measured flow and a SFINCS model made from public data.

## One interface for all models

`rffm_simulation_engine.solvers` describes a run of any model in one form, and says what each model has to provide so
that the platform can start it, follow it, stop it and collect its results. See
[docs/solver-interface.md](docs/solver-interface.md). WetSpa and SFINCS are behind it, and
[docs/models.json](docs/models.json) lists the models for the model selector of the website.

## Getting started

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,sfincs]"
ruff check . && pytest
```

The tests use a stand-in for the model and the API. To also run the synthetic catchment, through the runner and through
the common interface, install `rffm-wetspa` and set `RFFM_WETSPA_BIN`. To send that run through a real API, see the top
of `tests/test_real_model.py`. To run WetSpa and SFINCS after each other, see the top of `tests/test_real_flood.py`.

Solver binaries are installed separately and are never committed.

## Platform components

| Repository | Role |
|---|---|
| [rffm-data-pipeline](https://github.com/AliSafari-IT/rffm-data-pipeline) | Data ingestion, validation & preprocessing |
| [rffm-simulation-engine](https://github.com/AliSafari-IT/rffm-simulation-engine) | Hydraulic model execution & orchestration |
| [rffm-backend-api](https://github.com/AliSafari-IT/rffm-backend-api) | Scenario management, job queuing & result storage |
| [rffm-frontend-ui](https://github.com/AliSafari-IT/rffm-frontend-ui) | Web-based visualization & user interface |

Planning happens on the [RFFM Platform Roadmap](https://github.com/users/AliSafari-IT/projects/13) board.
Work is grouped into four milestones: Phase 1 (Prototype & Pilot), Phase 2 (Productionize Core Platform),
Phase 3 (Expand & Enhance) and Phase 4 (Operationalize & Scale).

## Contributing

- Branch from `main`, open a pull request, and reference the issue with `Closes #<n>` so the roadmap board moves it automatically.
- Open PRs as **draft** while work is in progress (board: *In Progress*); mark them *Ready for review* when done (board: *In Review*). Merging moves the issue to *Done*.
- Label issues with one `priority:`, one `type:` and one `component:` label, and a Phase milestone.

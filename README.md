# rffm-simulation-engine

Hydraulic model execution & orchestration for the **River Flow & Flood Modelling (RFFM) Platform**.

## Role in the platform

The engine runs the physics. It hides solver-specific details behind one interface so the rest of the
platform can ask for "run scenario X" without caring which model does the work:

- **Solver adapters** for 1D (HEC-RAS) and 2D (LISFLOOD-FP) hydraulic models behind a common configuration schema.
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

1. Build the model core as described in [rffm-wetspa](https://github.com/AliSafari-IT/rffm-wetspa). This gives the
   program `build/wetspa`. The commands below expect `rffm-wetspa` and `rffm-simulation-engine` in your home folder.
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
- Observed discharge stays on the computer unless you set `include_observed = true` in the settings file. The API
  cannot change this. The scores are always sent.
- Folder names are removed from log lines before they are sent.
- It connects to an API on the internet only over HTTPS. The token gives access to nothing except your own runs, and
  you can unlink the computer in RFFM at any time.
- When a run is cancelled, or the runner stops, the model and everything it started are stopped too. A run that the
  runner had to leave goes back into the queue.
- When the connection drops, the model keeps running and the runner tries again. If the API has given the job away in
  the meantime (after 2 minutes), the run starts again.

## Getting started

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ruff check . && pytest
```

The tests use a stand-in for the model and the API. To also run the synthetic catchment, install `rffm-wetspa` and set
`RFFM_WETSPA_BIN`. To send that run through a real API, see the top of `tests/test_real_model.py`.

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

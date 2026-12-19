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

## Getting started

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
ruff check . && pytest
```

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

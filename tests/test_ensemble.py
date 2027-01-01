"""The numbers that an ensemble keeps of each run, by hand."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from rffm_simulation_engine.solvers import SolverError
from rffm_simulation_engine.solvers.wetspa import Ensemble, Options
from rffm_simulation_engine.solvers.wetspa_ensemble import measures, scores, whole_years

START = datetime(2000, 10, 1)


def plan(**changes) -> Ensemble:
    given = {"parameters": ["ki"], "sets": [[1.0]], "warmup_days": 0} | changes
    return Ensemble.model_validate(given)


def output(folder: Path, flow: list[float], observed: list[float] | None = None) -> Path:
    """What WetSpa writes, with daily steps and a second place that has half of the flow."""
    times = [(START + timedelta(days=n)).strftime("%Y-%m-%dT%H:%M") for n in range(len(flow))]
    head = "time,q_m3s" + (",q_obs_m3s" if observed else "")
    rows = [f"{t}, {q:.14E}" for t, q in zip(times, flow, strict=True)]
    if observed:
        rows = [f"{row}, {o:.14E}" for row, o in zip(rows, observed, strict=True)]
    (folder / "discharge.csv").write_text("\n".join([head, *rows]) + "\n")
    rows = [f"{t}, 9.0, {q / 2:.14E}" for t, q in zip(times, flow, strict=True)]
    (folder / "gauges.csv").write_text("\n".join(["time,a_q_m3s,town_q_m3s", *rows]) + "\n")
    (folder / "run.json").write_text(json.dumps({"dt_hours": 24, "flow_possible": True}))
    return folder


def test_each_measure_by_hand(tmp_path: Path) -> None:
    # Two whole water years of 365 days, with the highest flows 10 and 30.
    flow = [1.0] * 730
    flow[100], flow[500] = 10.0, 30.0
    found = measures(output(tmp_path, flow), ["basin_outlet", "town"], plan())
    outlet, town = found["places"]
    assert outlet == {
        "max_m3s": 30,
        "mean_m3s": pytest.approx((728 + 40) / 730),
        "q95_m3s": 1,
        "q50_m3s": 1,
        "q05_m3s": 1,
        "annual_maximum": 20,
    }
    assert town["annual_maximum"] == 10 and town["max_m3s"] == 15
    assert found["scores"] is None


def test_the_warm_up_and_the_label_of_a_time(tmp_path: Path) -> None:
    flow = [1.0] * 800
    flow[10], flow[500] = 99.0, 30.0
    folder = output(tmp_path, flow)
    found = measures(folder, ["basin_outlet"], plan(warmup_days=365))["places"][0]
    assert (found["max_m3s"], found["annual_maximum"]) == (30, 30)
    # When a time names the end of its step, the first step is of the day before, so the first
    # whole year begins one step later and the second one still ends within the record.
    shifted = measures(folder, ["basin_outlet"], plan(time_label="end"))["places"][0]
    assert shifted["annual_maximum"] == pytest.approx((99 + 30) / 2)


def test_whole_years_in_hours() -> None:
    step = timedelta(hours=6)
    begins = [datetime(2000, 12, 31) + step * n for n in range(4 * (1 + 365) + 2)]
    assert whole_years(begins, step, 1) == [(4, 4 + 4 * 365)]
    assert whole_years(begins[:-3], step, 1) == []


def test_scores_by_hand() -> None:
    # Measured 1, 2, 3 and a gap. The simulation is always 1 too high.
    found = scores([2, 3, 4, 50], [1, 2, 3, -1])
    assert found == {"nse": pytest.approx(1 - 3 / 2), "kge": pytest.approx(0.5)}
    assert scores([1, 2], [3, 3]) is None


def test_impossible_flow_and_a_warm_up_without_end(tmp_path: Path) -> None:
    folder = output(tmp_path, [1.0] * 20)
    with pytest.raises(SolverError, match="warm-up"):
        measures(folder, ["basin_outlet"], plan(warmup_days=365))
    (folder / "run.json").write_text(json.dumps({"dt_hours": 24, "flow_possible": False}))
    with pytest.raises(SolverError, match="impossible"):
        measures(folder, ["basin_outlet"], plan())


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"sets": [[1.0], [1.0, 2.0]]}, "one value for each"),
        ({"parameters": ["ki", "ki"], "sets": [[1.0, 2.0]]}, "named twice"),
        ({"sets": []}, "at least 1"),
        ({"sets": [[float("nan")]]}, "finite"),
    ],
)
def test_wrong_sets(changes: dict, message: str) -> None:
    given = {"parameters": ["ki"], "sets": [[1.0]]} | changes
    with pytest.raises(ValidationError, match=message):
        Options.model_validate({"ensemble": given})

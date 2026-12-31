"""A value over time at one place, from a CSV file with the columns time and value.

Between two rows the value changes in a straight line. rffm-backend-api checks an uploaded file by
the same rules before a run (``boundaryfiles.py`` there), and one of its tests compares the two.
"""

import csv
import io
import math
import re
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .inflow import FloodError

COLUMNS = ["time", "value"]
# Without a time zone: times follow the clock of the input data.
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2})?")
NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")


@dataclass(frozen=True)
class Series:
    times: list[datetime]
    values: list[float]

    def at(self, time: datetime) -> float:
        """The value at a time from the first to the last row."""
        after = bisect_right(self.times, time)
        if after == len(self.times):
            return self.values[-1]
        first, last = self.times[after - 1], self.times[after]
        share = (time - first) / (last - first)
        return self.values[after - 1] * (1 - share) + self.values[after] * share

    def during(self, start: datetime, stop: datetime) -> "Series":
        """The part between two times, with a row at both."""
        inner = [
            (time, value)
            for time, value in zip(self.times, self.values, strict=True)
            if start < time < stop
        ]
        rows = [(start, self.at(start)), *inner, (stop, self.at(stop))]
        return Series([time for time, _ in rows], [value for _, value in rows])

    def sums(self, times: list[datetime]) -> list[float]:
        """For each time, value x seconds from the first row until then. The times go up."""
        total, row, sums = 0.0, 0, []
        for time in times:
            while row + 1 < len(self.times) and self.times[row + 1] <= time:
                seconds = (self.times[row + 1] - self.times[row]).total_seconds()
                total += (self.values[row] + self.values[row + 1]) / 2 * seconds
                row += 1
            seconds = (time - self.times[row]).total_seconds()
            sums.append(total + (self.values[row] + self.at(time)) / 2 * seconds)
        return sums


def constant(value: float, start: datetime, stop: datetime) -> Series:
    return Series([start, stop], [value, value])


def read_series(path: Path, name: str, lowest: float = -math.inf) -> Series:
    """``name`` is what the person calls the file. The first mistake stops the reading."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError as problem:
        raise FloodError(f"Cannot read {name}: {problem.strerror}.") from None
    except UnicodeDecodeError:
        raise FloodError(f"{name} is not a text file in UTF-8.") from None
    times: list[datetime] = []
    values: list[float] = []
    rows = csv.reader(io.StringIO(text, newline=""))
    try:
        if [cell.strip().lower() for cell in next(rows, [])] != COLUMNS:
            raise FloodError(f'The first line of {name} must be "time,value".')
        for row in rows:
            if not any(cell.strip() for cell in row):
                continue
            where = f"{name}, line {rows.line_num}"
            if len(row) != len(COLUMNS):
                raise FloodError(f"{where}: there must be one time and one value.")
            time, value = _time(row[0].strip()), row[1].strip()
            if time is None:
                raise FloodError(f"{where}: the time must look like 2021-07-14T06:00.")
            if times and time <= times[-1]:
                raise FloodError(f"{where}: the time is not after the one before.")
            if not NUMBER.fullmatch(value) or not math.isfinite(float(value)):
                raise FloodError(f"{where}: the value must be a number, such as 12.5.")
            if float(value) < lowest:
                raise FloodError(f"{where}: the value must not be below {lowest:g}.")
            times.append(time)
            values.append(float(value))
    except csv.Error:
        raise FloodError(f"{name} is not a CSV file.") from None
    if len(times) < 2:
        raise FloodError(f"{name} needs at least two rows with a time and a value.")
    return Series(times, values)


def _time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if TIME.fullmatch(text) else None
    except ValueError:
        return None

"""Shared helpers for the tests: one start time, the sample data and builders of series.

Import them as `from tests.helpers import make_series, START`, so the tests work both with
`python run_tests.py` and with `python -m unittest`.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aquamonitor.domain import Observation, Series

DATA_DIR = Path(__file__).resolve().parent / "data"
SAMPLE = DATA_DIR / "usgs_sample.json"  # a real USGS response for site 01646500

START = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)


def make_timestamps(count: int, step_minutes: int = 5) -> list[datetime]:
    """Return `count` timestamps from START, `step_minutes` apart."""
    return [START + timedelta(minutes=step_minutes * i) for i in range(count)]


def make_obs(minutes: int, value: float | None, sensor_id: str = "S1") -> Observation:
    """Return an observation `minutes` after START; a value of None is a gap."""
    return Observation(START + timedelta(minutes=minutes), sensor_id, value)


def make_series(points: list[tuple[int, float | None]], sensor_id: str = "S1") -> Series:
    """Build a Series from (minutes after START, value) pairs."""
    return Series(sensor_id, [make_obs(minutes, value, sensor_id) for minutes, value in points])

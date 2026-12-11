import dataclasses
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from aquamonitor.dataio import ParseError
from aquamonitor.domain import HydroError, Observation, Series
from aquamonitor.infra import AppConfig
from aquamonitor.services import (
    ForecastResult,
    LoadedSeries,
    build_report,
    fetch_to_file,
    load_series,
    make_level_gauge,
    run_forecast,
)

SAMPLE = Path(__file__).parent / "data" / "usgs_sample.json"


class TestLoadSeries(unittest.TestCase):
    """Tests for load_series file reading, cleaning and sensor selection."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_loads_single_sensor_from_usgs_sample(self) -> None:
        loaded = load_series(str(SAMPLE))

        self.assertIsInstance(loaded, LoadedSeries)
        self.assertEqual(loaded.series.sensor_id, "USGS-01646500-00065")
        self.assertEqual(len(loaded.series), 48)
        self.assertEqual(loaded.sensors, ["USGS-01646500-00065"])
        self.assertEqual(loaded.rejected, [])

    def test_loads_log_file_and_records_rejected_outliers(self) -> None:
        log_text = "\n".join([
            "2026-10-18 12:00:00 | 01646500 | 1.10 | A",
            "2026-10-18 12:05:00 | 01646500 | 1.12 | A",
            "2026-10-18 12:10:00 | 01646500 | 999.0 | P",
        ])
        path = self.write("station.log", log_text)

        loaded = load_series(path)

        self.assertEqual(loaded.series.sensor_id, "USGS-01646500-00065")
        self.assertEqual(len(loaded.series), 2)
        self.assertEqual(len(loaded.rejected), 1)

    def test_multiple_sensors_require_explicit_choice(self) -> None:
        payload = {
            "features": [
                {
                    "type": "Feature",
                    "properties": {
                        "monitoring_location_id": "USGS-01646500",
                        "parameter_code": "00065",
                        "time": "2026-10-18T12:00:00+00:00",
                        "value": "3.0",
                        "unit_of_measure": "ft",
                    },
                },
                {
                    "type": "Feature",
                    "properties": {
                        "monitoring_location_id": "USGS-01646500",
                        "parameter_code": "00010",
                        "time": "2026-10-18T12:00:00+00:00",
                        "value": "15.0",
                        "unit_of_measure": "degC",
                    },
                },
            ]
        }
        path = self.write("multi.json", json.dumps(payload))

        with self.assertRaisesRegex(HydroError, "several sensors"):
            load_series(path)

        chosen = load_series(path, sensor_id="USGS-01646500-00010")
        self.assertEqual(chosen.series.sensor_id, "USGS-01646500-00010")
        self.assertEqual(chosen.sensors, ["USGS-01646500-00010", "USGS-01646500-00065"])

        with self.assertRaisesRegex(HydroError, "not found"):
            load_series(path, sensor_id="USGS-UNKNOWN")

    def test_rejects_empty_or_unsupported_file(self) -> None:
        empty_path = self.write("empty.json", "   ")
        txt_path = self.write("data.txt", "hello")
        no_obs_path = self.write("none.json", '{"features": []}')

        with self.assertRaises(ParseError):
            load_series(empty_path)
        with self.assertRaises(ParseError):
            load_series(txt_path)
        with self.assertRaises(HydroError):
            load_series(no_obs_path)


class TestFetchForecastAndReport(unittest.TestCase):
    """Tests for fetch_to_file, run_forecast, build_report and ForecastResult."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_fetch_to_file_writes_json_and_returns_count(self) -> None:
        sample_text = SAMPLE.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = os.path.join(tmp_dir, "fetched.json")
            with patch("aquamonitor.services.fetch_usgs_json", return_value=sample_text) as mock_fetch:
                count = fetch_to_file("01646500", period="P2D", out_path=out_path)

            mock_fetch.assert_called_once_with("01646500", period="P2D")
            self.assertEqual(count, 48)
            with open(out_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), sample_text)

    def test_run_forecast_returns_result_with_metrics(self) -> None:
        loaded = load_series(str(SAMPLE))
        result = run_forecast(loaded.series, horizon_hours=1.0)

        self.assertIsInstance(result, ForecastResult)
        self.assertEqual(result.sensor_id, "USGS-01646500-00065")
        self.assertEqual(result.model, "naive")
        self.assertEqual(len(result.values), 12)
        self.assertEqual(len(result.timestamps), 12)
        self.assertIsNotNone(result.metrics)
        assert result.metrics is not None
        self.assertIn("RMSE", result.metrics)
        assert result.lower is not None and result.upper is not None
        self.assertEqual(len(result.lower), len(result.values))
        self.assertEqual(len(result.upper), len(result.values))
        for lower, predicted, upper in zip(result.lower, result.values, result.upper):
            self.assertLessEqual(lower, predicted)
            self.assertLessEqual(predicted, upper)

    def test_run_forecast_short_series_sets_metrics_to_none(self) -> None:
        loaded = load_series(str(SAMPLE))
        result = run_forecast(loaded.series, horizon_hours=12.0)

        self.assertIsNone(result.metrics)
        self.assertIsNone(result.lower)
        self.assertIsNone(result.upper)
        self.assertEqual(len(result.values), 144)

    def test_run_forecast_rejects_bad_horizon_or_model(self) -> None:
        loaded = load_series(str(SAMPLE))
        for bad_horizon in (0, -2.0, True):
            with self.subTest(bad_horizon), self.assertRaises(ValueError):
                run_forecast(loaded.series, horizon_hours=bad_horizon)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            run_forecast(loaded.series, horizon_hours=1.0, model="unknown")

    def test_build_report_returns_formatted_table(self) -> None:
        loaded = load_series(str(SAMPLE))
        report = build_report(loaded.series, period="day")

        self.assertIn("SUMMARY REPORT FOR SENSOR: USGS-01646500-00065 (DAY)", report)

    def test_forecast_result_is_frozen_and_validates_bounds(self) -> None:
        start = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)
        stamps = [start, start + timedelta(minutes=5)]
        res = ForecastResult("S1", "naive", stamps, [1.0, 1.1], lower=[0.9, 1.0], upper=[1.1, 1.2])

        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(res, "model", "other")

        with self.assertRaises(HydroError):
            ForecastResult("S1", "naive", stamps, [1.0])
        with self.assertRaises(HydroError):
            ForecastResult("S1", "naive", stamps, [1.0, 1.1], lower=[1.2, 1.0], upper=[1.1, 1.2])


class TestMakeLevelGauge(unittest.TestCase):
    """level_range from the configuration reaches LevelGauge."""

    def test_gauge_gets_level_range_from_config(self) -> None:
        config = AppConfig(level_range=(0.0, 5.0))
        gauge = make_level_gauge("L-01", config.level_range)

        self.assertEqual(gauge.sensor_id, "L-01")
        self.assertEqual(gauge.level_range, (0.0, 5.0))

    def test_default_config_gives_gauge_without_range(self) -> None:
        self.assertIsNone(make_level_gauge("L-01", AppConfig().level_range).level_range)


if __name__ == "__main__":
    unittest.main()
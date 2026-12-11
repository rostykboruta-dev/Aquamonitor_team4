import dataclasses
import json
import math
import unittest
from datetime import datetime, timezone, timedelta
from typing import get_args
from aquamonitor.domain import (
    SCHEMA_VERSION,
    ForecastResult,
    Period,
    Sensor,
    LevelGauge,
    RainGauge,
    TemperatureSensor,
    SensorError,
    CalibrationError,
    MissingDataError,
    Observation,
    Series,
    HydroError,
    Station,
    Basin,
    convert_units,
    AlertEvent,
    AlertLevel,
    Threshold,
    ThresholdError,
)
from tests.helpers import START as SERIES_START, make_series


class TestSensors(unittest.TestCase):
    """Test suite for verifying sensor validation and calibration."""

    def test_empty_sensor_id_raises_sensor_error(self) -> None:
        """Verify that SensorError is raised when sensor_id is empty."""
        with self.assertRaises(SensorError):
            Sensor(sensor_id="", name="Level Sensor", unit="m")

    def test_invalid_calibration_offset_type_raises_calibration_error(self) -> None:
        """Verify that CalibrationError is raised for non-numeric offsets (string and bool)."""
        # Case 1: String instead of number
        with self.assertRaises(CalibrationError):
            Sensor(
                sensor_id="S-01",
                name="Sensor",
                unit="m",
                calibration_offset="abc",  # Intentional type error
            )

        # Case 2: Boolean value (edge case)
        with self.assertRaises(CalibrationError):
            Sensor(
                sensor_id="S-02",
                name="Sensor",
                unit="m",
                calibration_offset=True,  # Intentional type error
            )

    def test_apply_calibration_correct_calculation(self) -> None:
        """Verify the correct application of the calibration offset."""
        sensor = Sensor(
            sensor_id="S-01",
            name="Level Sensor",
            unit="m",
            calibration_offset=0.5,
        )
        self.assertAlmostEqual(sensor.apply_calibration(10.0), 10.5)

    def test_invalid_max_depth_raises_sensor_error(self) -> None:
        """Verify that SensorError is raised for LevelGauge when max_depth <= 0."""
        # Zero value
        with self.assertRaises(SensorError):
            LevelGauge(sensor_id="L-01", max_depth=0)

        # Negative value
        with self.assertRaises(SensorError):
            LevelGauge(sensor_id="L-02", max_depth=-5.0)

    def test_apply_calibration_non_numeric_raw_value_raises_sensor_error(self) -> None:
        """Verify that SensorError is raised when passing an invalid raw_value."""
        sensor = Sensor(sensor_id="S-01", name="Sensor", unit="m")
        with self.assertRaises(SensorError):
            sensor.apply_calibration("abc")  # Intentional type error

    def test_subclasses_default_values(self) -> None:
        """Verify default values for sensor subclasses."""
        rain_sensor = RainGauge(sensor_id="R-01")
        temp_sensor = TemperatureSensor(sensor_id="T-01")
        level_sensor = LevelGauge(sensor_id="L-01")

        self.assertEqual(rain_sensor.unit, "mm")
        self.assertEqual(temp_sensor.unit, "degC")
        self.assertEqual(level_sensor.unit, "m")
        self.assertEqual(level_sensor.max_depth, 15.0)


class TestObservation(unittest.TestCase):

    def setUp(self) -> None:
        self.now = datetime.now(timezone.utc)
        self.sensor_id = "L-01"

    def test_observation_creation_and_float_conversion(self) -> None:
        """Verify successful observation creation and int-to-float conversion."""
        obs = Observation(self.now, self.sensor_id, 10)
        self.assertEqual(obs.value, 10.0)
        self.assertFalse(obs.is_missing())

    def test_observation_with_none_value(self) -> None:
        """Verify observation creation with a missing value."""
        obs = Observation(self.now, self.sensor_id, None)
        self.assertIsNone(obs.value)
        self.assertTrue(obs.is_missing())

    def test_invalid_value_type_raises_error(self) -> None:
        """Verify that SensorError is raised when passing an invalid value type."""
        with self.assertRaises(SensorError):
            Observation(self.now, self.sensor_id, "invalid")  # Intentional type error

        with self.assertRaises(SensorError):
            Observation(self.now, self.sensor_id, True)  # Intentional type error

    def test_naive_timestamp_raises_error(self) -> None:
        """Verify that SensorError is raised when passing a timezone-naive datetime."""
        naive_dt = datetime.now()
        with self.assertRaises(SensorError):
            Observation(naive_dt, self.sensor_id, 10.0)


class TestObservationIsFrozen(unittest.TestCase):

    def setUp(self) -> None:
        self.now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        self.obs = Observation(self.now, "L-01", 1.5, "Approved")

    def test_equal_fields_make_equal_observations(self) -> None:
        same = Observation(self.now, "L-01", 1.5, "Approved")

        self.assertEqual(self.obs, same)
        self.assertEqual(hash(self.obs), hash(same))
        self.assertEqual(len({self.obs, same}), 1)
        self.assertNotEqual(self.obs, Observation(self.now, "L-01", 1.6, "Approved"))
        self.assertNotEqual(self.obs, Observation(self.now, "L-01", 1.5))

    def test_int_and_float_values_give_equal_observations(self) -> None:
        self.assertEqual(Observation(self.now, "L-01", 2), Observation(self.now, "L-01", 2.0))

    def test_fields_cannot_be_changed(self) -> None:
        for name, value in (("timestamp", self.now + timedelta(hours=1)), ("sensor_id", "L-02"),
                            ("value", 9.9), ("status", None)):
            with self.subTest(name), self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(self.obs, name, value)
        self.assertEqual(self.obs, Observation(self.now, "L-01", 1.5, "Approved"))

    def test_replace_makes_a_checked_copy(self) -> None:
        changed = dataclasses.replace(self.obs, value=2)

        self.assertEqual(changed.value, 2.0)
        self.assertIsInstance(changed.value, float)
        self.assertEqual(self.obs.value, 1.5)

    def test_replace_with_bad_data_raises_sensor_error(self) -> None:
        for changes in ({"value": True}, {"value": "1.5"}, {"timestamp": datetime(2026, 12, 11)},
                        {"sensor_id": ""}, {"status": ""}):
            with self.subTest(changes), self.assertRaises(SensorError):
                dataclasses.replace(self.obs, **changes)

    def test_repr_stays_short(self) -> None:
        self.assertEqual(
            repr(self.obs),
            "Observation(timestamp='2026-12-11T12:00:00+00:00', sensor_id='L-01', "
            "value=1.5, status='Approved')",
        )

    def test_ordering_by_timestamp_and_sensor_id(self) -> None:
        earlier = Observation(self.now, "L-02", 1.0)
        later = Observation(self.now + timedelta(minutes=5), "L-01", 2.0)
        same_time_first_sensor = Observation(self.now, "L-01", 3.0)

        self.assertLess(earlier, later)
        self.assertFalse(later < earlier)
        self.assertFalse(earlier < Observation(self.now, "L-02", 9.9))
        self.assertLess(same_time_first_sensor, earlier)
        self.assertEqual(sorted([later, earlier, same_time_first_sensor]),
                         [same_time_first_sensor, earlier, later])
        with self.assertRaises(TypeError):
            _ = earlier < "2026-12-11"  # type: ignore[operator]

class TestSeries(unittest.TestCase):

    def setUp(self) -> None:
        self.sensor_id = "L-01"
        self.now = datetime.now(timezone.utc)
        self.obs_valid = Observation(self.now, self.sensor_id, 12.5)
        self.obs_missing = Observation(self.now + timedelta(seconds=1), self.sensor_id, None)

    def test_series_add_and_len(self) -> None:
        """Verify adding observations and series length."""
        series = Series(self.sensor_id)
        series.add_observation(self.obs_valid)
        self.assertEqual(len(series), 1)

    def test_mismatched_sensor_id_raises_error(self) -> None:
        """Verify error when adding an observation with a different sensor_id."""
        series = Series("L-01")
        other_obs = Observation(self.now, "L-02", 5.0)
        with self.assertRaises(SensorError):
            series.add_observation(other_obs)

    def test_valid_observations_and_missing_count(self) -> None:
        """Verify valid data filtering and missing data counting."""
        series = Series(self.sensor_id, [self.obs_valid, self.obs_missing])
        self.assertEqual(len(series.get_valid_observations()), 1)
        self.assertEqual(series.count_missing(), 1)

    def test_series_values_and_timestamps(self) -> None:
        """Verify retrieval of value lists (including None) and timestamps."""
        series = Series(self.sensor_id, [self.obs_valid, self.obs_missing])

        self.assertEqual(series.values(), [12.5, None])
        self.assertEqual(series.timestamps(), [self.now, self.now + timedelta(seconds=1)])

    def test_chronology_violation_raises_missing_data_error(self) -> None:
        """Verify that MissingDataError is raised on chronology violation during addition."""
        series = Series(self.sensor_id)
        series.add_observation(self.obs_valid)

        past_obs = Observation(self.now - timedelta(minutes=10), self.sensor_id, 5.0)
        with self.assertRaises(MissingDataError):
            series.add_observation(past_obs)


class TestMeasureAndLevelRange(unittest.TestCase):
    """Week 2: sensor readings, calibration and level range from configuration."""

    def setUp(self) -> None:
        self.now = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)

    def test_measure_applies_calibration_and_keeps_status(self) -> None:
        """measure() returns an observation of this sensor with the offset applied."""
        gauge = LevelGauge("USGS-01646500-00065", calibration_offset=0.1)
        obs = gauge.measure(self.now, 2.9, status="Provisional")

        self.assertEqual(obs.sensor_id, "USGS-01646500-00065")
        self.assertAlmostEqual(obs.value, 3.0)
        self.assertEqual(obs.status, "Provisional")

    def test_measure_keeps_missing_value(self) -> None:
        obs = LevelGauge("L-01", level_range=(0.0, 1.0)).measure(self.now, None)

        self.assertTrue(obs.is_missing())

    def test_real_usgs_levels_pass_configured_range(self) -> None:
        """USGS sample levels (2.86-3.22 ft) become meters and pass the range."""
        gauge = LevelGauge("L-01", level_range=(-2.0, 12.0))
        for feet in (2.86, 3.22):
            with self.subTest(feet):
                obs = gauge.measure(self.now, feet, unit="ft")
                self.assertAlmostEqual(obs.value, feet * 0.3048)
        self.assertEqual(gauge.measure(self.now, 12.0).value, 12.0)

    def test_feet_are_converted_before_calibration(self) -> None:
        """The offset is in meters, so it is added after converting feet."""
        gauge = LevelGauge("L-01", calibration_offset=0.1)

        self.assertAlmostEqual(gauge.measure(self.now, 10.0, unit="ft").value, 3.148)

    def test_rain_inches_are_converted_to_millimeters(self) -> None:
        self.assertAlmostEqual(RainGauge("R-01").measure(self.now, 1.0, unit="in").value, 25.4)

    def test_unknown_unit_raises_sensor_error(self) -> None:
        with self.assertRaises(SensorError):
            LevelGauge("L-01").measure(self.now, 1.0, unit="km")
        with self.assertRaises(SensorError):
            convert_units("3.1", "ft", "m")  # Intentional type error

    def test_same_unit_is_not_converted(self) -> None:
        self.assertEqual(convert_units(2, "m", "m"), 2.0)

    def test_level_outside_range_raises_sensor_error(self) -> None:
        gauge = LevelGauge("L-01", level_range=(0.0, 30.0))
        for value in (-0.1, 30.5):
            with self.subTest(value), self.assertRaises(SensorError):
                gauge.measure(self.now, value)

    def test_invalid_level_range_raises_sensor_error(self) -> None:
        for bad in ((5.0, 1.0), (1.0, 1.0), (0.0,), [0.0, 1.0], (0.0, "10"), (False, 1.0)):
            with self.subTest(bad), self.assertRaises(SensorError):
                LevelGauge("L-01", level_range=bad)  # Intentional type error

    def test_no_range_means_no_check(self) -> None:
        """Without a configured range, max_depth does not reject real data."""
        self.assertEqual(LevelGauge("L-01").measure(self.now, 99.0).value, 99.0)


class TestObservationStatus(unittest.TestCase):

    def setUp(self) -> None:
        self.now = datetime.now(timezone.utc)

    def test_status_is_optional(self) -> None:
        self.assertIsNone(Observation(self.now, "L-01", 1.0).status)
        self.assertEqual(Observation(self.now, "L-01", 1.0, "Approved").status, "Approved")

    def test_invalid_status_raises_sensor_error(self) -> None:
        for bad in ("", 5, True):
            with self.subTest(bad), self.assertRaises(SensorError):
                Observation(self.now, "L-01", 1.0, bad)  # Intentional type error


class TestSeriesIterationAndDuplicates(unittest.TestCase):

    def setUp(self) -> None:
        self.now = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)
        self.data = [Observation(self.now + timedelta(minutes=5 * i), "L-01", float(i))
                     for i in range(3)]

    def test_iteration_yields_observations_in_order(self) -> None:
        series = Series("L-01", self.data)

        self.assertEqual(list(series), self.data)
        self.assertEqual([obs.value for obs in series], [0.0, 1.0, 2.0])

    def test_duplicate_timestamp_raises_missing_data_error(self) -> None:
        series = Series("L-01", self.data)
        with self.assertRaises(MissingDataError):
            series.add_observation(Observation(self.data[-1].timestamp, "L-01", 9.0))

    def test_repr_and_equality(self) -> None:
        series = Series("L-01", self.data)
        same = Series("L-01", list(self.data))
        different_sensor = Series("L-02", [
            Observation(obs.timestamp, "L-02", obs.value) for obs in self.data
        ])
        shorter = Series("L-01", self.data[:2])

        self.assertEqual(repr(series), "Series(sensor_id='L-01', count=3)")
        self.assertEqual(repr(Series("L-01")), "Series(sensor_id='L-01', count=0)")
        self.assertEqual(series, same)
        self.assertNotEqual(series, different_sensor)
        self.assertNotEqual(series, shorter)
        self.assertNotEqual(series, self.data)

    def test_indexing_and_slicing(self) -> None:
        series = Series("L-01", self.data)

        self.assertEqual(series[0], self.data[0])
        self.assertEqual(series[-1], self.data[-1])
        with self.assertRaises(IndexError):
            _ = series[10]

        sliced = series[1:3]
        self.assertIsInstance(sliced, Series)
        self.assertEqual(sliced, Series("L-01", self.data[1:3]))
        self.assertEqual(series[::2], Series("L-01", [self.data[0], self.data[2]]))

        with self.assertRaises(MissingDataError):
            _ = series[::-1]

        for bad_index in (True, False, "0", 1.5):
            with self.subTest(bad_index), self.assertRaises(TypeError):
                _ = series[bad_index]  # type: ignore[index]

class TestStation(unittest.TestCase):

    def test_station_is_a_composition_of_sensors(self) -> None:
        station = Station("USGS-01646500", "Potomac at Little Falls", 38.95, -77.13)
        level = LevelGauge("USGS-01646500-00065")
        temperature = TemperatureSensor("USGS-01646500-00010")
        station.add_sensor(level)
        station.add_sensor(temperature)

        self.assertEqual(len(station), 2)
        self.assertIs(station.get_sensor("USGS-01646500-00065"), level)
        self.assertEqual(station.sensors, [level, temperature])

    def test_duplicate_or_missing_sensor_raises_sensor_error(self) -> None:
        station = Station("S-1", "Station")
        station.add_sensor(RainGauge("R-01"))
        with self.assertRaises(SensorError):
            station.add_sensor(RainGauge("R-01"))
        with self.assertRaises(SensorError):
            station.get_sensor("R-02")
        with self.assertRaises(SensorError):
            station.add_sensor("R-03")  # Intentional type error

    def test_invalid_station_data_raises_hydro_error(self) -> None:
        bad_arguments = [("", "Name"), ("S-1", "  "), ("S-1", "Name", 95.0, 0.0),
                         ("S-1", "Name", 0.0, -181.0), ("S-1", "Name", True, 0.0)]
        for args in bad_arguments:
            with self.subTest(args), self.assertRaises(HydroError):
                Station(*args)


class TestBasin(unittest.TestCase):

    def test_basin_collects_stations(self) -> None:
        basin = Basin("Potomac")
        first, second = Station("S-1", "Upper"), Station("S-2", "Lower")
        basin.add_station(first)
        basin.add_station(second)

        self.assertEqual(len(basin), 2)
        self.assertIs(basin.get_station("S-2"), second)
        self.assertEqual(basin.stations, [first, second])

    def test_invalid_basin_operations_raise_hydro_error(self) -> None:
        basin = Basin("Potomac")
        basin.add_station(Station("S-1", "Upper"))
        with self.assertRaises(HydroError):
            basin.add_station(Station("S-1", "Copy"))
        with self.assertRaises(HydroError):
            basin.get_station("S-9")
        with self.assertRaises(HydroError):
            Basin("")


START = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def make_forecast(**changes: object) -> ForecastResult:
    """A valid three-point forecast with a band; keyword arguments replace its fields."""
    fields: dict[str, object] = {
        "sensor_id": "USGS-01646500-00065",
        "model": "naive",
        "timestamps": [START + timedelta(hours=i) for i in range(1, 4)],
        "values": [1.0, 1.1, 1.2],
        "lower": [0.9, 1.0, 1.05],
        "upper": [1.1, 1.2, 1.35],
        "metrics": {"RMSE": 0.05, "MAE": 0.04},
    }
    fields.update(changes)
    return ForecastResult(**fields)  # type: ignore[arg-type]


class TestForecastResult(unittest.TestCase):

    def test_numbers_become_floats_and_lists_are_copied(self) -> None:
        values = [1, 2, 3]
        result = make_forecast(values=values, lower=None, upper=None, metrics=None)
        values.append(4)

        self.assertEqual(result.values, [1.0, 2.0, 3.0])
        self.assertTrue(all(isinstance(value, float) for value in result.values))
        self.assertIsNone(result.lower)
        self.assertIsNone(result.metrics)

    def test_is_frozen_and_replace_checks_again(self) -> None:
        result = make_forecast()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(result, "model", "ar")

        self.assertEqual(dataclasses.replace(result, model="ar").model, "ar")
        with self.assertRaises(HydroError):
            dataclasses.replace(result, values=[1.0])

    def test_equal_fields_make_equal_results(self) -> None:
        self.assertEqual(make_forecast(), make_forecast())
        self.assertNotEqual(make_forecast(), make_forecast(model="ar"))

    def test_lists_of_different_length_raise_hydro_error(self) -> None:
        cases = {"values": {"values": [1.0, 1.1]},
                 "lower": {"lower": [0.9, 1.0]},
                 "upper": {"upper": [1.1, 1.2, 1.3, 1.4]}}
        for name, changes in cases.items():
            with self.subTest(name), self.assertRaises(HydroError):
                make_forecast(**changes)

    def test_lower_above_upper_raises_hydro_error(self) -> None:
        with self.assertRaisesRegex(HydroError, "point 1"):
            make_forecast(lower=[0.9, 1.3, 1.05])

    def test_one_bound_without_the_other_raises_hydro_error(self) -> None:
        for changes in ({"lower": None}, {"upper": None}):
            with self.subTest(changes), self.assertRaises(HydroError):
                make_forecast(**changes)

    def test_bad_data_raises_hydro_error(self) -> None:
        naive = [datetime(2026, 12, 11, hour) for hour in (1, 2, 3)]
        backwards = [START + timedelta(hours=i) for i in (3, 2, 1)]
        cases = {
            "empty sensor_id": {"sensor_id": ""},
            "model not a string": {"model": None},
            "no points": {"timestamps": [], "values": [], "lower": None, "upper": None},
            "timestamps not a list": {"timestamps": tuple(make_forecast().timestamps)},
            "naive time": {"timestamps": naive},
            "times do not increase": {"timestamps": backwards},
            "NaN value": {"values": [1.0, math.nan, 1.2]},
            "infinite bound": {"upper": [1.1, math.inf, 1.35]},
            "missing value": {"values": [1.0, None, 1.2]},
            "bool value": {"values": [1.0, True, 1.2]},
            "text value": {"values": [1.0, "1.1", 1.2]},
            "metrics not a dict": {"metrics": [0.05]},
            "metric not a number": {"metrics": {"RMSE": "small"}},
        }
        for name, changes in cases.items():
            with self.subTest(name), self.assertRaises(HydroError):
                make_forecast(**changes)

    def test_metrics_may_be_nan(self) -> None:
        result = make_forecast(metrics={"MAPE": math.nan, "R2": 0.9})

        self.assertTrue(math.isnan(result.metrics["MAPE"]))


class TestToDictFromDict(unittest.TestCase):

    def setUp(self) -> None:
        self.series = Series("L-01", [
            Observation(START, "L-01", 1.0, "Approved"),
            Observation(START + timedelta(minutes=15), "L-01", None),
            Observation(START + timedelta(minutes=30), "L-01", 1.5, "Provisional"),
        ])

    def test_observation_round_trip(self) -> None:
        for obs in self.series:
            data = obs.to_dict()
            copy = Observation.from_dict(data)
            with self.subTest(data):
                self.assertEqual(copy.to_dict(), data)
                self.assertEqual(copy.timestamp, obs.timestamp)

        self.assertEqual(
            self.series.to_dict()["observations"][0],
            {"schema_version": 1, "timestamp": "2026-12-11T12:00:00+00:00",
             "sensor_id": "L-01", "value": 1.0, "status": "Approved"},
        )

    def test_series_round_trip(self) -> None:
        copy = Series.from_dict(self.series.to_dict())

        self.assertEqual(copy.sensor_id, "L-01")
        self.assertEqual(copy.values(), [1.0, None, 1.5])
        self.assertEqual(copy.timestamps(), self.series.timestamps())

    def test_forecast_round_trip_through_json(self) -> None:
        result = make_forecast()
        text = json.dumps(result.to_dict())

        self.assertEqual(ForecastResult.from_dict(json.loads(text)), result)

    def test_forecast_without_band_and_metrics(self) -> None:
        result = make_forecast(lower=None, upper=None, metrics=None)
        data = result.to_dict()
        for key in ("lower", "upper", "metrics"):
            del data[key]

        self.assertEqual(ForecastResult.from_dict(data), result)

    def test_every_dict_carries_the_schema_version(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 1)
        for data in (Observation(START, "L-01", 1.0).to_dict(), self.series.to_dict(),
                     make_forecast().to_dict()):
            with self.subTest(data):
                self.assertEqual(data["schema_version"], 1)

    def test_unknown_schema_version_raises_hydro_error(self) -> None:
        samples = {Observation: Observation(START, "L-01", 1.0).to_dict(),
                   Series: self.series.to_dict(),
                   ForecastResult: make_forecast().to_dict()}
        for cls, data in samples.items():
            for version in (2, 0, "1", 1.0, True, None):
                with self.subTest(cls=cls.__name__, version=version), \
                        self.assertRaisesRegex(HydroError, "schema_version"):
                    cls.from_dict({**data, "schema_version": version})
            without = {key: value for key, value in data.items() if key != "schema_version"}
            with self.subTest(cls=cls.__name__, version="missing"), \
                    self.assertRaises(HydroError):
                cls.from_dict(without)

    def test_broken_dict_raises_hydro_error(self) -> None:
        obs = Observation(START, "L-01", 1.0).to_dict()
        forecast = make_forecast().to_dict()
        cases = {
            "not a dict": (Observation, [obs]),
            "no timestamp": (Observation, {k: v for k, v in obs.items() if k != "timestamp"}),
            "time not ISO": (Observation, {**obs, "timestamp": "11.12.2026 12:00"}),
            "time not a string": (Observation, {**obs, "timestamp": 1765454400}),
            "naive time": (Observation, {**obs, "timestamp": "2026-12-11T12:00:00"}),
            "observations not a list": (Series, {**self.series.to_dict(), "observations": {}}),
            "observation of another sensor": (Series, {**self.series.to_dict(), "sensor_id": "X"}),
            "no values": (ForecastResult, {k: v for k, v in forecast.items() if k != "values"}),
            "timestamps not a list": (ForecastResult, {**forecast, "timestamps": "2026-12-11"}),
            "lower above upper": (ForecastResult, {**forecast, "lower": [2.0, 2.0, 2.0]}),
        }
        for name, (cls, data) in cases.items():
            with self.subTest(name), self.assertRaises(HydroError):
                cls.from_dict(data)  # type: ignore[attr-defined]


class TestPeriod(unittest.TestCase):

    def test_period_lists_the_report_periods(self) -> None:
        self.assertEqual(get_args(Period), ("day", "week", "month"))


class TestThreshold(unittest.TestCase):
    """Week 6: the alarm model - AlertLevel, Threshold.evaluate and AlertEvent."""

    def setUp(self) -> None:
        self.threshold = Threshold(watch=2.0, warning=3.0, danger=4.0)

    def test_level_of_each_value(self) -> None:
        cases = [(None, AlertLevel.NORMAL), (1.99, AlertLevel.NORMAL), (2.0, AlertLevel.WATCH),
                 (2.99, AlertLevel.WATCH), (3.0, AlertLevel.WARNING), (4.0, AlertLevel.DANGER),
                 (100.0, AlertLevel.DANGER)]
        for value, level in cases:
            with self.subTest(value):
                self.assertEqual(self.threshold.level_of(value), level)
        self.assertLess(AlertLevel.WATCH, AlertLevel.DANGER)

    def test_evaluate_groups_episodes_and_keeps_the_peak(self) -> None:
        series = make_series([(0, 1.0), (5, 2.5), (10, None), (15, 2.8), (20, 3.5),
                              (25, 4.2), (30, 3.9), (35, 1.0), (40, 2.0)])

        events = self.threshold.evaluate(series)

        minute = lambda m: SERIES_START + timedelta(minutes=m)  # noqa: E731
        self.assertEqual(events, [
            AlertEvent("S1", AlertLevel.WATCH, minute(5), minute(15), 2.8),  # the gap does not split it
            AlertEvent("S1", AlertLevel.WARNING, minute(20), minute(20), 3.5),
            AlertEvent("S1", AlertLevel.DANGER, minute(25), minute(25), 4.2),
            AlertEvent("S1", AlertLevel.WARNING, minute(30), minute(30), 3.9),
            AlertEvent("S1", AlertLevel.WATCH, minute(40), minute(40), 2.0),
        ])

    def test_calm_series_has_no_events(self) -> None:
        self.assertEqual(self.threshold.evaluate(make_series([(0, 1.0), (5, None), (10, 1.5)])), [])
        self.assertEqual(self.threshold.evaluate(Series("S1")), [])

    def test_bad_limits_raise_threshold_error(self) -> None:
        bad_limits = [(3.0, 2.0, 4.0), (2.0, 2.0, 4.0), (2.0, 3.0, 3.0), (True, 3.0, 4.0),
                      ("2", 3.0, 4.0), (math.nan, 3.0, 4.0), (2.0, 3.0, math.inf)]
        for limits in bad_limits:
            with self.subTest(limits), self.assertRaises(ThresholdError):
                Threshold(*limits)  # type: ignore[arg-type]
        self.assertTrue(issubclass(ThresholdError, HydroError))

    def test_threshold_is_a_frozen_value(self) -> None:
        threshold = Threshold(2, 3, 4)

        self.assertEqual(threshold, Threshold(2.0, 3.0, 4.0))
        self.assertIsInstance(threshold.watch, float)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            threshold.danger = 10.0  # type: ignore[misc]



class TestWeek7Fixes(unittest.TestCase):
    """Week 7 (role A): Threshold serialization, clear error for a reversed slice, <= and >=."""

    def setUp(self) -> None:
        self.earlier = Observation(SERIES_START, "S1", 1.0)
        self.same_time = Observation(SERIES_START, "S1", 2.0)  # same moment, other value
        self.later = Observation(SERIES_START + timedelta(hours=1), "S1", 0.5)

    def test_threshold_survives_a_round_trip_through_json(self) -> None:
        threshold = Threshold(watch=1, warning=2.5, danger=4)

        data = json.loads(json.dumps(threshold.to_dict()))

        self.assertEqual(data, {"schema_version": SCHEMA_VERSION,
                                "watch": 1.0, "warning": 2.5, "danger": 4.0})
        self.assertEqual(Threshold.from_dict(data), threshold)

    def test_bad_threshold_data_raises_hydro_error(self) -> None:
        good = Threshold(1.0, 2.0, 3.0).to_dict()
        cases = [
            [1.0, 2.0, 3.0],                                   # not a dict
            {**good, "schema_version": 2},                     # unknown version
            {k: v for k, v in good.items() if k != "danger"},  # missing limit
        ]
        for data in cases:
            with self.subTest(data), self.assertRaises(HydroError):
                Threshold.from_dict(data)  # type: ignore[arg-type]
        for bad in ({**good, "watch": 5.0}, {**good, "danger": "high"}):
            with self.subTest(bad), self.assertRaises(ThresholdError):
                Threshold.from_dict(bad)

    def test_reversed_slice_explains_what_to_do(self) -> None:
        series = make_series([(5 * i, float(i)) for i in range(5)])

        with self.assertRaises(MissingDataError) as caught:
            _ = series[::-1]

        self.assertIn("negative step", str(caught.exception))
        self.assertIn("list(series)[::-1]", str(caught.exception))
        self.assertEqual(len(series[3:2:-1]), 1)  # one observation has no order to break

    def test_less_or_equal_and_greater_or_equal_follow_time(self) -> None:
        self.assertTrue(self.earlier <= self.later)
        self.assertTrue(self.later >= self.earlier)
        self.assertFalse(self.later <= self.earlier)
        self.assertTrue(self.later > self.earlier)
        self.assertEqual(max([self.later, self.earlier]), self.later)

    def test_same_time_is_neither_earlier_nor_later(self) -> None:
        """Order uses time and sensor only, even though the values differ (so == is False)."""
        a, b = self.earlier, self.same_time

        self.assertNotEqual(a, b)
        self.assertEqual((a < b, a > b, b > a), (False, False, False))
        self.assertTrue(a <= b and a >= b)

    def test_comparing_with_another_type_raises_type_error(self) -> None:
        for op in ("__le__", "__ge__", "__gt__"):
            with self.subTest(op):
                self.assertIs(getattr(self.earlier, op)(1.0), NotImplemented)
        with self.assertRaises(TypeError):
            _ = self.earlier <= 1.0  # type: ignore[operator]

if __name__ == "__main__":
    unittest.main()
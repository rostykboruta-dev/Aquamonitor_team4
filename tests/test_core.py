import math
import random
import unittest

from datetime import timedelta
from unittest import mock

from aquamonitor import core
from aquamonitor.core import (
    FORECASTERS,
    evaluate_forecast,
    walk_forward,
    calculate_metrics,
    forecast_timestamps,
    get_forecaster,
    hours_to_steps,
    interpolation_error,
    linear_interpolate,
    moving_average,
    moving_average_pure,
    moving_median,
    moving_median_pure,
    moving_std,
    moving_std_pure,
    naive_forecast,
    nearest_interpolate,
)
from aquamonitor.dataio import parse_usgs_json
from aquamonitor.domain import MissingDataError, Series
from tests.helpers import SAMPLE, START, make_series, make_timestamps


class TestRollingStats(unittest.TestCase):
    """Tests for rolling statistics with hand-calculated values."""

    def test_moving_average_values(self) -> None:
        """Moving average uses partial windows at the start of the series."""
        self.assertEqual(
            moving_average([1, 2, 3, 4, 5], 3), [1.0, 1.5, 2.0, 3.0, 4.0]
        )

    def test_moving_median_odd_and_even_windows(self) -> None:
        """Moving median handles odd and even window lengths."""
        self.assertEqual(
            moving_median([5, 1, 3, 2, 4], 3), [5.0, 3.0, 3.0, 2.0, 3.0]
        )
        self.assertEqual(moving_median([1, 2, 3, 4], 4)[-1], 2.5)

    def test_moving_std_sample_formula(self) -> None:
        """Moving std uses N - 1 and returns 0.0 for a single-point window."""
        result = moving_std([1, 3], 2)
        self.assertEqual(result[0], 0.0)
        self.assertAlmostEqual(result[1], math.sqrt(2))
        self.assertAlmostEqual(
            moving_std([2, 4, 4, 4, 5, 5, 7, 9], 8)[-1], 2.138089935
        )

    def test_result_length_equals_input_length(self) -> None:
        """Every function returns one value per input value."""
        data = [1.0, 2.0, 3.0, 4.0, 5.0]
        for func in (moving_average, moving_median, moving_std):
            self.assertEqual(len(func(data, 3)), len(data))
            self.assertEqual(len(func(data, 10)), len(data))

    def test_window_one_returns_same_values(self) -> None:
        """A window of one leaves average and median unchanged."""
        self.assertEqual(moving_average([3, 1, 2], 1), [3.0, 1.0, 2.0])
        self.assertEqual(moving_median([3, 1, 2], 1), [3.0, 1.0, 2.0])

    def test_invalid_window_raises_value_error(self) -> None:
        """Non-positive, boolean or non-integer window is rejected."""
        for bad in (0, -1, True, 2.5):
            with self.assertRaises(ValueError):
                moving_average([1, 2, 3], bad)

    def test_empty_values_raise_value_error(self) -> None:
        """An empty series is rejected."""
        for func in (moving_average, moving_median, moving_std):
            with self.assertRaises(ValueError):
                func([], 3)

    def test_non_numeric_values_raise_type_error(self) -> None:
        """None and strings inside the series are rejected."""
        with self.assertRaises(TypeError):
            moving_median([1.0, None, 3.0], 2)
        with self.assertRaises(TypeError):
            moving_std([1.0, "a", 3.0], 2)


class TestRollingNumpy(unittest.TestCase):
    """The NumPy rolling statistics give the same result as the pure Python ones."""

    PAIRS = (
        (moving_average, moving_average_pure),
        (moving_median, moving_median_pure),
        (moving_std, moving_std_pure),
    )

    def assertSameSeries(self, actual: list[float], expected: list[float]) -> None:
        self.assertEqual(len(actual), len(expected))
        for got, want in zip(actual, expected):
            self.assertTrue(math.isclose(got, want, rel_tol=1e-9, abs_tol=1e-9), (got, want))

    def test_pure_versions_keep_the_hand_calculated_values(self) -> None:
        """The reference versions behave as before the vectorization."""
        self.assertEqual(moving_average_pure([1, 2, 3, 4, 5], 3), [1.0, 1.5, 2.0, 3.0, 4.0])
        self.assertEqual(moving_median_pure([5, 1, 3, 2, 4], 3), [5.0, 3.0, 3.0, 2.0, 3.0])
        self.assertEqual(moving_std_pure([1, 3], 2)[0], 0.0)

    def test_matches_pure_python_on_random_data(self) -> None:
        """Short, long, tiny and huge windows, including a window longer than the series."""
        for size in (1, 2, 3, 10, 57, 300):
            for window in (1, 2, 3, 4, 5, 10, 49, 50, 400):
                rnd = random.Random(size * 1000 + window)
                values = [rnd.uniform(-100, 100) for _ in range(size)]
                for fast, pure in self.PAIRS:
                    with self.subTest(func=fast.__name__, size=size, window=window):
                        self.assertSameSeries(fast(values, window), pure(values, window))

    def test_start_of_the_series_with_non_zero_values(self) -> None:
        """Partial windows must not be affected by the padding: a constant series stays constant."""
        values = [100.0] * 20
        for window in (1, 3, 7, 20, 50):
            with self.subTest(window=window):
                self.assertEqual(moving_average(values, window), values)
                self.assertEqual(moving_median(values, window), values)
                self.assertEqual(moving_std(values, window), [0.0] * 20)

    def test_start_of_the_series_with_large_offset(self) -> None:
        """Shifting the series by a constant shifts average and median and keeps std."""
        rnd = random.Random(7)
        base = [rnd.uniform(-1, 1) for _ in range(60)]
        shifted = [x + 1000.0 for x in base]
        for window in (3, 8, 30):
            with self.subTest(window=window):
                self.assertSameSeries(
                    moving_average(shifted, window),
                    [x + 1000.0 for x in moving_average(base, window)],
                )
                self.assertSameSeries(
                    moving_median(shifted, window),
                    [x + 1000.0 for x in moving_median(base, window)],
                )
                self.assertSameSeries(moving_std(shifted, window), moving_std(base, window))

    def test_result_is_a_list_of_python_floats(self) -> None:
        """Input and output stay plain lists; no NumPy types leak out."""
        for fast, _ in self.PAIRS:
            result = fast([1, 2, 3, 4.5], 2)
            with self.subTest(func=fast.__name__):
                self.assertIs(type(result), list)
                self.assertTrue(all(type(x) is float for x in result))

    def test_integers_and_mixed_numbers(self) -> None:
        values = [1, 2, 3, 4.5, 10, -7, 0, 3]
        for fast, pure in self.PAIRS:
            with self.subTest(func=fast.__name__):
                self.assertSameSeries(fast(values, 3), pure(values, 3))

    def test_input_list_is_not_modified(self) -> None:
        values = [3.0, 1.0, 2.0, 5.0]
        for fast, _ in self.PAIRS:
            fast(values, 3)
        self.assertEqual(values, [3.0, 1.0, 2.0, 5.0])

    def test_many_small_blocks_give_the_same_result(self) -> None:
        """Blocks that split the series, also inside the start of the series."""
        rnd = random.Random(1)
        values = [rnd.random() for _ in range(300)]
        with mock.patch.object(core, "_BLOCK_ELEMENTS", 40):
            for window in (1, 4, 7, 25):
                for fast, pure in self.PAIRS:
                    with self.subTest(func=fast.__name__, window=window):
                        self.assertSameSeries(fast(values, window), pure(values, window))

    def test_errors_are_the_same_as_in_pure_python(self) -> None:
        """Same exception type and message for every kind of bad input."""
        bad_inputs = (
            ([1.0], 0), ([1.0], -1), ([1.0], True), ([1.0], 2.5), ([], 3),
            ([1.0, None], 2), ([1.0, True], 2), (["a"], 1),
            ([1.0, math.nan], 2), ([math.inf], 1), ([-math.inf, 1.0], 2),
            ([None, math.nan], 1), ([math.nan, None], 1),
        )
        for fast, pure in self.PAIRS:
            for values, window in bad_inputs:
                with self.subTest(func=fast.__name__, values=values, window=window):
                    with self.assertRaises(Exception) as fast_error:
                        fast(values, window)
                    with self.assertRaises(Exception) as pure_error:
                        pure(values, window)
                    self.assertIs(type(fast_error.exception), type(pure_error.exception))
                    self.assertEqual(str(fast_error.exception), str(pure_error.exception))


class TestInterpolation(unittest.TestCase):
    """Week 2: filling gaps and checking the quality of the filling."""

    def test_linear_uses_real_time_between_points(self) -> None:
        """A gap 10 minutes into a 40-minute interval gets a quarter of the change."""
        series = make_series([(0, 1.0), (10, None), (40, 5.0)])

        self.assertEqual(linear_interpolate(series), [1.0, 2.0, 5.0])

    def test_gaps_at_the_edges_take_the_nearest_known_value(self) -> None:
        series = make_series([(0, None), (5, 2.0), (10, 4.0), (15, None)])

        self.assertEqual(linear_interpolate(series), [2.0, 2.0, 4.0, 4.0])
        self.assertEqual(nearest_interpolate(series), [2.0, 2.0, 4.0, 4.0])

    def test_nearest_takes_the_closer_point_and_the_earlier_on_a_tie(self) -> None:
        series = make_series([(0, 1.0), (2, None), (5, None), (10, 9.0), (12, None), (14, 3.0)])

        self.assertEqual(nearest_interpolate(series), [1.0, 1.0, 1.0, 9.0, 9.0, 3.0])

    def test_result_has_no_gaps_and_works_with_moving_average(self) -> None:
        series = make_series([(0, 1.0), (5, None), (10, None), (15, 4.0)])
        filled = linear_interpolate(series)

        self.assertEqual(filled, [1.0, 2.0, 3.0, 4.0])
        self.assertEqual(moving_average(filled, 2)[-1], 3.5)

    def test_empty_series_gives_empty_list(self) -> None:
        self.assertEqual(linear_interpolate(Series("S1")), [])

    def test_bad_input_is_rejected(self) -> None:
        with self.assertRaises(MissingDataError):
            linear_interpolate(make_series([(0, None), (5, None)]))
        with self.assertRaises(TypeError):
            nearest_interpolate([1.0, None])  # type: ignore[arg-type]

    def test_quality_check_on_hidden_points(self) -> None:
        """On a straight line linear interpolation is exact, nearest is not."""
        series = make_series([(5 * i, 0.1 * i) for i in range(20)])

        self.assertAlmostEqual(interpolation_error(series, "linear", every=3), 0.0)
        self.assertAlmostEqual(interpolation_error(series, "nearest", every=3), 0.1)

    def test_quality_check_rejects_bad_arguments(self) -> None:
        series = make_series([(5 * i, float(i)) for i in range(10)])
        with self.assertRaises(ValueError):
            interpolation_error(series, "cubic")
        with self.assertRaises(ValueError):
            interpolation_error(series, every=1)
        with self.assertRaises(ValueError):
            interpolation_error(make_series([(0, 1.0), (5, 2.0)]))

    def test_quality_on_real_usgs_sample(self) -> None:
        """On 5-minute USGS data linear interpolation errs by less than 0.05 ft."""
        observations = parse_usgs_json(SAMPLE.read_text(encoding="utf-8"))
        series = Series(observations[0].sensor_id, observations)

        self.assertLess(interpolation_error(series, "linear"), 0.05)


class TestNaiveForecast(unittest.TestCase):

    def test_repeats_the_last_value(self) -> None:
        self.assertEqual(naive_forecast([2.0, 3.0, 3.5], 3), [3.5, 3.5, 3.5])

    def test_invalid_horizon_or_values(self) -> None:
        for bad in (0, -1, True, 2.5):
            with self.subTest(bad), self.assertRaises(ValueError):
                naive_forecast([1.0], bad)
        with self.assertRaises(ValueError):
            naive_forecast([], 3)
        with self.assertRaises(TypeError):
            naive_forecast([1.0, None], 3)

    def test_hours_to_steps_for_five_minute_data(self) -> None:
        stamps = make_timestamps(10)

        self.assertEqual(hours_to_steps(stamps, 12), 144)
        self.assertEqual(hours_to_steps(stamps, 0.01), 1)

    def test_hours_to_steps_rejects_bad_input(self) -> None:
        stamps = make_timestamps(2)
        for bad_hours in (0, -3, True):
            with self.subTest(bad_hours), self.assertRaises(ValueError):
                hours_to_steps(stamps, bad_hours)
        with self.assertRaises(ValueError):
            hours_to_steps([START], 12)
        with self.assertRaises(ValueError):
            hours_to_steps([START, START], 12)


class TestMaxGap(unittest.TestCase):

    def test_max_gap_blocks_long_gaps_only(self) -> None:
        series = make_series([(0, 1.0), (60, None), (120, 3.0), (130, None), (140, 5.0)])

        with self.assertRaises(MissingDataError):
            linear_interpolate(series, max_gap=timedelta(hours=1))
        self.assertEqual(linear_interpolate(series, max_gap=timedelta(hours=2))[1], 2.0)
        self.assertEqual(linear_interpolate(series)[1], 2.0)

    def test_max_gap_applies_to_the_edges(self) -> None:
        series = make_series([(0, None), (180, 4.0)])

        with self.assertRaises(MissingDataError):
            linear_interpolate(series, max_gap=timedelta(hours=1))


class TestForecastTimestamps(unittest.TestCase):

    def test_forecast_timestamps_continue_the_series(self) -> None:
        stamps = make_timestamps(4)

        result = forecast_timestamps(stamps, 3)

        self.assertEqual(result[0], START + timedelta(minutes=20))
        self.assertEqual(result[-1], START + timedelta(minutes=30))

    def test_forecast_timestamps_reject_bad_input(self) -> None:
        stamps = make_timestamps(4)

        with self.assertRaises(ValueError):
            forecast_timestamps(stamps[:1], 3)
        with self.assertRaises(ValueError):
            forecast_timestamps(stamps, 0)


class TestMetrics(unittest.TestCase):

    def test_metrics_on_hand_calculated_example(self) -> None:
        """Errors 1, -1, 2 on facts 2, 4, 8 give known RMSE, MAE, MAPE and R2."""
        result = calculate_metrics([2, 4, 8], [3, 3, 10])

        self.assertAlmostEqual(result["RMSE"], math.sqrt(2.0))
        self.assertAlmostEqual(result["MAE"], 4 / 3)
        self.assertAlmostEqual(result["MAPE"], (0.5 + 0.25 + 0.25) / 3 * 100)
        self.assertAlmostEqual(result["R2"], 1 - 6 / (56 / 3))

    def test_perfect_forecast_and_zero_facts(self) -> None:
        perfect = calculate_metrics([1.0, 2.0, 3.0], [1.0, 2.0, 3.0])
        self.assertEqual((perfect["RMSE"], perfect["MAE"], perfect["R2"]), (0.0, 0.0, 1.0))

        with_zero = calculate_metrics([0, 2], [1, 3])
        self.assertAlmostEqual(with_zero["MAPE"], 50.0)
        self.assertTrue(math.isnan(calculate_metrics([0, 0], [1, 1])["MAPE"]))
        self.assertTrue(math.isnan(calculate_metrics([5, 5], [5, 6])["R2"]))

    def test_bad_input_is_rejected(self) -> None:
        for y_true, y_pred in (([1, 2], [1]), ([], []), ([1], [])):
            with self.subTest((y_true, y_pred)), self.assertRaises(ValueError):
                calculate_metrics(y_true, y_pred)
        with self.assertRaises(TypeError):
            calculate_metrics([1, None], [1, 2])  # type: ignore[list-item]


class TestEvaluation(unittest.TestCase):

    def test_evaluate_forecast_holds_out_the_last_points(self) -> None:
        """The naive forecast repeats 3, the held-out facts are 4 and 5."""
        result = evaluate_forecast([1, 2, 3, 4, 5], 2)

        self.assertAlmostEqual(result["MAE"], 1.5)
        self.assertAlmostEqual(result["RMSE"], math.sqrt(2.5))

    def test_evaluate_forecast_rejects_bad_horizon(self) -> None:
        for horizon in (0, -1, 5, 1.5, True):
            with self.subTest(horizon), self.assertRaises(ValueError):
                evaluate_forecast([1, 2, 3, 4, 5], horizon)  # type: ignore[arg-type]

    def test_walk_forward_on_a_straight_line(self) -> None:
        """On 0, 1, 2, ... the naive forecast for 1 step is always off by 1."""
        result = walk_forward([float(i) for i in range(10)], horizon=1, min_train=3)

        self.assertAlmostEqual(result["MAE"], 1.0)
        self.assertAlmostEqual(result["RMSE"], 1.0)

    def test_walk_forward_averages_several_windows(self) -> None:
        """Two windows of 2 points are averaged into one result."""
        result = walk_forward([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], horizon=2, min_train=2)

        self.assertAlmostEqual(result["MAE"], 1.5)

    def test_walk_forward_rejects_short_series(self) -> None:
        with self.assertRaises(ValueError):
            walk_forward([1.0, 2.0, 3.0], horizon=2, min_train=3)

    def test_real_sample_metrics_use_the_cli_horizon(self) -> None:
        observations = parse_usgs_json(SAMPLE.read_text(encoding="utf-8"))
        values = linear_interpolate(Series(observations[0].sensor_id, observations))

        result = evaluate_forecast(values, 12)

        self.assertGreaterEqual(result["MAE"], 0.0)
        self.assertGreaterEqual(result["RMSE"], result["MAE"])


class TestForecasterRegistry(unittest.TestCase):
    """Choosing a forecast model by name."""

    def test_get_forecaster_returns_the_registered_model(self) -> None:
        self.assertIs(get_forecaster("naive"), naive_forecast)
        self.assertIs(FORECASTERS["naive"], naive_forecast)

    def test_unknown_name_raises_value_error_with_the_choices(self) -> None:
        for bad in ("", "arima", "Naive", None, 3):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "naive"):
                get_forecaster(bad)  # type: ignore[arg-type]

    def test_every_registered_model_works_with_the_evaluation(self) -> None:
        """A model added to FORECASTERS must pass evaluate_forecast and walk_forward unchanged."""
        values = [float(i % 5) for i in range(20)]
        for name, model in FORECASTERS.items():
            with self.subTest(name):
                self.assertEqual(len(model(values, 3)), 3)
                self.assertIn("MAE", evaluate_forecast(values, 3, model))
                self.assertIn("MAE", walk_forward(values, 3, 5, model))


class TestNonFiniteValues(unittest.TestCase):
    """NaN and infinity are bad data: they raise ValueError instead of spreading silently."""

    def test_nan_and_infinity_in_values_are_rejected(self) -> None:
        facts = [1.0, 2.0, 3.0, 4.0]
        for bad in (math.nan, math.inf, -math.inf):
            values = [1.0, bad, 3.0, 4.0]
            calls = {
                "moving_average": lambda: moving_average(values, 2),
                "moving_std": lambda: moving_std(values, 2),
                "naive_forecast": lambda: naive_forecast(values, 2),
                "calculate_metrics": lambda: calculate_metrics(facts, values),
                "evaluate_forecast": lambda: evaluate_forecast(values, 1),
            }
            for name, call in calls.items():
                with self.subTest(function=name, value=bad), self.assertRaises(ValueError):
                    call()

    def test_model_that_returns_nan_is_rejected_by_the_evaluation(self) -> None:
        def broken_model(values: list[float], horizon: int) -> list[float]:
            return [math.nan] * horizon

        with self.assertRaises(ValueError):
            evaluate_forecast([1.0, 2.0, 3.0, 4.0], 2, broken_model)

    def test_hours_to_steps_rejects_non_finite_and_huge_hours(self) -> None:
        """--horizon inf used to crash the CLI with OverflowError."""
        stamps = make_timestamps(2)
        for bad in (math.nan, math.inf, 1e300):
            with self.subTest(bad), self.assertRaises(ValueError):
                hours_to_steps(stamps, bad)


if __name__ == "__main__":
    unittest.main()
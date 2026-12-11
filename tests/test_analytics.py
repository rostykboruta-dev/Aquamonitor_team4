import math
from collections.abc import Callable
from datetime import datetime, timezone
import io
import unittest
from unittest.mock import patch

import os
import tempfile
from typing import get_args

from aquamonitor.analytics import (
    lag_correlation, merge_level_and_rain, resample_frame, series_to_frame, smooth,
)
from aquamonitor.analytics import (
    make_lag_heatmap_figure,
    make_monthly_boxplot_figure,
    seasonal_profile,
    station_statistics,
    stations_frame,
)
from tests.helpers import make_series
from aquamonitor import analytics, domain
from aquamonitor.analytics import (
    aggregate_by_period,
    build_level_histogram,
    build_time_series_plot,
    format_metrics_table,
    generate_console_report,
    make_level_histogram_figure,
    make_time_series_figure,
    styled_figure,
)
from aquamonitor.domain import ForecastResult, Observation, Series
from matplotlib.figure import Figure


class TestAnalytics(unittest.TestCase):
    """Unit tests for analytics and reporting functions."""

    def setUp(self) -> None:
        """Set up a sample Series for testing."""
        obs1 = Observation(
            timestamp=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
            sensor_id="S1",
            value=10.0,
        )
        obs2 = Observation(
            timestamp=datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
            sensor_id="S1",
            value=20.0,
        )
        obs3 = Observation(
            timestamp=datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc),
            sensor_id="S1",
            value=None,
        )
        self.sample_series = Series(sensor_id="S1", observations=[obs1, obs2, obs3])

    def test_aggregate_by_period_day(self) -> None:
        """Test period aggregation by day."""
        stats = aggregate_by_period(self.sample_series, period="day")

        self.assertIn("2026-01-01", stats)
        self.assertEqual(stats["2026-01-01"]["min"], 10.0)
        self.assertEqual(stats["2026-01-01"]["max"], 20.0)
        self.assertEqual(stats["2026-01-01"]["avg"], 15.0)
        self.assertEqual(stats["2026-01-01"]["count"], 2)
        self.assertEqual(stats["2026-01-01"]["missing_count"], 0)

        self.assertIn("2026-01-02", stats)
        self.assertIsNone(stats["2026-01-02"]["min"])
        self.assertIsNone(stats["2026-01-02"]["max"])
        self.assertIsNone(stats["2026-01-02"]["avg"])
        self.assertEqual(stats["2026-01-02"]["count"], 1)
        self.assertEqual(stats["2026-01-02"]["missing_count"], 1)

    def test_aggregate_by_period_invalid_period(self) -> None:
        """Test that invalid period raises ValueError."""
        with self.assertRaises(ValueError):
            aggregate_by_period(self.sample_series, period="year")  # type: ignore

    def test_generate_console_report(self) -> None:
        """Test that the report is returned as text and not printed."""
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            report = generate_console_report(self.sample_series, period="day")

            self.assertIn("SUMMARY REPORT FOR SENSOR: S1", report)
            self.assertIn("2026-01-01", report)
            self.assertIn("15.00", report)
            self.assertEqual(mock_stdout.getvalue(), "")

    def test_report_shows_dash_for_period_without_values(self) -> None:
        """Test that a period with only missing values shows dashes, not zeros."""
        report = generate_console_report(self.sample_series, period="day")
        row = next(line for line in report.splitlines() if line.startswith("2026-01-02"))

        self.assertIn("-", row)
        self.assertNotIn("0.00", row)



class TestPlots(unittest.TestCase):
    """Week 3: the two matplotlib plots and their common style."""

    def setUp(self) -> None:
        start = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)
        self.series = Series("S1", [
            Observation(start.replace(minute=5 * i), "S1", None if i == 3 else 1.0 + 0.1 * i)
            for i in range(8)
        ])
        self.forecast = [(start.replace(hour=13, minute=5 * i), 1.7) for i in range(4)]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name: str) -> str:
        return os.path.join(self.tmp.name, name)

    def test_time_series_plot_with_gap_and_forecast_is_saved(self) -> None:
        build_time_series_plot(self.series, self.path("level.png"), forecast=self.forecast)

        with open(self.path("level.png"), "rb") as f:
            self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")

    def test_histogram_is_saved(self) -> None:
        build_level_histogram(self.series, self.path("hist.png"), bins=5)

        self.assertGreater(os.path.getsize(self.path("hist.png")), 0)

    def test_common_style_sets_labels_and_grid(self) -> None:
        _, ax = styled_figure("Title", "Time", "Level, m")

        self.assertEqual((ax.get_title(), ax.get_xlabel(), ax.get_ylabel()),
                         ("Title", "Time", "Level, m"))

    def test_bad_input_raises_value_error(self) -> None:
        empty = Series("S1", [Observation(datetime(2026, 1, 1, tzinfo=timezone.utc), "S1", None)])
        with self.assertRaises(ValueError):
            build_time_series_plot(empty, self.path("a.png"))
        with self.assertRaises(ValueError):
            build_level_histogram(empty, self.path("b.png"))
        for bins in (0, -2, True, 2.5):
            with self.subTest(bins), self.assertRaises(ValueError):
                build_level_histogram(self.series, self.path("c.png"), bins=bins)

    # Week 5: the plots are built as Figure objects, so the tkinter window can show them.

    def test_time_series_figure_is_returned_and_not_saved(self) -> None:
        fig = make_time_series_figure(self.series, forecast=self.forecast)

        self.assertIsInstance(fig, Figure)
        self.assertEqual(os.listdir(self.tmp.name), [])
        ax = fig.axes[0]
        self.assertIn("S1", ax.get_title())
        self.assertEqual([line.get_label() for line in ax.get_lines()], ["Observed", "Forecast"])

    def test_forecast_result_draws_band_between_its_bounds(self) -> None:
        result = ForecastResult(
            sensor_id=self.series.sensor_id,
            model="naive",
            timestamps=[moment for moment, _ in self.forecast],
            values=[value for _, value in self.forecast],
            lower=[1.25, 1.5, 1.5, 1.25],
            upper=[2.0, 2.25, 2.25, 2.0],
        )

        ax = make_time_series_figure(self.series, forecast=result).axes[0]

        band, = ax.collections
        self.assertEqual(band.get_label(), "Confidence band")
        _, labels = ax.get_legend_handles_labels()
        self.assertEqual(labels, ["Observed", "Forecast", "Confidence band"])
        heights = band.get_paths()[0].vertices[:, 1]
        self.assertEqual(set(heights), {1.25, 1.5, 2.0, 2.25})

    def test_forecast_result_without_bounds_draws_only_lines(self) -> None:
        moment, value = self.forecast[0]
        result = ForecastResult(
            sensor_id=self.series.sensor_id,
            model="naive",
            timestamps=[moment],
            values=[value],
        )

        ax = make_time_series_figure(self.series, forecast=result).axes[0]

        self.assertEqual([line.get_label() for line in ax.get_lines()], ["Observed", "Forecast"])
        self.assertEqual(len(ax.collections), 0)

    def test_forecast_point_pairs_do_not_draw_a_band(self) -> None:
        ax = make_time_series_figure(self.series, forecast=self.forecast).axes[0]

        forecast_line = ax.get_lines()[1]
        self.assertEqual(list(forecast_line.get_ydata()), [value for _, value in self.forecast])
        self.assertEqual(len(ax.collections), 0)

    def test_time_series_figure_without_forecast_and_with_a_gap(self) -> None:
        ax = make_time_series_figure(self.series, unit="ft").axes[0]
        line, = ax.get_lines()

        self.assertEqual(line.get_label(), "Observed")
        self.assertNotEqual(line.get_ydata()[3], line.get_ydata()[3])  # the gap stays NaN
        self.assertEqual(ax.get_ylabel(), "Level, ft")

    def test_histogram_figure_counts_every_known_value(self) -> None:
        ax = make_level_histogram_figure(self.series, bins=4).axes[0]

        heights = [bar.get_height() for bar in ax.patches]
        self.assertEqual(len(heights), 4)
        self.assertEqual(sum(heights), 7)  # 8 points, one of them is missing

    def test_figures_reject_bad_data(self) -> None:
        empty = Series("S1", [Observation(datetime(2026, 1, 1, tzinfo=timezone.utc), "S1", None)])
        for build in (make_time_series_figure, make_level_histogram_figure):
            with self.subTest(build.__name__), self.assertRaises(ValueError):
                build(empty)
        with self.assertRaises(ValueError):
            make_level_histogram_figure(self.series, bins=0)



class TestMetricsTable(unittest.TestCase):

    def test_values_units_and_nan(self) -> None:
        metrics = {"RMSE": 0.0123, "MAE": 0.01, "MAPE": float("nan"), "R2": 0.5}
        table = format_metrics_table(metrics)

        self.assertIn("RMSE     |     0.0123 m", table)
        self.assertIn("MAPE     |          -", table)
        self.assertIn("R2       |     0.5000", table)


class TestPeriodFromDomain(unittest.TestCase):

    def test_analytics_uses_the_period_of_domain(self) -> None:
        self.assertIs(analytics.Period, domain.Period)

    def test_every_period_has_a_grouping_key(self) -> None:
        self.assertEqual(set(analytics._PERIOD_KEYS), set(get_args(domain.Period)))

    def test_unknown_period_raises_value_error(self) -> None:
        series = Series("L-01", [Observation(datetime(2026, 12, 11, tzinfo=timezone.utc),
                                             "L-01", 1.0)])
        with self.assertRaises(ValueError):
            aggregate_by_period(series, "year")  # type: ignore[arg-type]


class TestPandasPipeline(unittest.TestCase):
    """Week 5: time index, resample, rolling, merge of level and rain, lag correlation."""

    def setUp(self) -> None:
        # Rain falls for two hours every 37 hours; the river rises exactly 6 hours later.
        self.rain_by_hour = [5.0 if h % 37 in (0, 1) else 0.0 for h in range(200)]
        self.rain = make_series([(60 * h, v) for h, v in enumerate(self.rain_by_hour)], "R")
        self.level = make_series(
            [(60 * h, 1.0 + 0.1 * (self.rain_by_hour[h - 6] if h >= 6 else 0.0)) for h in range(200)],
            "L",
        )

    def test_frame_has_a_utc_time_index_and_nan_for_gaps(self) -> None:
        frame = series_to_frame(make_series([(0, 1.0), (5, None), (10, 3.0)]))

        self.assertEqual(str(frame.index.tz), "UTC")
        self.assertEqual(list(frame.columns), ["level"])
        self.assertTrue(math.isnan(frame["level"].iloc[1]))

    def test_resample_to_hours_and_days(self) -> None:
        five_minutes = make_series([(5 * i, float(i)) for i in range(24)])  # two hours

        hourly = resample_frame(series_to_frame(five_minutes), "1h")
        daily = resample_frame(series_to_frame(five_minutes), "1D", how="sum")

        self.assertEqual(hourly["level"].tolist(), [5.5, 17.5])
        self.assertEqual(daily["level"].tolist(), [sum(range(24))])

    def test_rolling_mean_over_three_hours(self) -> None:
        hourly = series_to_frame(make_series([(60 * h, float(h)) for h in range(5)]))

        self.assertEqual(smooth(hourly, "3h")["level"].tolist(), [0.0, 0.5, 1.0, 2.0, 3.0])

    def test_merge_puts_level_and_rain_on_one_hourly_index(self) -> None:
        table = merge_level_and_rain(self.level, self.rain)

        self.assertEqual(list(table.columns), ["level", "rain"])
        self.assertEqual(len(table), 200)
        self.assertEqual(table["rain"].iloc[0], 5.0)
        self.assertAlmostEqual(table["level"].iloc[6], 1.5)

    def test_lag_correlation_finds_the_delay_of_the_river(self) -> None:
        correlation = lag_correlation(self.level, self.rain, max_lag_hours=12)

        self.assertEqual(sorted(correlation), list(range(13)))
        self.assertEqual(max(correlation, key=lambda lag: correlation[lag]), 6)
        self.assertAlmostEqual(correlation[6], 1.0)

    def test_bad_data_raises_value_error(self) -> None:
        for bad_lag in (-1, 2.5, True):
            with self.subTest(bad_lag), self.assertRaises(ValueError):
                lag_correlation(self.level, self.rain, max_lag_hours=bad_lag)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            series_to_frame(Series("S1"))
        with self.assertRaises(ValueError):
            resample_frame(series_to_frame(self.level), how="median")
        with self.assertRaises(ValueError):
            resample_frame(series_to_frame(self.level), rule="every hour")



class TestSeasonalProfiles(unittest.TestCase):
    """Week 6: profiles by month and season (groupby, pivot_table), boxplot and heatmap."""

    def setUp(self) -> None:
        # Daily points from 2026-10-18 for 400 days; gauge B misses every 10th day.
        self.a = make_series([(1440 * d, 1.0 + d % 3) for d in range(400)], "A")
        self.b = make_series([(1440 * d, None if d % 10 == 0 else 5.0) for d in range(400)], "B")

    def test_long_table_has_month_and_season(self) -> None:
        table = stations_frame([self.a, self.b])

        self.assertEqual(list(table.columns), ["sensor_id", "time", "level", "month", "season"])
        self.assertEqual(len(table), 800)
        first = table.iloc[0]
        self.assertEqual((first["sensor_id"], first["month"], first["season"]), ("A", 10, "autumn"))
        december = table[table["month"] == 12]["season"].unique()
        self.assertEqual(list(december), ["winter"])

    def test_statistics_of_every_gauge(self) -> None:
        stats = station_statistics([self.a, self.b])

        self.assertEqual(list(stats.index), ["A", "B"])
        self.assertEqual(stats.loc["B", "count"], 360)
        self.assertEqual(stats.loc["B", "missing"], 40)
        self.assertAlmostEqual(stats.loc["B", "mean"], 5.0)
        self.assertEqual((stats.loc["A", "min"], stats.loc["A", "max"]), (1.0, 3.0))

    def test_profile_by_month_puts_gauges_side_by_side(self) -> None:
        profile = seasonal_profile([self.a, self.b], by="month", stat="count")

        self.assertEqual(list(profile.index), list(range(1, 13)))
        self.assertEqual(list(profile.columns), ["A", "B"])
        self.assertEqual(profile.loc[1, "A"], 31)  # one January in the data
        self.assertEqual(profile.loc[10, "A"], 14 + 31)  # 2026-10-18..31 and October 2027

    def test_profile_by_season_is_in_calendar_order(self) -> None:
        profile = seasonal_profile([self.a, self.b], by="season")

        self.assertEqual(list(profile.index), ["winter", "spring", "summer", "autumn"])
        self.assertEqual(profile["B"].tolist(), [5.0] * 4)

    def test_monthly_boxplot_has_a_box_per_month(self) -> None:
        short = make_series([(1440 * d, float(d)) for d in range(20)])  # October and November

        fig = make_monthly_boxplot_figure(short)

        self.assertIsInstance(fig, Figure)
        labels = [label.get_text() for label in fig.axes[0].get_xticklabels()]
        self.assertEqual(labels, ["Oct", "Nov"])

    def test_heatmap_has_a_row_per_name_and_a_column_per_lag(self) -> None:
        correlations = {"A": {1: 0.5, 0: 0.1}, "B": {0: -0.2, 1: math.nan}}

        fig = make_lag_heatmap_figure(correlations)

        self.assertIsInstance(fig, Figure)
        self.assertEqual(fig.axes[0].images[0].get_array().shape, (2, 2))
        self.assertEqual([t.get_text() for t in fig.axes[0].get_yticklabels()], ["A", "B"])

    def test_heatmap_of_lag_correlation_result(self) -> None:
        rain = make_series([(60 * h, 5.0 if h % 37 < 2 else 0.0) for h in range(100)], "R")
        level = make_series([(60 * h, 1.0 + h % 37 / 100) for h in range(100)], "L")

        fig = make_lag_heatmap_figure({"L": lag_correlation(level, rain, max_lag_hours=24)})

        self.assertEqual(fig.axes[0].images[0].get_array().shape, (1, 25))

    def test_bad_data_raises_value_error(self) -> None:
        empty_values = make_series([(0, None), (5, None)])
        cases: list[Callable[[], object]] = [
            lambda: stations_frame([]),
            lambda: stations_frame([self.a, self.a]),
            lambda: stations_frame([Series("E")]),
            lambda: seasonal_profile([self.a], by="week"),
            lambda: seasonal_profile([self.a], stat="mode"),  # type: ignore[arg-type]
            lambda: make_monthly_boxplot_figure(empty_values),
            lambda: make_lag_heatmap_figure({}),
            lambda: make_lag_heatmap_figure({"A": {}}),
        ]
        for number, case in enumerate(cases):
            with self.subTest(number), self.assertRaises(ValueError):
                case()

if __name__ == "__main__":
    unittest.main()
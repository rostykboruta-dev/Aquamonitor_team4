"""Tests of the window logic: MainPresenter with a fake view, so no screen is needed."""
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from matplotlib.figure import Figure

from aquamonitor import services
from aquamonitor.dataio import ParseError
from aquamonitor.domain import AlertLevel, Threshold, ThresholdError
from aquamonitor.ui import (
    Indicator,
    MainPresenter,
    MainWindow,
    alert_indicators,
    describe_forecast,
    main,
    parse_inputs,
    thread_runner,
)
from tests.helpers import make_series

TODAY = date(2026, 12, 11)
GOOD_INPUT = ("01646500 Potomac River", "2026-12-01", "2026-12-08", 12.0)


class FakeView:
    """Remembers what the presenter showed instead of drawing it."""

    def __init__(self, inputs: tuple[str, str, str, float] = GOOD_INPUT) -> None:
        self.inputs = inputs
        self.busy: list[bool] = []
        self.statuses: list[str] = []
        self.results: list[str] = []
        self.errors: list[str] = []
        self.charts: list[Figure] = []
        self.alerts: list[list[Indicator]] = []
        self.clear_count = 0

    def get_inputs(self) -> tuple[str, str, str, float]:
        return self.inputs

    def set_busy(self, busy: bool) -> None:
        self.busy.append(busy)

    def show_status(self, text: str) -> None:
        self.statuses.append(text)

    def show_result(self, text: str) -> None:
        self.results.append(text)

    def show_error(self, text: str) -> None:
        self.errors.append(text)

    def show_chart(self, figure: Figure) -> None:
        self.charts.append(figure)

    def show_alerts(self, indicators: list[Indicator]) -> None:
        self.alerts.append(indicators)

    def clear_data(self) -> None:
        self.clear_count += 1


class FakeApi:
    """Stands in for `services`: no network, a fixed series, the real forecast."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.fetched: list[tuple[str, str, str]] = []
        self.series = make_series([(5 * i, 1.0 + 0.01 * i) for i in range(400)])

    def fetch_to_file(self, site: str, period: str, out_path: str) -> int:
        if self.fail:
            raise self.fail
        self.fetched.append((site, period, out_path))
        return 400

    def load_series(self, path: str) -> SimpleNamespace:
        return SimpleNamespace(series=self.series, rejected=["one bad record"], sensors=["S1"])

    def run_forecast(self, series: object, horizon_hours: float) -> object:
        return services.run_forecast(series, horizon_hours)  # type: ignore[arg-type]


class TestParseInputs(unittest.TestCase):

    def test_good_input_gives_site_period_and_horizon(self) -> None:
        self.assertEqual(parse_inputs(*GOOD_INPUT, today=TODAY),
                         ("01646500", "2026-12-01/2026-12-08", 12.0))

    def test_bad_input_raises_value_error_with_a_message(self) -> None:
        bad_inputs = [
            ("abc", "2026-12-01", "2026-12-08", 12.0),         # not a site number
            ("", "2026-12-01", "2026-12-08", 12.0),            # empty
            ("1234", "2026-12-01", "2026-12-08", 12.0),        # too short
            ("01646500", "2026-13-01", "2026-12-08", 12.0),    # no such month
            ("01646500", "1.12.2026", "2026-12-08", 12.0),     # wrong format
            ("01646500", "2026-12-08", "2026-12-08", 12.0),    # empty period
            ("01646500", "2026-12-08", "2026-12-01", 12.0),    # start after end
            ("01646500", "2026-12-01", "2026-12-25", 12.0),    # end in the future
            ("01646500", "2024-01-01", "2026-12-01", 12.0),    # too long
            ("01646500", "2026-12-01", "2026-12-08", 0.0),     # horizon outside the slider
        ]
        for inputs in bad_inputs:
            with self.subTest(inputs), self.assertRaises(ValueError) as caught:
                parse_inputs(*inputs, today=TODAY)
            self.assertTrue(str(caught.exception))


class TestMainPresenter(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch("aquamonitor.ui.date", wraps=date)
        self.date = patcher.start()
        self.date.today.return_value = TODAY
        self.addCleanup(patcher.stop)

    def presenter(self, view: FakeView, api: FakeApi,
                  threshold: Threshold | None = None) -> MainPresenter:
        return MainPresenter(view, api=api, data_dir=self.tmp.name, threshold=threshold)

    def test_load_downloads_the_period_and_keeps_the_series(self) -> None:
        view, api = FakeView(), FakeApi()
        presenter = self.presenter(view, api)

        presenter.on_load()

        site, period, path = api.fetched[0]
        self.assertEqual((site, period), ("01646500", "2026-12-01/2026-12-08"))
        self.assertTrue(path.startswith(self.tmp.name))
        self.assertIs(presenter.series, api.series)
        self.assertEqual(view.busy, [True, False])
        self.assertIn("Loaded 400 points", view.statuses[-1])
        self.assertIn("1 rejected", view.statuses[-1])
        self.assertEqual(view.errors, [])

    def test_network_error_is_shown_and_the_window_keeps_working(self) -> None:
        view = FakeView()
        presenter = self.presenter(view, FakeApi(fail=ParseError("cannot read the USGS site")))

        presenter.on_load()

        self.assertEqual(view.errors, ["cannot read the USGS site"])
        self.assertEqual(view.busy, [True, False])
        self.assertIsNone(presenter.series)

    def test_bad_input_is_shown_without_downloading(self) -> None:
        view, api = FakeView(("abc", "2026-12-01", "2026-12-08", 12.0)), FakeApi()

        self.presenter(view, api).on_load()

        self.assertEqual(api.fetched, [])
        self.assertEqual(len(view.errors), 1)
        self.assertEqual(view.busy, [])

    def test_forecast_before_loading_asks_to_load(self) -> None:
        view = FakeView()

        self.presenter(view, FakeApi()).on_forecast()

        self.assertEqual(view.errors, ["Load data first."])

    def test_forecast_shows_values_and_quality(self) -> None:
        view = FakeView()
        presenter = self.presenter(view, FakeApi())
        presenter.on_load()

        presenter.on_forecast()

        self.assertEqual(view.errors, [])
        self.assertIn("Forecast :", view.results[-1])
        self.assertIn("RMSE", view.results[-1])
        self.assertIn("12 h", view.statuses[-1])

    def test_load_shows_the_observed_chart_and_alarm_panel(self) -> None:
        view = FakeView()

        self.presenter(view, FakeApi(), Threshold(4.0, 6.0, 8.0)).on_load()

        lines = view.charts[-1].axes[0].get_lines()
        self.assertEqual([line.get_label() for line in lines], ["Observed"])
        now, forecast, period = view.alerts[-1]
        self.assertEqual(now.level, AlertLevel.WATCH)  # the last value is 1.0 + 0.01 * 399 = 4.99
        self.assertIsNone(forecast.level)
        self.assertEqual(period.level, AlertLevel.WATCH)

    def test_forecast_adds_the_forecast_line_and_its_alarm_level(self) -> None:
        view = FakeView()
        presenter = self.presenter(view, FakeApi(), Threshold(4.0, 6.0, 8.0))
        presenter.on_load()

        presenter.on_forecast()

        ax = view.charts[-1].axes[0]
        self.assertEqual([line.get_label() for line in ax.get_lines()], ["Observed", "Forecast"])
        self.assertEqual([band.get_label() for band in ax.collections], ["Confidence band"])
        self.assertEqual(view.alerts[-1][1].level, AlertLevel.WATCH)
        self.assertIn("Forecast peak", view.alerts[-1][1].text)

    def test_series_without_values_shows_an_error_instead_of_a_chart(self) -> None:
        view, api = FakeView(), FakeApi()
        api.series = make_series([(0, None), (5, None)])

        self.presenter(view, api).on_load()

        self.assertEqual(view.charts, [])
        self.assertEqual(len(view.errors), 1)
        self.assertEqual(view.alerts[-1][0].text, "Now: no data")

    def test_changed_station_or_dates_discard_loaded_data(self) -> None:
        view, api = FakeView(), FakeApi()
        presenter = self.presenter(view, api)
        presenter.on_load()
        presenter.on_inputs_changed()
        self.assertIsNone(presenter.series)
        self.assertGreaterEqual(view.clear_count, 1)
        presenter.on_forecast()
        self.assertEqual(view.errors[-1], "Load data first.")

    def test_old_load_result_is_ignored_after_inputs_change(self) -> None:
        view, api = FakeView(), FakeApi()
        pending = []
        def defer(job: object, done: object, fail: object) -> None:
            pending.append((job, done, fail))
        presenter = MainPresenter(view, run_in_background=defer, api=api)  # type: ignore[arg-type]
        presenter.on_load()
        presenter.on_load()  # Enter while busy must not create another request
        self.assertEqual(len(pending), 1)
        presenter.on_inputs_changed()
        job, done, _ = pending[0]
        done(job())  # type: ignore[operator]
        self.assertIsNone(presenter.series)
        self.assertFalse(view.busy[-1])
        self.assertFalse(view.charts)

    def test_threshold_error_in_alerts_is_shown(self) -> None:
        view = FakeView()
        presenter = self.presenter(view, FakeApi())
        with patch("aquamonitor.ui.alert_indicators", side_effect=ThresholdError("bad limits")):
            presenter.on_load()
        self.assertIn("bad limits", view.errors)

    def test_threshold_error_after_forecast_is_shown(self) -> None:
        view = FakeView()
        presenter = self.presenter(view, FakeApi())
        presenter.on_load()
        with patch("aquamonitor.ui.alert_indicators", side_effect=ThresholdError("bad threshold")):
            presenter.on_forecast()
        self.assertIn("bad threshold", view.errors)


class TestWindowBindings(unittest.TestCase):
    def test_enter_and_input_changes_call_presenter(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.root = MagicMock()
        window.load_button = MagicMock()
        window.forecast_button = MagicMock()
        window._input_vars = [MagicMock(), MagicMock(), MagicMock()]
        load, forecast, changed = MagicMock(), MagicMock(), MagicMock()
        window.bind(load, forecast, changed)
        event_handler = window.root.bind.call_args.args[1]
        self.assertEqual(window.root.bind.call_args.args[0], "<Return>")
        event_handler(None)
        load.assert_called_once()
        for variable in window._input_vars:
            variable.trace_add.call_args.args[1]("name", "index", "write")
        self.assertEqual(changed.call_count, 3)

    def test_invalid_threshold_configuration_is_shown(self) -> None:
        root, window = MagicMock(), MagicMock()
        config = SimpleNamespace(alert_thresholds=(3.0, 2.0, 1.0))
        with (patch("aquamonitor.ui.setup_logging"),
              patch("aquamonitor.ui.tk.Tk", return_value=root),
              patch("aquamonitor.ui.load_config", return_value=config),
              patch("aquamonitor.ui.MainWindow", return_value=window),
              patch("aquamonitor.ui.messagebox.showerror") as error):
            main()
        error.assert_called_once()
        self.assertIn("threshold", error.call_args.args[1].lower())
        root.mainloop.assert_called_once()


class FakeRoot:
    """Stands in for tk.Tk: keeps the after() callbacks so the test can run them."""

    def __init__(self) -> None:
        self.pending: list[tuple[object, tuple[object, ...]]] = []
        self.exists = True

    def winfo_exists(self) -> bool:
        return self.exists

    def after(self, ms: int, func: object, *args: object) -> None:
        self.pending.append((func, args))

    def run_pending(self, timeout: float = 5.0) -> None:
        end = time.monotonic() + timeout
        while self.pending and time.monotonic() < end:
            func, args = self.pending.pop(0)
            func(*args)  # type: ignore[operator]
            time.sleep(0.01)


class TestThreadRunner(unittest.TestCase):
    """The job runs in another thread; the result comes back only through the window's after()."""

    def test_result_and_error_reach_the_window_thread(self) -> None:
        root = FakeRoot()
        run = thread_runner(root)  # type: ignore[arg-type]
        seen: list[tuple[str, object, str]] = []

        def remember(kind: str) -> Callable[[object], None]:
            return lambda value: seen.append((kind, value, threading.current_thread().name))

        run(lambda: 42, remember("done"), remember("error"))
        run(lambda: 1 / 0, remember("done"), remember("error"))
        root.run_pending()

        main = threading.main_thread().name
        self.assertIn(("done", 42, main), seen)
        errors = [value for kind, value, name in seen if kind == "error" and name == main]
        self.assertIsInstance(errors[0], ZeroDivisionError)

    def test_closing_window_discards_pending_result(self) -> None:
        root = FakeRoot()
        release = threading.Event()
        run = thread_runner(root)  # type: ignore[arg-type]
        done, error = MagicMock(), MagicMock()
        run(lambda: release.wait(2), done, error)
        root.exists = False
        release.set()
        root.run_pending()
        done.assert_not_called()
        error.assert_not_called()
        self.assertFalse(root.pending)


class TestAlertIndicators(unittest.TestCase):

    def setUp(self) -> None:
        self.threshold = Threshold(watch=1.0, warning=2.0, danger=3.0)

    def test_each_level_gets_its_own_indicator(self) -> None:
        cases = [(0.5, AlertLevel.NORMAL), (1.0, AlertLevel.WATCH),
                 (2.5, AlertLevel.WARNING), (3.0, AlertLevel.DANGER)]
        for value, level in cases:
            with self.subTest(value):
                now = alert_indicators(make_series([(0, value)]), self.threshold)[0]
                self.assertEqual(now.level, level)
                self.assertIn(level.name, now.text)

    def test_now_is_the_last_known_value(self) -> None:
        series = make_series([(0, 0.5), (5, 2.5), (10, None)])

        now, _, period = alert_indicators(series, self.threshold)

        self.assertEqual(now.level, AlertLevel.WARNING)
        self.assertIn("2.50 m", now.text)
        self.assertEqual(period.level, AlertLevel.WARNING)
        self.assertIn("1 episode", period.text)

    def test_forecast_peak_sets_the_forecast_level(self) -> None:
        series = make_series([(5 * i, 0.5 + 0.1 * i) for i in range(30)])
        result = services.run_forecast(series, 1)

        _, peak, _ = alert_indicators(series, self.threshold, result)

        self.assertEqual(peak.level, self.threshold.level_of(max(result.values)))

    def test_calm_series_has_no_alarms(self) -> None:
        period = alert_indicators(make_series([(0, 0.2), (5, 0.3)]), self.threshold)[2]

        self.assertEqual(period.level, AlertLevel.NORMAL)
        self.assertEqual(period.text, "Period: no alarms")

    def test_without_thresholds_the_levels_are_unknown(self) -> None:
        indicators = alert_indicators(make_series([(0, 5.0)]), None)

        self.assertEqual([indicator.level for indicator in indicators], [None, None, None])
        self.assertIn("5.00 m", indicators[0].text)
        self.assertIn("not set", indicators[2].text)


class TestDescribeForecast(unittest.TestCase):

    def test_short_series_says_quality_is_unknown(self) -> None:
        series = make_series([(0, 1.0), (5, 1.1)])
        result = services.run_forecast(series, 1)

        text = describe_forecast(series, result)

        self.assertIn("Not enough data", text)
        self.assertNotIn("RMSE", text)


if __name__ == "__main__":
    unittest.main()

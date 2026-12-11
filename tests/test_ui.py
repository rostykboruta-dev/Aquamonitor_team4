"""Tests of the window logic: MainPresenter with a fake view, so no screen is needed."""
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from aquamonitor import services
from aquamonitor.dataio import ParseError
from aquamonitor.ui import MainPresenter, describe_forecast, parse_inputs, thread_runner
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

    def presenter(self, view: FakeView, api: FakeApi) -> MainPresenter:
        return MainPresenter(view, api=api, data_dir=self.tmp.name)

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


class FakeRoot:
    """Stands in for tk.Tk: keeps the after() callbacks so the test can run them."""

    def __init__(self) -> None:
        self.pending: list[tuple[object, tuple[object, ...]]] = []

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


class TestDescribeForecast(unittest.TestCase):

    def test_short_series_says_quality_is_unknown(self) -> None:
        series = make_series([(0, 1.0), (5, 1.1)])
        result = services.run_forecast(series, 1)

        text = describe_forecast(series, result)

        self.assertIn("Not enough data", text)
        self.assertNotIn("RMSE", text)


if __name__ == "__main__":
    unittest.main()

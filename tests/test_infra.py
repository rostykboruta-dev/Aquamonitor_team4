import dataclasses
import json
import logging
import math
import os
import tempfile
import unittest
from unittest.mock import patch

from aquamonitor.infra import (
    AppConfig,
    cached,
    load_config,
    log_call,
    retry,
    setup_logging,
    timed,
)

LOGGER = "aquamonitor"


class TestTimed(unittest.TestCase):

    def test_returns_result_and_logs_duration(self) -> None:
        @timed
        def add(a: int, b: int = 0) -> int:
            return a + b

        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.assertEqual(add(2, b=3), 5)

        self.assertEqual(len(logs.records), 1)
        self.assertRegex(logs.output[0], r"add took \d+\.\d{4} s")

    def test_measures_real_time(self) -> None:
        """The logged duration is the difference of perf_counter readings."""

        @timed
        def work() -> None:
            pass

        with patch("aquamonitor.infra.time.perf_counter", side_effect=[10.0, 12.5]), \
                self.assertLogs(LOGGER, level="INFO") as logs:
            work()

        self.assertIn("work took 2.5000 s", logs.output[0])

    def test_failed_call_is_timed_and_exception_passes_through(self) -> None:
        @timed
        def broken() -> None:
            raise KeyError("boom")

        with self.assertLogs(LOGGER, level="INFO") as logs, self.assertRaises(KeyError):
            broken()

        self.assertIn("broken took", logs.output[0])

    def test_keeps_name_and_docstring(self) -> None:
        @timed
        def documented() -> None:
            """Docstring."""

        self.assertEqual(documented.__name__, "documented")
        self.assertEqual(documented.__doc__, "Docstring.")


class TestLogCall(unittest.TestCase):

    def test_logs_call_and_returns_result(self) -> None:
        @log_call
        def double(x: int) -> int:
            return 2 * x

        with self.assertLogs(LOGGER, level="INFO") as logs:
            self.assertEqual(double(4), 8)

        self.assertEqual(logs.output, [f"INFO:{LOGGER}:call double"])

    def test_error_is_logged_with_traceback_and_reraised(self) -> None:
        @log_call
        def divide(a: int, b: int) -> float:
            return a / b

        with self.assertLogs(LOGGER, level="INFO") as logs, \
                self.assertRaises(ZeroDivisionError):
            divide(1, 0)

        error = logs.records[-1]
        self.assertEqual(error.levelno, logging.ERROR)
        self.assertEqual(error.getMessage(), "divide failed")
        self.assertIs(error.exc_info[0], ZeroDivisionError)

    def test_keeps_name(self) -> None:
        @log_call
        def named() -> None:
            pass

        self.assertEqual(named.__name__, "named")


class TestDecoratorStack(unittest.TestCase):
    """cli.py uses @log_call over @timed; the order of records matters for reading the log."""

    def test_order_of_records_for_a_failing_command(self) -> None:
        @log_call
        @timed
        def command() -> None:
            raise ValueError("bad input")

        with self.assertLogs(LOGGER, level="INFO") as logs, self.assertRaises(ValueError):
            command()

        messages = [record.getMessage() for record in logs.records]
        self.assertEqual(messages[0], "call command")
        self.assertRegex(messages[1], r"^command took ")
        self.assertEqual(messages[2], "command failed")


class TestRetry(unittest.TestCase):

    def test_retries_until_success_and_keeps_metadata(self) -> None:
        calls = 0

        @retry(3, delay=0.0)
        def flaky(x: int) -> int:
            """Flaky docstring."""
            nonlocal calls
            calls += 1
            if calls < 3:
                raise TimeoutError("temporary")
            return x * 10

        self.assertEqual(flaky.__name__, "flaky")
        self.assertEqual(flaky.__doc__, "Flaky docstring.")
        self.assertEqual(flaky(2), 20)
        self.assertEqual(calls, 3)

    def test_reraises_after_exhausting_attempts(self) -> None:
        calls = 0

        @retry(2)
        def always_fails() -> None:
            nonlocal calls
            calls += 1
            raise ConnectionError("down")

        with self.assertRaises(ConnectionError):
            always_fails()

        self.assertEqual(calls, 2)

    def test_invalid_arguments_raise_value_error(self) -> None:
        cases = [(0, 0.0), (-1, 0.0), (True, 0.0), (2, -0.1), (2, True), (2, math.nan)]
        for attempts, delay in cases:
            with self.subTest(attempts=attempts, delay=delay), self.assertRaises(ValueError):
                retry(attempts, delay=delay)  # type: ignore[arg-type]

    def test_other_exceptions_are_not_retried(self) -> None:
        calls = 0

        @retry(3, exceptions=(TimeoutError,))
        def fails() -> None:
            nonlocal calls
            calls += 1
            raise KeyError("no retry")

        with self.assertRaises(KeyError):
            fails()

        self.assertEqual(calls, 1)

    def test_sleeps_between_attempts(self) -> None:
        @retry(3, delay=0.5)
        def fails() -> None:
            raise TimeoutError

        with patch("aquamonitor.infra.time.sleep") as sleep, self.assertRaises(TimeoutError), \
                self.assertLogs(LOGGER, level="WARNING"):
            fails()

        self.assertEqual(sleep.call_count, 2)
        sleep.assert_called_with(0.5)


class TestCached(unittest.TestCase):

    def test_caches_calls_and_supports_cache_clear(self) -> None:
        calls = 0

        @cached
        def compute(a: int, *, scale: int = 1) -> int:
            nonlocal calls
            calls += 1
            return (a + 1) * scale

        self.assertEqual(compute(2, scale=3), 9)
        self.assertEqual(compute(2, scale=3), 9)
        self.assertEqual(calls, 1)

        compute.cache_clear()  # type: ignore[attr-defined]
        self.assertEqual(compute(2, scale=3), 9)
        self.assertEqual(calls, 2)

    def test_unhashable_arguments_do_not_raise(self) -> None:
        calls = 0

        @cached
        def inspect_list(items: list[int]) -> int:
            nonlocal calls
            calls += 1
            return len(items)

        self.assertEqual(inspect_list([1, 2]), 2)
        self.assertEqual(inspect_list([1, 2]), 2)
        self.assertEqual(calls, 2)


class TestSetupLogging(unittest.TestCase):

    def setUp(self) -> None:
        root = logging.getLogger()
        self._saved = (root.handlers[:], root.level)
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "test.log")

    def tearDown(self) -> None:
        root = logging.getLogger()
        for handler in root.handlers:
            handler.close()
        root.handlers, level = self._saved[0], self._saved[1]
        root.setLevel(level)
        self.tmp.cleanup()

    def _read_log(self) -> str:
        for handler in logging.getLogger().handlers:
            handler.flush()
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    def test_writes_info_and_errors_but_not_debug(self) -> None:
        setup_logging(self.path)
        logger = logging.getLogger(LOGGER)
        logger.debug("hidden detail")
        logger.info("рівень води 3.72 м")
        logger.error("sensor offline")

        text = self._read_log()
        self.assertNotIn("hidden detail", text)
        self.assertRegex(text, r"\d{4}-\d{2}-\d{2} [\d:,]+ INFO aquamonitor: рівень води 3.72 м")
        self.assertIn("ERROR aquamonitor: sensor offline", text)

    def test_decorated_failure_reaches_the_file(self) -> None:
        setup_logging(self.path)

        @log_call
        def explode() -> None:
            raise RuntimeError("disk full")

        with self.assertRaises(RuntimeError):
            explode()

        text = self._read_log()
        self.assertIn("explode failed", text)
        self.assertIn("RuntimeError: disk full", text)

    def test_repeated_setup_replaces_handler(self) -> None:
        """force=True: a second call switches the file instead of adding a handler."""
        other = os.path.join(self.tmp.name, "other.log")
        setup_logging(self.path)
        setup_logging(other)
        logging.getLogger(LOGGER).info("only in other")

        self.assertEqual(len(logging.getLogger().handlers), 1)
        self.assertNotIn("only in other", self._read_log())


class TestAppConfig(unittest.TestCase):

    def test_defaults_live_in_one_place(self) -> None:
        config = AppConfig()

        self.assertEqual((config.period, config.group_by, config.horizon), ("P7D", "day", 12.0))

    def test_is_frozen_and_changed_with_replace(self) -> None:
        config = AppConfig()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(config, "horizon", 6.0)

        changed = dataclasses.replace(config, horizon=6)

        self.assertEqual(changed.horizon, 6.0)
        self.assertIsInstance(changed.horizon, float)
        self.assertEqual(config.horizon, 12.0)

    def test_invalid_values_raise_value_error(self) -> None:
        bad = [{"horizon": 0}, {"horizon": -1.5}, {"horizon": True}, {"horizon": "6"},
               {"horizon": math.nan}, {"horizon": math.inf}, {"period": ""},
               {"period": 7}, {"group_by": "  "}, {"group_by": None}]
        for kwargs in bad:
            with self.subTest(kwargs), self.assertRaises(ValueError):
                AppConfig(**kwargs)  # type: ignore[arg-type]

    def test_level_range_defaults_to_none_and_becomes_a_float_tuple(self) -> None:
        self.assertIsNone(AppConfig().level_range)
        config = AppConfig(level_range=[0, 5])  # type: ignore[arg-type]

        self.assertEqual(config.level_range, (0.0, 5.0))
        self.assertIsInstance(config.level_range, tuple)

    def test_alert_thresholds_become_a_float_triple(self) -> None:
        self.assertIsNone(AppConfig().alert_thresholds)
        config = AppConfig(alert_thresholds=[1, 2, 3.5])  # type: ignore[arg-type]

        self.assertEqual(config.alert_thresholds, (1.0, 2.0, 3.5))

    def test_invalid_alert_thresholds_raise_value_error(self) -> None:
        bad = [(1, 2), (1, 2, 3, 4), (3, 2, 1), (1, 1, 2), (1, 2, math.inf), (True, 2, 3),
               "1, 2", "a b c", 5]
        for thresholds in bad:
            with self.subTest(thresholds), self.assertRaises(ValueError):
                AppConfig(alert_thresholds=thresholds)  # type: ignore[arg-type]

    def test_invalid_level_range_raises_value_error(self) -> None:
        bad = [(5, 0), (1, 1), (0, math.nan), (0, math.inf), (True, 2), (1, 2, 3), "1", "a, b"]
        for level_range in bad:
            with self.subTest(level_range), self.assertRaises(ValueError):
                AppConfig(level_range=level_range)  # type: ignore[arg-type]


class TestLoadConfig(unittest.TestCase):
    """load_config moved here from cli.py; every file type gives an AppConfig."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_json_settings_override_defaults(self) -> None:
        path = self.write("config.json", json.dumps({"group_by": "week", "horizon": 6}))

        self.assertEqual(load_config(path), AppConfig(group_by="week", horizon=6.0))

    def test_ini_strings_are_converted_to_field_types(self) -> None:
        path = self.write("config.ini",
                          "[aquamonitor]\nperiod = P2D\ngroup_by = month\nhorizon = 0.5\n")
        config = load_config(path)

        self.assertEqual(config, AppConfig(period="P2D", group_by="month", horizon=0.5))
        self.assertIsInstance(config.horizon, float)

    def test_missing_file_gives_defaults_and_a_warning(self) -> None:
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            config = load_config(os.path.join(self.tmp.name, "absent.json"))

        self.assertEqual(config, AppConfig())
        self.assertIn("not found", logs.output[0])

    def test_ini_without_section_gives_defaults_and_a_warning(self) -> None:
        path = self.write("config.ini", "[other]\nhorizon = 3\n")
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            config = load_config(path)

        self.assertEqual(config, AppConfig())
        self.assertIn("No [aquamonitor] section", logs.output[0])

    def test_unknown_keys_are_logged_and_ignored(self) -> None:
        path = self.write("config.json", json.dumps({"horizon": 3, "colour": "red"}))
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            config = load_config(path)

        self.assertEqual(config, AppConfig(horizon=3.0))
        self.assertIn("'colour'", logs.output[0])

    def test_unsupported_extension_raises_value_error(self) -> None:
        path = self.write("config.txt", "content")
        with self.assertRaises(ValueError):
            load_config(path)

    def test_broken_files_raise_value_error(self) -> None:
        cases = {"list.json": "[1, 2]", "broken.json": "{oops", "broken.ini": "no section header"}
        for name, text in cases.items():
            path = self.write(name, text)
            with self.subTest(name), self.assertRaises(ValueError):
                load_config(path)

    def test_bad_horizon_raises_value_error(self) -> None:
        cases = {"zero.json": '{"horizon": 0}', "negative.json": '{"horizon": -2}',
                 "bool.json": '{"horizon": true}', "text.json": '{"horizon": "soon"}',
                 "nan.ini": "[aquamonitor]\nhorizon = nan\n",
                 "words.ini": "[aquamonitor]\nhorizon = twelve\n",
                 "negative.ini": "[aquamonitor]\nhorizon = -1\n"}
        for name, text in cases.items():
            path = self.write(name, text)
            with self.subTest(name), self.assertRaises(ValueError):
                load_config(path)


    def test_level_range_is_read_from_json_and_ini(self) -> None:
        cases = {"range.json": json.dumps({"level_range": [0.5, 4]}),
                 "comma.ini": "[aquamonitor]\nlevel_range = 0.5, 4\n",
                 "space.ini": "[aquamonitor]\nlevel_range = 0.5 4\n"}
        for name, text in cases.items():
            path = self.write(name, text)
            with self.subTest(name):
                self.assertEqual(load_config(path).level_range, (0.5, 4.0))

    def test_alert_thresholds_are_read_from_json_and_ini(self) -> None:
        cases = {"alarm.json": json.dumps({"alert_thresholds": [1.5, 2.5, 3.5]}),
                 "alarm.ini": "[aquamonitor]\nalert_thresholds = 1.5, 2.5, 3.5\n"}
        for name, text in cases.items():
            path = self.write(name, text)
            with self.subTest(name):
                self.assertEqual(load_config(path).alert_thresholds, (1.5, 2.5, 3.5))

    def test_bad_level_range_raises_value_error(self) -> None:
        cases = {"reversed.json": '{"level_range": [5, 0]}',
                 "one.json": '{"level_range": [1]}',
                 "words.ini": "[aquamonitor]\nlevel_range = low, high\n",
                 "nan.ini": "[aquamonitor]\nlevel_range = nan, 4\n"}
        for name, text in cases.items():
            path = self.write(name, text)
            with self.subTest(name), self.assertRaises(ValueError):
                load_config(path)

if __name__ == "__main__":
    unittest.main()
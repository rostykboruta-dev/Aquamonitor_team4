import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import get_args
from unittest.mock import patch

from aquamonitor.cli import main
from aquamonitor.domain import Period


SAMPLE = Path(__file__).parent / "data" / "usgs_sample.json"


class TestCLI(unittest.TestCase):
    """Unit tests for CLI interface and config loader"""

    def setUp(self) -> None:
        """Keep main() from creating aquamonitor.log in the working directory"""
        patcher = patch("aquamonitor.cli.setup_logging")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cli_fetch_requires_site_and_out(self) -> None:
        """Test that 'fetch' without --site and --out is rejected by the parser"""
        test_args = ["aquamonitor", "fetch", "--input", "test.json"]
        with patch("sys.argv", test_args), patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as ctx:
                main()

        self.assertEqual(ctx.exception.code, 2)

    def test_cli_without_command_exits_with_code_1(self) -> None:
        """Test that running 'aquamonitor' without a command prints help and exits with 1"""
        with (
            patch("sys.argv", ["aquamonitor"]),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            with self.assertRaises(SystemExit) as ctx:
                main()

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("usage", mock_stdout.getvalue())

    def run_main(self, *args: str) -> str:
        """Run main() with the given arguments and return what it printed"""
        with (
            patch("sys.argv", ["aquamonitor", *args]),
            patch("sys.stdout", new_callable=io.StringIO) as out,
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            main()
        return out.getvalue()

    def test_group_by_accepts_every_period(self) -> None:
        """Test that --group-by takes its choices from domain.Period"""
        for period in get_args(Period):
            with self.subTest(period):
                printed = self.run_main("report", "--input", str(SAMPLE), "--group-by", period)
                self.assertIn(f"({period.upper()})", printed)

    def test_group_by_rejects_an_unknown_period(self) -> None:
        """Test that the parser rejects a period that is not in domain.Period"""
        with self.assertRaises(SystemExit) as ctx:
            self.run_main("report", "--input", str(SAMPLE), "--group-by", "year")

        self.assertEqual(ctx.exception.code, 2)

    def test_report_plot_saves_histogram(self) -> None:
        """Test that 'report --plot' saves a PNG histogram next to the table"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            image = os.path.join(tmp_dir, "hist.png")
            printed = self.run_main("report", "--input", str(SAMPLE), "--plot", image)

            self.assertIn("SUMMARY REPORT", printed)
            with open(image, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")

    def test_forecast_plot_saves_line_plot(self) -> None:
        """Test that 'forecast --plot' saves the observed + forecast PNG"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            image = os.path.join(tmp_dir, "forecast.png")
            printed = self.run_main("forecast", "--input", str(SAMPLE), "--plot", image)

            self.assertIn("[PLOT] Saved forecast plot", printed)
            self.assertGreater(os.path.getsize(image), 0)

    def test_forecast_prints_metrics_when_data_is_long_enough(self) -> None:
        """Test that the 48-point sample allows a 1-hour (12 points) evaluation"""
        printed = self.run_main("forecast", "--input", str(SAMPLE), "--horizon", "1")

        self.assertIn("Quality on the last 1.0 h held out (12 points)", printed)
        self.assertIn("RMSE", printed)

    def test_forecast_too_long_for_the_data_still_prints_forecast(self) -> None:
        """Test that 12 hours on a 4-hour sample prints the forecast and a note, not an error"""
        printed = self.run_main("forecast", "--input", str(SAMPLE), "--horizon", "12")

        self.assertIn("NAIVE FORECAST", printed)
        self.assertIn("Not enough data to evaluate", printed)

    def test_plot_to_missing_folder_exits_with_code_1(self) -> None:
        """Test that a plot path in a folder that does not exist gives an error, not a traceback"""
        image = os.path.join("no_such_folder", "x.png")
        with self.assertRaises(SystemExit) as ctx:
            self.run_main("report", "--input", str(SAMPLE), "--plot", image)

        self.assertEqual(ctx.exception.code, 1)


class TestCLIConfig(unittest.TestCase):
    """The settings of the configuration file reach the commands; an argument wins."""

    def setUp(self) -> None:
        patcher = patch("aquamonitor.cli.setup_logging")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def config(self, settings: dict) -> str:
        path = os.path.join(self.tmp.name, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(settings, f)
        return path

    def run_main(self, *args: str) -> str:
        with (
            patch("sys.argv", ["aquamonitor", *args]),
            patch("sys.stdout", new_callable=io.StringIO) as out,
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            main()
        return out.getvalue()

    def test_horizon_comes_from_the_configuration(self) -> None:
        path = self.config({"horizon": 1})
        printed = self.run_main("--config", path, "forecast", "--input", str(SAMPLE))

        self.assertIn("Quality on the last 1.0 h held out (12 points)", printed)

    def test_argument_wins_over_the_configuration(self) -> None:
        path = self.config({"horizon": 1})
        printed = self.run_main("--config", path, "forecast", "--input", str(SAMPLE),
                                "--horizon", "2")

        self.assertIn("Quality on the last 2.0 h held out (24 points)", printed)

    def test_group_by_comes_from_the_configuration(self) -> None:
        path = self.config({"group_by": "week"})
        printed = self.run_main("--config", path, "report", "--input", str(SAMPLE))

        self.assertIn("(WEEK)", printed)

    def test_invalid_setting_exits_with_code_1(self) -> None:
        path = self.config({"horizon": -3})
        with self.assertRaises(SystemExit) as ctx:
            self.run_main("--config", path, "forecast", "--input", str(SAMPLE))

        self.assertEqual(ctx.exception.code, 1)


if __name__ == "__main__":
    unittest.main()

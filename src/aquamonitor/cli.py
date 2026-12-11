import argparse
import sys
from collections.abc import Callable
from typing import get_args

from aquamonitor.analytics import (
    build_level_histogram,
    build_time_series_plot,
    format_metrics_table,
)
from aquamonitor.domain import HydroError, Period
from aquamonitor.infra import AppConfig, load_config, setup_logging
from aquamonitor.services import build_report, fetch_to_file, load_series, run_forecast

# The defaults of the settings live in AppConfig; the help texts read them from here.
DEFAULTS = AppConfig()

Handler = Callable[[argparse.Namespace, AppConfig], None]


def _print_rejected(rejected: list[str]) -> None:
    """Print a short notice to stderr when cleaning dropped records."""
    if rejected:
        print(
            f"[CLEAN] Rejected {len(rejected)} records (details in the log).",
            file=sys.stderr,
        )


def _cmd_fetch(args: argparse.Namespace, config: AppConfig) -> None:
    """Handle the 'fetch' subcommand."""
    period = args.period or config.period
    count = fetch_to_file(args.site, period=period, out_path=args.out)
    print(f"[FETCH] Saved {count} records to {args.out}")


def _cmd_report(args: argparse.Namespace, config: AppConfig) -> None:
    """Handle the 'report' subcommand."""
    group_by = args.group_by or config.group_by
    loaded = load_series(args.input, args.sensor)
    _print_rejected(loaded.rejected)
    print(build_report(loaded.series, group_by))
    if args.plot:
        build_level_histogram(loaded.series, args.plot)
        print(f"[PLOT] Saved histogram to {args.plot}")


def _cmd_forecast(args: argparse.Namespace, config: AppConfig) -> None:
    """Handle the 'forecast' subcommand."""
    hours = args.horizon if args.horizon is not None else config.horizon
    loaded = load_series(args.input, args.sensor)
    _print_rejected(loaded.rejected)
    result = run_forecast(loaded.series, horizon_hours=hours)
    stamps = loaded.series.timestamps()
    last_val = next(
        val for val in reversed(loaded.series.values()) if val is not None
    )
    step = result.timestamps[0] - stamps[-1]

    print(f"\n=== {result.model.upper()} FORECAST FOR SENSOR: {result.sensor_id} ===")
    print(f"Last observation : {stamps[-1].isoformat()}  {last_val:.2f}")
    print(f"Horizon          : {hours} h ({len(result.values)} steps of {step})")
    print(
        f"Forecast         : {result.values[0]:.2f} for every step until "
        f"{result.timestamps[-1].isoformat()}"
    )
    if result.metrics is not None:
        print(f"\nQuality on the last {hours} h held out ({len(result.values)} points):")
        print(format_metrics_table(result.metrics))
    else:
        print(
            f"\n[METRICS] Not enough data to evaluate: need more than {len(result.values)} "
            f"points, the file has {len(stamps)}."
        )
    if args.plot:
        forecast_points = list(zip(result.timestamps, result.values))
        build_time_series_plot(loaded.series, args.plot, forecast=forecast_points)
        print(f"[PLOT] Saved forecast plot to {args.plot}")


def main() -> None:
    """Parse command-line arguments and execute the corresponding command."""
    parser = argparse.ArgumentParser(
        prog="aquamonitor",
        description="AquaMonitor — CLI tool for hydrological data processing and analysis",
    )
    parser.add_argument(
        "--config", default="config.json", help="Path to configuration file (.json / .ini)"
    )

    subparsers = parser.add_subparsers(dest="command", help="CLI commands")

    fetch_parser = subparsers.add_parser("fetch", help="Download USGS data to a file")
    fetch_parser.add_argument("--site", required=True, help="USGS site number, e.g. 01646500")
    fetch_parser.add_argument(
        "--period", help=f"ISO 8601 period, e.g. P7D (default {DEFAULTS.period})"
    )
    fetch_parser.add_argument("--out", required=True, help="Path to the output JSON file")
    fetch_parser.set_defaults(handler=_cmd_fetch)

    forecast_parser = subparsers.add_parser("forecast", help="Forecast hydrological indicators")
    forecast_parser.add_argument("--input", required=True, help="Path to input file")
    forecast_parser.add_argument("--sensor", help="Sensor id if the file has several")
    forecast_parser.add_argument(
        "--horizon", type=float,
        help=f"Forecast horizon in hours (default {DEFAULTS.horizon:g})",
    )
    forecast_parser.add_argument("--plot", help="Save the observed + forecast plot (PNG)")
    forecast_parser.set_defaults(handler=_cmd_forecast)

    report_parser = subparsers.add_parser("report", help="Generate summary report")
    report_parser.add_argument("--input", required=True, help="Path to input file")
    report_parser.add_argument("--sensor", help="Sensor id if the file has several")
    report_parser.add_argument("--plot", help="Save a histogram of levels (PNG)")
    report_parser.add_argument(
        "--group-by", choices=get_args(Period),
        help=f"Aggregation period (default {DEFAULTS.group_by})",
    )
    report_parser.set_defaults(handler=_cmd_report)

    args = parser.parse_args()
    setup_logging()

    try:
        config = load_config(args.config)
        handler: Handler | None = getattr(args, "handler", None)
        if handler is None:
            parser.print_help()
            sys.exit(1)
        handler(args, config)
    except (HydroError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
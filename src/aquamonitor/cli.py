import argparse
import sys

from aquamonitor.analytics import (
    build_level_histogram,
    build_time_series_plot,
    format_metrics_table,
    generate_console_report,
)
from aquamonitor.core import (
    evaluate_forecast,
    forecast_timestamps,
    hours_to_steps,
    linear_interpolate,
    naive_forecast,
)
from aquamonitor.dataio import clean_observations, fetch_usgs_json, parse_usgs_json
from aquamonitor.domain import HydroError, Observation, Series
from aquamonitor.infra import AppConfig, load_config, log_call, logger, setup_logging, timed

# The defaults of the settings live in AppConfig; the help texts read them from here.
DEFAULTS = AppConfig()


def _read_text(path: str) -> str:
    """Read a UTF-8 text file and return its content."""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _pick_series(observations: list[Observation], sensor_id: str | None) -> Series:
    """Build a Series for one sensor from a mixed list of observations.

    Raises:
        HydroError: If there are no observations, the sensor is unknown,
            or several sensors are present and none was chosen.
    """
    ids = sorted({obs.sensor_id for obs in observations})
    if not ids:
        raise HydroError("input contains no observations.")
    if sensor_id is None:
        if len(ids) > 1:
            raise HydroError(f"several sensors, choose one with --sensor: {', '.join(ids)}")
        sensor_id = ids[0]
    elif sensor_id not in ids:
        raise HydroError(f"sensor {sensor_id!r} not found; available: {', '.join(ids)}")
    return Series(sensor_id, [obs for obs in observations if obs.sensor_id == sensor_id])


def _load_series(path: str, sensor_id: str | None) -> Series:
    """Read a saved USGS JSON file, clean it and return one sensor as a Series."""
    observations, rejected = clean_observations(parse_usgs_json(_read_text(path)))
    if rejected:
        logger.warning("rejected %d records: %s", len(rejected), "; ".join(rejected[:5]))
        print(f"[CLEAN] Rejected {len(rejected)} records (details in the log).", file=sys.stderr)
    return _pick_series(observations, sensor_id)


@log_call
@timed
def _run_fetch(args: argparse.Namespace, config: AppConfig) -> None:
    """Download USGS data and save the JSON text to a file."""
    period = args.period or config.period
    text = fetch_usgs_json(args.site, period=period)
    count = len(parse_usgs_json(text))
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"[FETCH] Saved {count} records to {args.out}")


@log_call
@timed
def _run_report(args: argparse.Namespace, config: AppConfig) -> None:
    """Read a saved JSON file and print the summary report."""
    group_by = args.group_by or config.group_by
    series = _load_series(args.input, args.sensor)
    print(generate_console_report(series, group_by))
    if args.plot:
        build_level_histogram(series, args.plot)
        print(f"[PLOT] Saved histogram to {args.plot}")


@log_call
@timed
def _run_forecast(args: argparse.Namespace, config: AppConfig) -> None:
    """Fill gaps in a saved series and print a naive forecast for the horizon."""
    hours = args.horizon if args.horizon is not None else config.horizon
    series = _load_series(args.input, args.sensor)
    values = linear_interpolate(series)
    stamps = series.timestamps()
    steps = hours_to_steps(stamps, hours)
    forecast = naive_forecast(values, steps)
    times = forecast_timestamps(stamps, steps)
    print(f"\n=== NAIVE FORECAST FOR SENSOR: {series.sensor_id} ===")
    print(f"Last observation : {stamps[-1].isoformat()}  {values[-1]:.2f}")
    print(f"Horizon          : {hours} h ({steps} steps of {times[0] - stamps[-1]})")
    print(f"Forecast         : {forecast[0]:.2f} for every step until {times[-1].isoformat()}")
    if len(values) > steps:
        print(f"\nQuality on the last {hours} h held out ({steps} points):")
        print(format_metrics_table(evaluate_forecast(values, steps)))
    else:
        print(f"\n[METRICS] Not enough data to evaluate: need more than {steps} points, "
              f"the file has {len(values)}.")
    if args.plot:
        build_time_series_plot(series, args.plot, forecast=list(zip(times, forecast)))
        print(f"[PLOT] Saved forecast plot to {args.plot}")


def main() -> None:
    """Parse command-line arguments and execute the corresponding command"""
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

    forecast_parser = subparsers.add_parser("forecast", help="Forecast hydrological indicators")
    forecast_parser.add_argument("--input", required=True, help="Path to input file")
    forecast_parser.add_argument("--sensor", help="Sensor id if the file has several")
    forecast_parser.add_argument(
        "--horizon", type=float,
        help=f"Forecast horizon in hours (default {DEFAULTS.horizon:g})",
    )
    forecast_parser.add_argument("--plot", help="Save the observed + forecast plot (PNG)")

    report_parser = subparsers.add_parser("report", help="Generate summary report")
    report_parser.add_argument("--input", required=True, help="Path to input file")
    report_parser.add_argument("--sensor", help="Sensor id if the file has several")
    report_parser.add_argument("--plot", help="Save a histogram of levels (PNG)")
    report_parser.add_argument(
        "--group-by", choices=["day", "week", "month"],
        help=f"Aggregation period (default {DEFAULTS.group_by})",
    )

    args = parser.parse_args()

    setup_logging()

    try:
        config = load_config(args.config)
        if args.command == "fetch":
            _run_fetch(args, config)
        elif args.command == "report":
            _run_report(args, config)
        elif args.command == "forecast":
            _run_forecast(args, config)
        else:
            parser.print_help()
            sys.exit(1)
    except (HydroError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

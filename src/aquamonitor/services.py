from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from aquamonitor.analytics import Period, generate_console_report
from aquamonitor.core import (
    evaluate_forecast,
    forecast_timestamps,
    get_forecaster,
    hours_to_steps,
    linear_interpolate,
)
from aquamonitor.dataio import (
    ParseError,
    clean_observations,
    fetch_usgs_json,
    parse_log_line,
    parse_usgs_json,
)
from aquamonitor.domain import HydroError, Observation, Series
from aquamonitor.infra import log_call, logger, timed


@dataclass(frozen=True)
class LoadedSeries:
    """Result of loading, cleaning and selecting one sensor from an input file.

    Args:
        series: Cleaned observations of the chosen sensor.
        rejected: Log messages for records rejected during cleaning.
        sensors: Sorted list of all sensor IDs found in the file.
    """

    series: Series
    rejected: list[str]
    sensors: list[str]


@dataclass(frozen=True)
class ForecastResult:
    """Forecast output returned by the application layer.

    Temporary definition until ForecastResult is merged into domain.py.
    """

    sensor_id: str
    model: str
    timestamps: list[datetime]
    values: list[float]
    lower: list[float] | None = None
    upper: list[float] | None = None
    metrics: dict[str, float] | None = None

    def __post_init__(self) -> None:
        if len(self.timestamps) != len(self.values):
            raise HydroError("timestamps and values must have the same length.")
        if self.lower is not None and len(self.lower) != len(self.values):
            raise HydroError("lower must have the same length as values.")
        if self.upper is not None and len(self.upper) != len(self.values):
            raise HydroError("upper must have the same length as values.")
        if self.lower is not None and self.upper is not None:
            if any(low > high for low, high in zip(self.lower, self.upper)):
                raise HydroError("lower cannot exceed upper.")


# --- File reading helpers ---

def _read_observations(path: str) -> list[Observation]:
    """Read observations from a .json or .log file.

    Temporary helper until dataio.read_observations is merged.

    Raises:
        ParseError: If the file cannot be read, is empty or has an unknown extension.
    """
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix not in {".json", ".log"}:
        raise ParseError(f"unsupported file extension: {suffix or '<none>'}")
    text = file_path.read_text(encoding="utf-8")
    if not text.strip():
        raise ParseError(f"input file is empty: {path}")
    if suffix == ".json":
        return parse_usgs_json(text)
    observations: list[Observation] = []
    for line in text.splitlines():
        if line.strip():
            observations.append(parse_log_line(line))
    return observations


def _pick_series(observations: list[Observation], sensor_id: str | None) -> Series:
    """Build a Series for one sensor from cleaned observations.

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


# --- Application scenarios ---

@log_call
@timed
def load_series(path: str, sensor_id: str | None = None) -> LoadedSeries:
    """Read an input file, clean observations and select one sensor series.

    Args:
        path: Path to a .json or .log file with observations.
        sensor_id: Target sensor ID; optional if the file contains only one sensor.

    Returns:
        LoadedSeries: Selected series, rejected record log and all available sensor IDs.

    Raises:
        HydroError: If the file cannot be parsed, has no observations or the
            sensor selection is ambiguous or unknown.
    """
    raw = _read_observations(path)
    sensors = sorted({obs.sensor_id for obs in raw})
    observations, rejected = clean_observations(raw)
    if rejected:
        logger.warning("rejected %d records: %s", len(rejected), "; ".join(rejected[:5]))
    series = _pick_series(observations, sensor_id)
    return LoadedSeries(series=series, rejected=rejected, sensors=sensors)


@log_call
@timed
def fetch_to_file(site: str, period: str, out_path: str) -> int:
    """Download USGS gauge height data and save the JSON response to a file.

    Args:
        site: USGS site code, e.g. "01646500".
        period: ISO 8601 duration or interval, e.g. "P7D".
        out_path: Destination file path for the downloaded JSON.

    Returns:
        int: Number of observation records in the downloaded payload.

    Raises:
        ValueError: If site is empty.
        ParseError: If the network request fails or returns invalid JSON.
        OSError: If the output file cannot be written.
    """
    text = fetch_usgs_json(site, period=period)
    count = len(parse_usgs_json(text))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)
    return count


@log_call
@timed
def run_forecast(
    series: Series,
    horizon_hours: float,
    model: str = "naive",
) -> ForecastResult:
    """Fill gaps in a series, run a forecast model and evaluate it on held-out points.

    Args:
        series: Input time series for a single sensor.
        horizon_hours: Forecast horizon in hours (must be positive).
        model: Name of a forecast model registered in core.FORECASTERS.

    Returns:
        ForecastResult: Forecast timestamps, predicted values and hold-out metrics
            (or None if the series is not longer than the horizon).

    Raises:
        ValueError: If horizon_hours is not positive, model is unknown or timestamps
            cannot determine a step.
        MissingDataError: If the series has no known values to interpolate from.
    """
    if (
        isinstance(horizon_hours, bool)
        or not isinstance(horizon_hours, (int, float))
        or horizon_hours <= 0
    ):
        raise ValueError("horizon_hours must be a positive number.")
    forecaster = get_forecaster(model)
    values = linear_interpolate(series)
    stamps = series.timestamps()
    steps = hours_to_steps(stamps, horizon_hours)
    predicted = forecaster(values, steps)
    times = forecast_timestamps(stamps, steps)
    metrics = (
        evaluate_forecast(values, steps, forecaster)
        if len(values) > steps
        else None
    )
    return ForecastResult(
        sensor_id=series.sensor_id,
        model=model,
        timestamps=times,
        values=predicted,
        metrics=metrics,
    )


@log_call
@timed
def build_report(series: Series, period: Period = "day") -> str:
    """Build a plain-text summary report table for the series.

    Args:
        series: Time series containing hydrological observations.
        period: Aggregation interval ("day", "week" or "month").

    Returns:
        str: Formatted summary table.

    Raises:
        ValueError: If period is not supported.
    """
    return generate_console_report(series, period)
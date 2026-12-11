import math

import pandas as pd
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from aquamonitor.domain import ForecastResult, Observation, Period, Series

if TYPE_CHECKING:  # only for annotations: matplotlib is imported when a plot is built
    from matplotlib.axes import Axes
    from matplotlib.figure import Figure


def _week_key(moment: datetime) -> str:
    """Return the ISO 8601 week key, e.g. '2026-W01'."""
    year, week, _ = moment.isocalendar()
    return f"{year}-W{week:02d}"


_PERIOD_KEYS: dict[str, Callable[[datetime], str]] = {
    "day": lambda moment: moment.strftime("%Y-%m-%d"),
    "week": _week_key,
    "month": lambda moment: moment.strftime("%Y-%m"),
}


def aggregate_by_period(
    series: Series, period: Period = "day"
) -> dict[str, dict[str, float | int | None]]:
    """Group observations by day, week, or month and compute statistical aggregates.

    Weeks follow ISO 8601, so 2025-12-29 belongs to '2026-W01'.
    A period in which every value is missing gets None for min, max and avg.

    Args:
        series (Series): Time series containing hydrological observations.
        period (Literal["day", "week", "month"]): Aggregation period interval.
            Defaults to "day".

    Returns:
        dict[str, dict[str, float | int | None]]: A dictionary mapping each period
            key (e.g., 'YYYY-MM-DD', 'YYYY-Www', 'YYYY-MM') in chronological order
            to its statistical aggregates ('min', 'max', 'avg', 'count',
            'missing_count').

    Raises:
        ValueError: If an unsupported aggregation period is specified.
    """
    if period not in _PERIOD_KEYS:
        raise ValueError("Period must be one of: 'day', 'week', or 'month'")
    make_key = _PERIOD_KEYS[period]

    grouped: dict[str, list[Observation]] = {}
    for obs in series:
        grouped.setdefault(make_key(obs.timestamp), []).append(obs)

    result: dict[str, dict[str, float | int | None]] = {}
    for time_key, obs_list in grouped.items():
        valid_vals = [obs.value for obs in obs_list if obs.value is not None]
        if valid_vals:
            min_val: float | None = round(min(valid_vals), 2)
            max_val: float | None = round(max(valid_vals), 2)
            avg_val: float | None = round(sum(valid_vals) / len(valid_vals), 2)
        else:
            min_val = max_val = avg_val = None

        result[time_key] = {
            "min": min_val,
            "max": max_val,
            "avg": avg_val,
            "count": len(obs_list),
            "missing_count": len(obs_list) - len(valid_vals),
        }
    return result


def _fmt(value: float | None) -> str:
    """Format a statistic for the report table; None becomes a dash."""
    return f"{value:<8.2f}" if value is not None else f"{'-':<8}"


def generate_console_report(series: Series, period: Period = "day") -> str:
    """Build a consolidated summary report table; the caller prints it.

    A period without known values shows '-' instead of numbers.

    Args:
        series (Series): Time series containing hydrological observations.
        period (Literal["day", "week", "month"]): Aggregation period interval.
            Defaults to "day".

    Returns:
        str: The formatted plain-text console report.
    """
    stats = aggregate_by_period(series, period)

    header_title = {
        "day": "Date (YYYY-MM-DD)",
        "week": "Week (YYYY-Www)",
        "month": "Month (YYYY-MM)",
    }[period]  # period is already validated by aggregate_by_period

    lines = [
        f"\n=== SUMMARY REPORT FOR SENSOR: {series.sensor_id} ({period.upper()}) ===",
        f"{header_title:<20} | {'Min':<8} | {'Max':<8} | {'Avg':<8} | "
        f"{'Count':<6} | {'Missing':<8}",
        "-" * 74,
    ]

    for time_key, agg in stats.items():
        lines.append(
            f"{time_key:<20} | {_fmt(agg['min'])} | {_fmt(agg['max'])} | {_fmt(agg['avg'])} | "
            f"{agg['count']:<6} | {agg['missing_count']:<8}"
        )

    lines.append("-" * 74)
    return "\n".join(lines)


# Common look of every project plot; change it here, not in each function.
PLOT_STYLE: dict[str, Any] = {
    "figsize": (10, 4),
    "dpi": 100,
    "observed_color": "#1f77b4",
    "forecast_color": "#d62728",
    "grid_alpha": 0.3,
}


def styled_figure(title: str, xlabel: str, ylabel: str) -> tuple["Figure", "Axes"]:
    """Create a matplotlib figure and axes in the common project style.

    matplotlib is imported here, so the rest of the package works without it.
    The figure does not use pyplot and needs no window, which suits tests
    and the tkinter window of sprint 2.

    Returns:
        tuple: (Figure, Axes).
    """
    from matplotlib.figure import Figure

    fig = Figure(figsize=PLOT_STYLE["figsize"], dpi=PLOT_STYLE["dpi"])
    ax = fig.add_subplot()
    ax.set_title(title)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.grid(True, alpha=PLOT_STYLE["grid_alpha"])
    return fig, ax


def make_time_series_figure(
    series: Series,
    forecast: ForecastResult | list[tuple[datetime, float]] | None = None,
    unit: str = "m",
) -> "Figure":
    """Build a line plot of the observed levels and, optionally, the forecast.

    Missing values break the line instead of being drawn as zero. Nothing is
    saved: the caller saves the figure (fig.savefig) or shows it in the window
    (FigureCanvasTkAgg).

    Args:
        series (Series): Observed levels.
        forecast: Forecast points as (time, level) pairs or a ForecastResult with bounds.
        unit (str): Unit for the y axis label.

    Returns:
        Figure: Observed levels, optional forecast line and band when bounds are available.

    Raises:
        ValueError: If the series has no known values.
    """
    observations = list(series)
    if not any(obs.value is not None for obs in observations):
        raise ValueError("series has no values to plot.")
    fig, ax = styled_figure(f"Water level, sensor {series.sensor_id}", "Time (UTC)",
                            f"Level, {unit}")
    # matplotlib draws datetime values on the x axis, but its type hints list only numbers.
    times: Any = [obs.timestamp for obs in observations]
    ax.plot(times, [math.nan if obs.value is None else obs.value for obs in observations],
            color=PLOT_STYLE["observed_color"], label="Observed")
    if isinstance(forecast, ForecastResult):
        result = forecast
        forecast = list(zip(result.timestamps, result.values))
    else:
        result = None

    if forecast:
        forecast_times: Any = [moment for moment, _ in forecast]
        ax.plot(forecast_times, [value for _, value in forecast],
                color=PLOT_STYLE["forecast_color"], linestyle="--", label="Forecast")
        if result is not None and result.lower is not None and result.upper is not None:
            ax.fill_between(
                forecast_times,
                result.lower,
                result.upper,
                color=PLOT_STYLE["forecast_color"],
                alpha=0.2,
                label="Confidence band",
            )
    ax.legend()
    fig.autofmt_xdate()
    return fig


def make_level_histogram_figure(series: Series, bins: int = 20, unit: str = "m") -> "Figure":
    """Build a histogram of the observed levels (missing values are skipped).

    Raises:
        ValueError: If bins is not a positive integer or there are no known values.
    """
    if not isinstance(bins, int) or isinstance(bins, bool) or bins < 1:
        raise ValueError("bins must be a positive integer.")
    values = [obs.value for obs in series if obs.value is not None]
    if not values:
        raise ValueError("series has no values to plot.")
    fig, ax = styled_figure(f"Distribution of levels, sensor {series.sensor_id}",
                            f"Level, {unit}", "Number of observations")
    ax.hist(values, bins=bins, color=PLOT_STYLE["observed_color"])
    return fig


def build_time_series_plot(
    series: Series,
    output_path: str,
    forecast: list[tuple[datetime, float]] | None = None,
    unit: str = "m",
) -> None:
    """Save make_time_series_figure as an image (PNG) to output_path.

    Raises:
        ValueError: If the series has no known values.
    """
    make_time_series_figure(series, forecast, unit).savefig(output_path)


def build_level_histogram(series: Series, output_path: str, bins: int = 20,
                          unit: str = "m") -> None:
    """Save make_level_histogram_figure as an image (PNG) to output_path.

    Raises:
        ValueError: If bins is not a positive integer or there are no known values.
    """
    make_level_histogram_figure(series, bins, unit).savefig(output_path)


def format_metrics_table(metrics: dict[str, float], unit: str = "m") -> str:
    """Format forecast quality metrics as a console table.

    RMSE and MAE are shown in the series unit, MAPE in percent, R2 without a
    unit; a NaN metric (undefined, e.g. MAPE when all facts are 0) is a dash.

    Args:
        metrics (dict[str, float]): Result of core.calculate_metrics.
        unit (str): Unit of the series for RMSE and MAE.

    Returns:
        str: The table text; the caller prints it.
    """
    units = {"RMSE": unit, "MAE": unit, "MAPE": "%", "R2": ""}
    lines = [f"{'Metric':<8} | {'Value':>10}", "-" * 26]
    for name, value in metrics.items():
        shown = "-" if math.isnan(value) else f"{value:.4f}"
        lines.append(f"{name:<8} | {shown:>10} {units.get(name, '')}".rstrip())
    return "\n".join(lines)


# --- Pandas pipeline (week 5) ---
# DataFrames stay inside this module and the notebook (rule 4 of the spec); the other modules
# get plain values, e.g. lag_correlation returns a dict.

def series_to_frame(series: Series, column: str = "level") -> pd.DataFrame:
    """Return the series as a DataFrame with a UTC time index; a missing value is NaN.

    Raises:
        ValueError: If the series is empty.
    """
    observations = list(series)
    if not observations:
        raise ValueError("series is empty.")
    index = pd.DatetimeIndex(pd.to_datetime([obs.timestamp for obs in observations], utc=True),
                             name="time")
    values = [math.nan if obs.value is None else obs.value for obs in observations]
    return pd.DataFrame({column: values}, index=index, dtype=float)


def resample_frame(frame: pd.DataFrame, rule: str = "1h", how: str = "mean") -> pd.DataFrame:
    """Bring the data to a regular step: "1h" for hours, "1D" for days.

    Args:
        frame: Data with a time index (from series_to_frame).
        rule: pandas step, e.g. "1h", "1D".
        how: "mean" for levels, "sum" for rain; a step without any data stays NaN.

    Raises:
        ValueError: If how or rule is unknown.
    """
    resampled = frame.resample(rule)
    if how == "mean":
        return resampled.mean()
    if how == "sum":
        return resampled.sum(min_count=1)
    raise ValueError("how must be 'mean' or 'sum'.")


def smooth(frame: pd.DataFrame, window: str = "3h") -> pd.DataFrame:
    """Rolling mean over the last `window` of time (missing values are skipped)."""
    return frame.rolling(window, min_periods=1).mean()


def merge_level_and_rain(level: Series, rain: Series, rule: str = "1h") -> pd.DataFrame:
    """Put the level (mean per step) and the rain (sum per step) on one regular time index.

    The join is outer, so the index has no holes and shifting a column by n rows means
    n steps of time; a step without data of one kind is NaN in its column.

    Raises:
        ValueError: If a series is empty or the rule is unknown.
    """
    levels = resample_frame(series_to_frame(level, "level"), rule, "mean")
    rains = resample_frame(series_to_frame(rain, "rain"), rule, "sum")
    table = pd.merge(levels, rains, left_index=True, right_index=True, how="outer")
    return table.asfreq(rule)


def lag_correlation(level: Series, rain: Series, max_lag_hours: int = 48) -> dict[int, float]:
    """Correlation of the hourly level with the rain `lag` hours earlier, for lags 0..max_lag_hours.

    The lag with the highest correlation shows how many hours the river needs to react to
    rain. The values are plain floats (NaN where the correlation cannot be computed), so the
    window and the report can use them without pandas.

    Raises:
        ValueError: If max_lag_hours is not a non-negative integer or a series is empty.
    """
    if not isinstance(max_lag_hours, int) or isinstance(max_lag_hours, bool) or max_lag_hours < 0:
        raise ValueError("max_lag_hours must be a non-negative integer.")
    table = merge_level_and_rain(level, rain, "1h")
    return {lag: float(table["level"].corr(table["rain"].shift(lag)))
            for lag in range(max_lag_hours + 1)}

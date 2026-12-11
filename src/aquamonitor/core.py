import math
import random
import time
from bisect import bisect_left
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import numpy.typing as npt

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from aquamonitor.domain import MissingDataError, Observation, Series


# --- Input checks ---

def _checked_array(values: list[float], window: int) -> np.ndarray:
    """Validate rolling-statistics arguments and return values as a float64 array.

    The common case (a list of plain int and float) is checked in C-level
    calls; any other content goes through the slow loop, which finds the
    first bad item and raises the precise error.

    Raises:
        ValueError: If window is not a positive integer, values is empty or
            has NaN or infinity.
        TypeError: If values contains non-numeric items (including None).
    """
    if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
        raise ValueError("window must be an integer greater than 0.")
    if not len(values):
        raise ValueError("values must not be empty.")
    if set(map(type, values)) <= {int, float}:
        array = np.array(values, dtype=np.float64)
        if not np.isfinite(array).all():
            raise ValueError("values must be finite numbers (no NaN or infinity).")
        return array
    for value in values:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise TypeError("values must contain only numbers (no None).")
        if not math.isfinite(value):
            raise ValueError("values must be finite numbers (no NaN or infinity).")
    return np.array(values, dtype=np.float64)


def _validate(values: list[float], window: int) -> None:
    """Validate rolling-statistics arguments.

    Raises:
        ValueError: If window is not a positive integer, values is empty or
            has NaN or infinity.
        TypeError: If values contains non-numeric items (including None).
    """
    _checked_array(values, window)


def _check_horizon(horizon: int) -> None:
    """Raise ValueError if horizon is not a positive integer."""
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
        raise ValueError("horizon must be an integer greater than 0.")


# --- Rolling statistics ---

def _mean(chunk: list[float]) -> float:
    """Return the arithmetic mean of a window."""
    return sum(chunk) / len(chunk)


def _median(chunk: list[float]) -> float:
    """Return the median of a window."""
    ordered = sorted(chunk)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2


def _sample_std(chunk: list[float]) -> float:
    """Return the sample standard deviation (N - 1) of a window.

    A window with a single element yields 0.0.
    """
    if len(chunk) < 2:
        return 0.0
    mean = _mean(chunk)
    variance = sum((x - mean) ** 2 for x in chunk) / (len(chunk) - 1)
    return variance ** 0.5


def _rolling(
        values: list[float],
        window: int,
        stat: Callable[[list[float]], float],
) -> list[float]:
    """Apply a statistic to a trailing window ending at each position.

    At the start of the series, where fewer than `window` points are
    available, the statistic is computed over all points seen so far.
    The result has the same length as `values`.
    """
    _validate(values, window)
    return [
        float(stat(values[max(0, i - window + 1): i + 1]))
        for i in range(len(values))
    ]


# --- Vectorized rolling statistics (NumPy) ---

# Upper bound of elements in one temporary 2-D block (about 32 MB of float64),
# so memory stays flat for long series and wide windows.
_BLOCK_ELEMENTS = 1 << 22


def _blocks(array: np.ndarray, window: int, pad: float) -> Iterator[tuple[int, int, np.ndarray, np.ndarray]]:
    """Yield (start, stop, rows, count) blocks of trailing windows.

    `rows` is a 2-D view: row i is the window ending at position start + i,
    padded on the left with `pad` where fewer than `window` points exist yet.
    `count` holds the number of real points in each row.
    """
    size = array.size
    padded = np.concatenate((np.full(window - 1, pad), array))
    view = sliding_window_view(padded, window)
    step = max(1, _BLOCK_ELEMENTS // window)
    for start in range(0, size, step):
        stop = min(start + step, size)
        count = np.minimum(np.arange(start + 1, stop + 1), window)
        yield start, stop, view[start:stop], count


def _fast_mean(array: np.ndarray, window: int) -> np.ndarray:
    result = np.empty(array.size)
    for start, stop, rows, count in _blocks(array, window, 0.0):
        result[start:stop] = rows.sum(axis=1) / count
    return result


def _fast_median(array: np.ndarray, window: int) -> np.ndarray:
    result = np.empty(array.size)
    for start, stop, rows, count in _blocks(array, window, math.inf):
        if start >= window - 1:  # only full windows: partial sort is enough
            low_at, high_at = (window - 1) // 2, window // 2
            part = np.partition(rows, sorted({low_at, high_at}), axis=1)
            low, high = part[:, low_at], part[:, high_at]
            odd = window % 2 == 1
        else:  # padding (inf) sorts to the end, so the first `count` are real
            ordered = np.sort(rows, axis=1)
            index = np.arange(stop - start)
            low = ordered[index, (count - 1) // 2]
            high = ordered[index, count // 2]
            odd = count % 2 == 1
        result[start:stop] = np.where(odd, low, (low + high) / 2)
    return result


def _fast_std(array: np.ndarray, window: int) -> np.ndarray:
    result = np.empty(array.size)
    columns = np.arange(window)
    for start, stop, rows, count in _blocks(array, window, 0.0):
        deviation = rows - (rows.sum(axis=1) / count)[:, None]
        if start < window - 1:  # zero the padding so it does not count
            deviation[columns[None, :] < (window - count)[:, None]] = 0.0
        variance = np.einsum("ij,ij->i", deviation, deviation) / np.maximum(count - 1, 1)
        result[start:stop] = np.where(count > 1, np.sqrt(variance), 0.0)
    return result


def _vectorized(
        values: list[float],
        window: int,
        stat: Callable[[np.ndarray, int], np.ndarray],
) -> list[float]:
    """Validate, run a NumPy statistic and return a list of Python floats."""
    array = _checked_array(values, window)
    return stat(array, min(window, array.size)).tolist()


def moving_average(values: list[float], window: int) -> list[float]:
    """Calculate the moving average of a series (NumPy).

    Same result as moving_average_pure (up to floating-point rounding),
    but computed with NumPy.

    Args:
        values: Numeric time series values.
        window: Size of the trailing window, must be greater than 0.

    Returns:
        Moving averages, one per input value.

    Raises:
        ValueError: If window is invalid, values is empty or has NaN or infinity.
        TypeError: If values contains non-numeric items.
    """
    return _vectorized(values, window, _fast_mean)


def moving_median(values: list[float], window: int) -> list[float]:
    """Calculate the moving median of a series (NumPy).

    Same result as moving_median_pure, but computed with NumPy.

    Args:
        values: Numeric time series values.
        window: Size of the trailing window, must be greater than 0.

    Returns:
        Moving medians, one per input value.

    Raises:
        ValueError: If window is invalid, values is empty or has NaN or infinity.
        TypeError: If values contains non-numeric items.
    """
    return _vectorized(values, window, _fast_median)


def moving_std(values: list[float], window: int) -> list[float]:
    """Calculate the moving sample standard deviation of a series (NumPy).

    Uses Bessel's correction (N - 1); a window of one element gives 0.0.
    Same result as moving_std_pure (up to floating-point rounding).

    Args:
        values: Numeric time series values.
        window: Size of the trailing window, must be greater than 0.

    Returns:
        Moving standard deviations, one per input value.

    Raises:
        ValueError: If window is invalid, values is empty or has NaN or infinity.
        TypeError: If values contains non-numeric items.
    """
    return _vectorized(values, window, _fast_std)


# --- Pure Python reference versions (for tests and benchmarks) ---

def moving_average_pure(values: list[float], window: int) -> list[float]:
    """Moving average in pure Python; the reference for moving_average."""
    return _rolling(values, window, _mean)


def moving_median_pure(values: list[float], window: int) -> list[float]:
    """Moving median in pure Python; the reference for moving_median."""
    return _rolling(values, window, _median)


def moving_std_pure(values: list[float], window: int) -> list[float]:
    """Moving sample standard deviation in pure Python; the reference for moving_std."""
    return _rolling(values, window, _sample_std)


def benchmark_rolling(
    sizes: tuple[int, ...] = (1_000, 10_000, 100_000, 1_000_000),
    window: int = 10,
    repeats: int = 1,
    seed: int = 0,
) -> list[dict[str, str | int | float]]:
    """Measure Python and NumPy rolling statistics on reproducible inputs.

    Return one row per size and statistic, with the best duration in seconds
    over `repeats` runs and the Python/NumPy speedup. Input generation is not
    timed. Durations vary by machine. Invalid sizes, window or repeats raise
    ValueError.
    """
    for name, value in (("window", window), ("repeats", repeats)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer.")
    if not sizes or any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in sizes):
        raise ValueError("sizes must contain positive integers.")
    rng = random.Random(seed)
    rows: list[dict[str, str | int | float]] = []
    functions = (("average", moving_average_pure, moving_average),
                 ("median", moving_median_pure, moving_median),
                 ("std", moving_std_pure, moving_std))
    for size in sizes:
        values = [rng.random() for _ in range(size)]
        for name, pure, numpy_version in functions:
            durations = []
            for function in (pure, numpy_version):
                samples = []
                for _ in range(repeats):
                    start = time.perf_counter()
                    function(values, window)
                    samples.append(time.perf_counter() - start)
                durations.append(min(samples))
            python_seconds, numpy_seconds = durations
            rows.append({"size": size, "window": window, "statistic": name,
                         "python_seconds": python_seconds, "numpy_seconds": numpy_seconds,
                         "speedup": python_seconds / numpy_seconds if numpy_seconds else 0.0})
    return rows


# --- Gap filling ---

def _gap_context(series: Series) -> tuple[list[float | None], list[float], list[int]]:
    """Return values, timestamps in seconds and indexes of known values.

    Raises:
        TypeError: If series is not a Series.
        MissingDataError: If the series is not empty but has no known values.
    """
    if not isinstance(series, Series):
        raise TypeError("series must be a Series.")
    values = series.values()
    times = [moment.timestamp() for moment in series.timestamps()]
    known = [i for i, value in enumerate(values) if value is not None]
    if values and not known:
        raise MissingDataError("series has no values to interpolate from.")
    return values, times, known


def _value_at(values: list[float | None], i: int) -> float:
    """Return values[i] for an index of a known value (from _gap_context).

    The assert never fails at run time; it tells the type checker that the value is a float.
    """
    value = values[i]
    assert value is not None, "index of a missing value"
    return value


def _check_gap(seconds: float, limit: float | None) -> None:
    """Raise MissingDataError if a gap is longer than the limit in seconds."""
    if limit is not None and seconds > limit:
        raise MissingDataError(f"gap of {seconds / 3600:.1f} h is longer than allowed.")


def linear_interpolate(series: Series, max_gap: timedelta | None = None) -> list[float]:
    """Fill missing values (None) by linear interpolation in time.

    A gap between two known points is filled on the straight line between
    them, weighted by real time, so uneven steps are handled correctly.
    Gaps at the start or the end of the series take the nearest known value.

    Args:
        series: Time series with possible missing values.
        max_gap: Longest gap that may be filled (time between the known
            neighbours, or to the nearest known point at the edges);
            None means no limit.

    Returns:
        One value per observation, without None; an empty series gives [].

    Raises:
        TypeError: If series is not a Series.
        MissingDataError: If the series has no known values at all or a gap
            is longer than max_gap.
    """
    values, times, known = _gap_context(series)
    limit = None if max_gap is None else max_gap.total_seconds()
    result: list[float] = []
    for i, value in enumerate(values):
        if value is not None:
            result.append(value)
            continue
        k = bisect_left(known, i)
        if k == 0 or k == len(known):
            edge = known[min(k, len(known) - 1)]
            _check_gap(abs(times[edge] - times[i]), limit)
            result.append(_value_at(values, edge))
            continue
        left, right = known[k - 1], known[k]
        span = times[right] - times[left]
        _check_gap(span, limit)
        share = (times[i] - times[left]) / span if span else 0.0
        low, high = _value_at(values, left), _value_at(values, right)
        result.append(low + (high - low) * share)
    return result


def nearest_interpolate(series: Series) -> list[float]:
    """Fill missing values (None) with the value of the nearest known point in time.

    When both neighbours are equally far, the earlier one is used.

    Raises:
        TypeError: If series is not a Series.
        MissingDataError: If the series has no known values at all.
    """
    values, times, known = _gap_context(series)
    result: list[float] = []
    for i, value in enumerate(values):
        if value is None:
            k = bisect_left(known, i)
            neighbours = known[max(k - 1, 0): k + 1]
            value = _value_at(values, min(neighbours, key=lambda j: abs(times[j] - times[i])))
        result.append(value)
    return result


INTERPOLATORS: dict[str, Callable[[Series], list[float]]] = {
    "linear": linear_interpolate,
    "nearest": nearest_interpolate,
}


def interpolation_error(series: Series, method: str = "linear", every: int = 5) -> float:
    """Check interpolation quality on artificially removed points.

    Every `every`-th known point inside the series is hidden, the series is
    interpolated, and the restored values are compared with the true ones.

    Args:
        series: Series with enough known values.
        method: "linear" or "nearest".
        every: Hide each `every`-th known point (2 or more).

    Returns:
        Mean absolute error on the hidden points, in the unit of the series.

    Raises:
        ValueError: If method is unknown, every is less than 2, or the series
            is too short to hide any point.
    """
    if method not in INTERPOLATORS:
        raise ValueError(f"method must be one of {sorted(INTERPOLATORS)}.")
    if not isinstance(every, int) or isinstance(every, bool) or every < 2:
        raise ValueError("every must be an integer of at least 2.")
    values, _, known = _gap_context(series)
    hidden = {i for n, i in enumerate(known[1:-1], start=1) if n % every == 0}
    if not hidden:
        raise ValueError("series is too short to hide points for the check.")
    damaged = Series(series.sensor_id, [
        Observation(moment, series.sensor_id, None if i in hidden else values[i])
        for i, moment in enumerate(series.timestamps())
    ])
    restored = INTERPOLATORS[method](damaged)
    points = sorted(hidden)
    truth = [_value_at(values, i) for i in points]
    return calculate_metrics(truth, [restored[i] for i in points])["MAE"]


# --- Forecasting ---

# Every forecast model takes the history and the number of steps and returns the forecast.
Forecaster = Callable[[list[float], int], list[float]]


def naive_forecast(values: list[float], horizon: int) -> list[float]:
    """Forecast the next `horizon` steps by repeating the last value.

    This is the baseline model for Demonstration 1.

    Raises:
        ValueError: If horizon is not a positive integer, values is empty or
            has NaN or infinity.
        TypeError: If values contains non-numeric items (fill gaps first).
    """
    _check_horizon(horizon)
    _validate(values, 1)
    return [float(values[-1])] * horizon


# numpy.linalg returns arrays of "some float", so the helpers accept any float dtype.
Vector = npt.NDArray[np.floating[Any]]


def _least_squares(design: Vector, target: Vector) -> Vector:
    """Solve the least-squares problem design @ coef ≈ target.

    With independent columns the normal equations (XᵀX)·coef = Xᵀy are solved
    with numpy.linalg.solve. When the columns are dependent (a flat river makes
    the lag columns equal to the intercept) or there are fewer rows than
    columns, XᵀX cannot be inverted, so numpy.linalg.lstsq gives the solution
    with the smallest coefficients instead.
    """
    if np.linalg.matrix_rank(design) == design.shape[1]:
        gram = design.T @ design
        return np.linalg.solve(gram, design.T @ target)
    coef, *_ = np.linalg.lstsq(design, target, rcond=None)
    return coef


def _to_floats(forecast: Vector) -> list[float]:
    """Return the forecast as plain floats (NumPy stays inside core.py).

    Raises:
        ValueError: If the model produced NaN or infinity.
    """
    if not np.all(np.isfinite(forecast)):
        raise ValueError("the model produced NaN or infinity; the series cannot be fitted.")
    return [float(value) for value in forecast]


def ols_forecast(values: list[float], horizon: int, window: int | None = None) -> list[float]:
    """Forecast with a straight line fitted by ordinary least squares.

    The line level = a + b·t is fitted to the last `window` points (all points
    when window is None) through the normal equations, then continued for
    `horizon` steps.

    Raises:
        ValueError: If horizon or window is not a positive integer, fewer than
            two points are used for the fit, or values has NaN or infinity.
        TypeError: If values contains non-numeric items (fill gaps first).
    """
    _check_horizon(horizon)
    _validate(values, 1)
    if window is not None:
        _check_horizon(window)
    history = np.asarray(values[-window:] if window else values, dtype=np.float64)
    if history.size < 2:
        raise ValueError("at least two points are needed to fit a line.")
    steps = np.arange(history.size, dtype=np.float64)
    design = np.column_stack([np.ones_like(steps), steps])
    intercept, slope = _least_squares(design, history)
    future = np.arange(history.size, history.size + horizon, dtype=np.float64)
    return _to_floats(intercept + slope * future)


def _rain_vector(rain: list[float], needed: int, total: int) -> Vector:
    """Return the rain for steps 0..total-1; steps after the given rain are dry (0.0).

    Raises:
        ValueError: If rain covers fewer than `needed` steps or has a negative,
            NaN or infinite amount.
        TypeError: If rain contains non-numeric items.
    """
    if len(rain) < needed:
        raise ValueError(f"rain must cover the history: {needed} steps, got {len(rain)}.")
    _validate(rain, 1)
    if min(rain) < 0:
        raise ValueError("rain must not be negative.")
    known = np.asarray(rain[:total], dtype=np.float64)
    return np.concatenate([known, np.zeros(total - known.size)])


def ar_forecast(values: list[float], horizon: int, p: int = 3,
                rain: list[float] | None = None) -> list[float]:
    """Forecast with an autoregression AR(p), optionally driven by rain.

    The model is level[t] = c + Σ φ_i·level[t-i] + Σ γ_i·rain[t-i], i = 1..p,
    fitted by least squares on the history and then run step by step: every
    forecast point becomes a lag of the next one.

    Rain is an exogenous input aligned with `values` step by step (rain[i] is
    the rain of step i, e.g. a column of analytics.merge_level_and_rain). It
    must cover the history; amounts after it are the rain expected during the
    forecast, and steps without them count as dry. Bind it with
    functools.partial(ar_forecast, rain=...) to get a Forecaster: then
    evaluate_forecast and walk_forward cut the history and the rain that
    follows it is the "future" rain.

    Raises:
        ValueError: If horizon or p is not a positive integer, the history has
            no more than p points, values or rain has NaN or infinity, rain is
            negative or shorter than the history.
        TypeError: If values or rain contains non-numeric items.
    """
    _check_horizon(horizon)
    if not isinstance(p, int) or isinstance(p, bool) or p <= 0:
        raise ValueError("p must be an integer greater than 0.")
    _validate(values, 1)
    n = len(values)
    if n <= p:
        raise ValueError(f"AR({p}) needs more than {p} points of history, got {n}.")

    level = np.empty(n + horizon, dtype=np.float64)
    level[:n] = values
    rain_all = None if rain is None else _rain_vector(rain, n, n + horizon)

    def features(t: int) -> Vector:
        """Intercept, the p previous levels and (with rain) the p previous rain amounts."""
        parts = [np.ones(1), level[t - p:t][::-1]]
        if rain_all is not None:
            parts.append(rain_all[t - p:t][::-1])
        return np.concatenate(parts)

    design = np.vstack([features(t) for t in range(p, n)])
    coef = _least_squares(design, level[p:n])
    for t in range(n, n + horizon):
        level[t] = features(t) @ coef
    return _to_floats(level[n:])


# Models by name; a new model is added here and the CLI and the window find it.
# ar_forecast is registered without rain: rain belongs to a series, so it is bound
# with functools.partial where the rain is known.
FORECASTERS: dict[str, Forecaster] = {
    "naive": naive_forecast,
    "ols": ols_forecast,
    "ar": ar_forecast,
}


def get_forecaster(name: str) -> Forecaster:
    """Return the forecast model registered in FORECASTERS under `name`.

    Raises:
        ValueError: If no model has this name.
    """
    if not isinstance(name, str) or name not in FORECASTERS:
        raise ValueError(f"model must be one of {sorted(FORECASTERS)}, got {name!r}.")
    return FORECASTERS[name]


def _median_step(timestamps: list[datetime]) -> timedelta:
    """Return the median interval between timestamps.

    Raises:
        ValueError: If there are fewer than two timestamps or they do not increase.
    """
    if len(timestamps) < 2:
        raise ValueError("at least two timestamps are needed to know the step.")
    # statistics.median works with timedelta, but its type hints accept only numbers.
    steps = sorted(b - a for a, b in zip(timestamps, timestamps[1:]))
    mid = len(steps) // 2
    step = steps[mid] if len(steps) % 2 else (steps[mid - 1] + steps[mid]) / 2
    if step <= timedelta(0):
        raise ValueError("timestamps must increase.")
    return step


def hours_to_steps(timestamps: list[datetime], hours: float) -> int:
    """Convert a horizon in hours to a number of steps of the series.

    The step is the median interval between timestamps, so a few irregular
    gaps do not change it. For 5-minute data 12 hours give 144 steps.

    Raises:
        ValueError: If hours is not a positive finite number or is too large,
            there are fewer than two timestamps, or the timestamps do not increase.
    """
    if (not isinstance(hours, (int, float)) or isinstance(hours, bool)
            or not math.isfinite(hours) or hours <= 0):
        raise ValueError("hours must be a positive finite number.")
    step = _median_step(timestamps)
    try:
        return max(1, round(timedelta(hours=hours) / step))
    except OverflowError:
        raise ValueError(f"hours is too large: {hours}.") from None


def forecast_timestamps(timestamps: list[datetime], steps: int) -> list[datetime]:
    """Return the times of the next `steps` forecast points after the series.

    The step is the median interval between `timestamps`, so the result
    can be drawn on the time axis next to the facts.

    Raises:
        ValueError: If steps is not a positive integer or the step is unknown.
    """
    _check_horizon(steps)
    step = _median_step(timestamps)
    return [timestamps[-1] + step * n for n in range(1, steps + 1)]

def residual_confidence_band(
        predicted: list[float],
        residuals: list[float],
) -> tuple[list[float], list[float]] | None:
    """Build a symmetric prediction band from historical forecast errors.

    The band uses the empirical 95th percentile of absolute residuals
    as the half-width at every forecast step.

    Args:
        predicted: Forecast values for the future steps.
        residuals: Observed minus predicted values from historical forecasts.

    Returns:
        Lower and upper bounds, or None if fewer than two residuals are available.

    Raises:
        ValueError: If predicted is empty or any input or bound is non-finite.
        TypeError: If predicted or residuals contains non-numeric items.
    """
    forecast = _checked_array(predicted, 1)
    if not residuals:
        return None

    errors = _checked_array(residuals, 1)
    if errors.size < 2:
        return None

    half_width = np.quantile(np.abs(errors), 0.95)
    with np.errstate(over="ignore"):
        lower = forecast - half_width
        upper = forecast + half_width
    return _to_floats(lower), _to_floats(upper)


# --- Forecast quality ---

def calculate_metrics(y_true: list[float], y_pred: list[float]) -> dict[str, float]:
    """Compare a forecast with the facts: RMSE, MAE, MAPE (%) and R2.

    MAPE skips points where the true value is 0 and is NaN if all of them are 0.
    R2 is NaN when the true values are all equal.

    Raises:
        ValueError: If the lists are empty, have different lengths or have
            NaN or infinity.
        TypeError: If a list contains non-numeric items.
    """
    _validate(y_true, 1)
    _validate(y_pred, 1)
    if len(y_true) != len(y_pred):
        raise ValueError("y_true and y_pred must have the same length.")
    errors = [p - t for t, p in zip(y_true, y_pred)]
    ratios = [abs(e / t) for t, e in zip(y_true, errors) if t != 0]
    mean_true = _mean(y_true)
    total = sum((t - mean_true) ** 2 for t in y_true)
    return {
        "RMSE": math.sqrt(_mean([e * e for e in errors])),
        "MAE": _mean([abs(e) for e in errors]),
        "MAPE": _mean(ratios) * 100 if ratios else math.nan,
        "R2": 1 - sum(e * e for e in errors) / total if total else math.nan,
    }


def evaluate_forecast(
        values: list[float],
        horizon: int,
        forecaster: Forecaster = naive_forecast,
) -> dict[str, float]:
    """Hold out the last `horizon` points, forecast them and return the metrics.

    Args:
        values: Series without gaps (fill them with linear_interpolate first).
        horizon: Number of held-out points, in steps of the series.
        forecaster: Model `(history, horizon) -> forecast`, e.g. from
            FORECASTERS; naive by default.

    Raises:
        ValueError: If horizon is invalid, the series is not longer than it,
            or the series or the forecast has NaN or infinity.
    """
    _check_horizon(horizon)
    _validate(values, 1)
    if len(values) <= horizon:
        raise ValueError("series must be longer than the horizon.")
    return calculate_metrics(values[-horizon:], forecaster(values[:-horizon], horizon))


def walk_forward(
        values: list[float],
        horizon: int,
        min_train: int,
        forecaster: Forecaster = naive_forecast,
) -> dict[str, float]:
    """Average the metrics over windows that grow by `horizon` points each time.

    For each cut the model sees `values[:cut]` and forecasts the next `horizon`
    points; windows where a metric is NaN are left out of its average.

    Raises:
        ValueError: If horizon or min_train is invalid, the series is too
            short for one window, or the series or a forecast has NaN or infinity.
    """
    _check_horizon(horizon)
    _check_horizon(min_train)
    _validate(values, 1)
    cuts = range(min_train, len(values) - horizon + 1, horizon)
    if not cuts:
        raise ValueError("series is too short for walk-forward evaluation.")
    runs = [
        calculate_metrics(values[c:c + horizon], forecaster(values[:c], horizon))
        for c in cuts
    ]
    result: dict[str, float] = {}
    for name in runs[0]:
        good = [run[name] for run in runs if not math.isnan(run[name])]
        result[name] = _mean(good) if good else math.nan
    return result

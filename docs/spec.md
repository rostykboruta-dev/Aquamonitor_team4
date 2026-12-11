# Interface Specification (docs/spec.md)

---

## 0. Architecture

The package follows a layered architecture: a module may import only from the layers below
it, never from a layer above or from a module beside it. The application layer `services.py`
provides shared scenarios for the CLI, the tkinter window and the Jupyter report.

```
cli.py    ui.py    notebooks/report.ipynb       presentation
     \      |      /
       services.py                              application
     /      |      \
dataio.py  core.py  analytics.py                logic
     \      |      /
        domain.py                               model

infra.py — used by every layer, imports nothing from the package
```

### Modules and allowed imports

| Module | Layer | Role | May import from the package | Third-party libraries |
|:--|:--|:-:|:--|:--|
| `cli.py` | presentation | E | `services`, `analytics` (text formatting), `domain`, `infra` | — |
| `ui.py` | presentation | E | `services`, `analytics` (`Figure`), `domain`, `infra` | matplotlib (`FigureCanvasTkAgg`) |
| `notebooks/report.ipynb` | presentation | D | any module | pandas, matplotlib |
| `services.py` | application | E | `dataio`, `core`, `analytics`, `domain`, `infra` | — |
| `dataio.py` | logic | B | `domain`, `infra` | — |
| `core.py` | logic | C | `domain`, `infra` | numpy |
| `analytics.py` | logic | D | `domain`, `infra` | pandas, matplotlib (without `pyplot`) |
| `domain.py` | model | A | nothing | — |
| `infra.py` | cross-cutting | E | nothing | — |
| `__main__.py` | entry point | E | `cli`, `ui` | — |
| `__init__.py` | package | E | `domain` (re-exports its classes) | — |

`cli` and `ui` do not import each other; `__main__.py` decides which one to start.
The standard library (tkinter, argparse, urllib, logging and others) may be used where it is
needed.

### Rules

1. **Imports go only down**, as the table says. `tests/test_architecture.py` reads the imports
   of every module with `ast` and fails on a forbidden one.
2. **No user input or output below the presentation layer.** `services`, `dataio`, `core`,
   `analytics` and `domain` do not call `print`, `input`, `sys.exit` or `messagebox`; they
   return data, text or a `Figure`. Diagnostics go to `infra.logger`.
3. **Errors are exceptions; the presentation layer shows them.** Lower layers raise
   `HydroError` subclasses (`ValueError` for invalid arguments). `cli` prints `Error: ...` and
   exits with code 1; `ui` shows a message and keeps running.
4. **Modules exchange `domain` objects, `list`, `dict` and plain values.** NumPy arrays stay
   inside `core.py`; pandas objects stay inside `analytics.py` and the notebook.
5. **A plot is a `Figure`.** `analytics` builds `matplotlib.figure.Figure` without `pyplot`;
   the caller saves it (`fig.savefig`) or embeds it in the window (`FigureCanvasTkAgg`).
6. **Configuration is read once, at the entry point.** `infra.load_config` is called in
   `cli.main` / `ui.main`; the values are passed on as arguments, and lower layers do not open
   configuration files. Default values of the settings live only in `infra.AppConfig`; `cli`
   and `ui` take them from there, help texts included.
7. **Forecast models are interchangeable.** Every model has the signature
   `forecaster(values: list[float], horizon: int) -> list[float]`, is registered in
   `core.FORECASTERS` and is evaluated by `evaluate_forecast` / `walk_forward` without changes
   to them. Extra inputs such as precipitation are bound with `functools.partial`.
8. **Types shared between modules live in `domain.py` and in this file.** Changing them needs
   a pull request reviewed by the whole team.
9. **Values are frozen dataclasses.** Data that is created once and then only read or compared
   (`Observation`, `ForecastResult`, `LoadedSeries`, `Threshold` and `AlertEvent`) is a
   `@dataclass(frozen=True)` with its checks in `__post_init__`; a changed copy is made with
   `dataclasses.replace`. Classes with their own behaviour (`Series`, `Station`, `Basin`, the
   sensors) stay ordinary classes.
10. **Modules are grouped by topic.** Related functions stand together under a
    `# --- <Topic> ---` comment, and private helpers stand next to the functions that use them.

---

## 1. Data Model (`src/aquamonitor/domain.py`)

### Exceptions
* `HydroError(Exception)` — base exception of the project; also raised for invalid `Station` / `Basin` data.
* `SensorError(HydroError)` — invalid sensor, observation, unit or value (including a value outside the allowed range).
* `CalibrationError(SensorError)` — invalid calibration offset.
* `MissingDataError(HydroError)` — chronology violation in a `Series` (an earlier or a duplicate timestamp).
* `ThresholdError(HydroError)` — invalid alarm threshold: limits that are not finite numbers or do not grow.

### Units
* Project units: water level in **meters** (`m`), precipitation in millimeters (`mm`), temperature in `degC`.
* USGS reports gauge height in feet, so values from a source in other units are converted on input.
* `UNIT_FACTORS: dict[tuple[str, str], float]` — `("ft", "m"): 0.3048`, `("in", "mm"): 25.4`.
* `convert_units(value: float, from_unit: str, to_unit: str) -> float` — returns the value unchanged for the same unit;
  a non-number or an unknown pair of units raises `SensorError`.

### Types
* `Period = Literal["day", "week", "month"]` — aggregation period of a report (moved here from `analytics.py` in
  week 4). `analytics`, `services` and `cli` import it from `domain`; `cli` takes the choices of `--group-by` from
  `typing.get_args(Period)`, so a new period is added here and in `analytics` only.

### Classes
* **`Sensor(sensor_id: str, name: str, unit: str, calibration_offset: float = 0.0)`**
  * `apply_calibration(raw_value: float) -> float` — applies calibration offset.
  * `validate_value(value: float) -> None` — accepts any number; subclasses override it to reject values.
  * `measure(timestamp: datetime, raw_value: float | None, status: str | None = None, unit: str | None = None) -> Observation`
    — converts `raw_value` from `unit` to the sensor unit, applies the calibration offset (given in the sensor unit),
    validates the value and returns an observation of this sensor; `None` stays a missing value.
* **`LevelGauge(Sensor)`**: water level gauge in meters (`unit="m"`).
  * `max_depth: float = 15.0` — descriptive only, must be positive; not used for validation.
  * `level_range: tuple[float, float] | None = None` — allowed (minimum, maximum) level taken from the configuration;
    a level outside it raises `SensorError`; `None` disables the check.
* **`RainGauge(Sensor)`**: precipitation sensor (`unit="mm"`).
* **`TemperatureSensor(Sensor)`**: temperature sensor (`unit="degC"`).
* **`Observation(timestamp: datetime, sensor_id: str, value: float | None, status: str | None = None)`** — a frozen
  dataclass (rule 9).
  * `timestamp` must contain time zone information (`tzinfo`); `value` is a number (not `bool`) or `None`, and an `int`
    becomes `float`. An invalid field raises `SensorError`, also in `dataclasses.replace`.
  * `status` — data status from the source (`"Provisional"`, `"Approved"`), a non-empty string or `None`.
  * Two observations with equal fields are equal and have the same hash, so they can be compared with `==` and kept
    in a `set` or as `dict` keys. A field cannot be changed after creation (`dataclasses.FrozenInstanceError`); a
    changed copy is made with `dataclasses.replace`.
  * `is_missing() -> bool` — returns `True` if `value is None`.
  * `obs1 < obs2` (`__lt__`) — orders observations chronologically by `timestamp` (and `sensor_id` on a tie), so `sorted(...)` orders readings in time.
    `<=`, `>` and `>=` (week 7) use the same `(timestamp, sensor_id)` key, so two readings of the same time and sensor
    are neither earlier nor later than each other, even when their values differ (`==` compares all fields).
* **`Series(sensor_id: str, observations: list[Observation] | None = None)`**
  * `add_observation(obs: Observation)` — checks `sensor_id` and that time strictly increases
    (`MissingDataError` for an earlier or a duplicate timestamp).
  * `values() -> list[float | None]` — returns all values.
  * `timestamps() -> list[datetime]` — returns all timestamps.
  * `get_valid_observations() -> list[Observation]` — returns observations without missing values.
  * `count_missing() -> int` — returns number of missing values.
  * `len(series)` and `for obs in series` — number of observations and iteration in chronological order.
  * `series[i]`, `series[a:b]`, `series1 == series2` and `repr(series)` — indexing returns an `Observation`, slicing returns a new `Series` (a negative step that would reverse two or more observations, e.g. `series[::-1]`,
    raises `MissingDataError` with a message that suggests `list(series)[::-1]`), and equality compares `sensor_id` and observations.
* **`ForecastResult`** — a frozen dataclass (rule 9): `sensor_id: str`, `model: str`, `timestamps: list[datetime]`,
  `values: list[float]`, `lower: list[float] | None = None`, `upper: list[float] | None = None`,
  `metrics: dict[str, float] | None = None`.
  * At least one point; `timestamps` are timezone-aware and strictly increase; `values`, `lower` and `upper` are
    lists of finite numbers (not `bool`) as long as `timestamps`. Numbers become `float`, and the lists are copied.
  * `lower` and `upper` are given together or not at all; `lower` greater than `upper` at any point is an error.
  * `metrics` maps names to numbers; NaN is allowed, because MAPE and R2 can be undefined. `None` means not evaluated.
  * Any invalid field raises `HydroError`, also in `dataclasses.replace`.

### Alarm model (week 6, role A)
* **`AlertLevel(IntEnum)`** — `NORMAL = 0`, `WATCH = 1`, `WARNING = 2`, `DANGER = 3`; the levels compare in this
  order, so the highest level of several is `max(...)`.
* **`Threshold(watch: float, warning: float, danger: float)`** — a frozen dataclass (rule 9): the levels from which
  WATCH, WARNING and DANGER start, in the unit of the series (meters for water level). A value equal to a limit
  already belongs to the higher level. Limits that are not finite numbers (`bool` is not a number) or do not grow
  (`watch < warning < danger`) raise `ThresholdError`; numbers become `float`. The values for a gauge come from the
  configuration (role E), `domain` has no defaults.
  * `level_of(value: float | None) -> AlertLevel` — alert level of one value; a missing value is `NORMAL`.
  * `evaluate(series: Series) -> list[AlertEvent]` — episodes of the series at WATCH or higher, in time order.
    Consecutive known values at the same level form one event, a change of the level starts a new one; missing
    values are skipped and do not split an event. A calm or empty series gives `[]`.
  * `to_dict() -> dict` and `Threshold.from_dict(data)` (week 7) — `{"schema_version": 1, "watch", "warning", "danger"}`,
    so the limits can be kept in a JSON file; bad data raises `HydroError` as in section "Serialization", limits that are
    not finite numbers or do not grow raise `ThresholdError`.
* **`AlertEvent`** — a frozen dataclass: `sensor_id: str`, `level: AlertLevel`, `start: datetime`, `end: datetime`
  (times of the first and the last observation of the episode), `peak: float` (the highest value in it).
* The window's alarm panel uses `threshold.level_of(...)` and `threshold.evaluate(series)` directly.

### Serialization
* `SCHEMA_VERSION = 1`.
* `to_dict() -> dict` of `Observation`, `Series`, `ForecastResult` and `Threshold` returns plain values.
  Every dictionary carries `"schema_version": 1`; times are `datetime.isoformat()` strings.
  * `Observation` — `timestamp`, `sensor_id`, `value`, `status`.
  * `Series` — `sensor_id` and `observations`, the list of `Observation.to_dict()`.
  * `ForecastResult` — its fields; `lower`, `upper` and `metrics` may be `None`. Metrics can include NaN;
    Python's default `json.dumps` writes NaN as a non-standard token, which strict JSON readers may reject.
  * `Threshold` — `watch`, `warning`, `danger`.
* `from_dict(data: dict)` (a class method of each of them) builds the object back with the checks of its constructor.
  * Data that is not a `dict`, a `schema_version` other than the integer `1` (also a missing one, `"1"`, `1.0` or
    `True`), a missing key or a time that is not an ISO 8601 string raise `HydroError`.
  * An invalid value raises the error of the constructor: `SensorError` for an observation, `MissingDataError` for
    times of a series that do not increase, `HydroError` for a forecast.
  * `status` of an observation and `lower`, `upper` and `metrics` of a forecast may be missing; they become `None`.
* **`Station(code: str, name: str, latitude: float | None = None, longitude: float | None = None)`** — composition of sensors.
  * `add_sensor(sensor: Sensor)`, `get_sensor(sensor_id: str) -> Sensor`, `sensors -> list[Sensor]`, `len(station)`.
  * Empty code or name, latitude outside ±90 or longitude outside ±180 raise `HydroError`;
    a duplicate or unknown sensor raises `SensorError`.
* **`Basin(name: str)`** — collection of stations.
  * `add_station(station: Station)`, `get_station(code: str) -> Station`, `stations -> list[Station]`, `len(basin)`.
  * Empty name, duplicate or unknown station raise `HydroError`.

---

## 2. Data Module (`src/aquamonitor/dataio.py`)

**Implemented**
* `ParseError(HydroError)` — read or parse error (network failures too).
* `GAUGE_HEIGHT = "00065"` — USGS parameter code of the gauge height, the default `parameter` below and the suffix of `sensor_id`.
* `USGS_URL` — base URL of the USGS continuous-items API used by `build_usgs_url`.
* `build_usgs_url(site, parameter=GAUGE_HEIGHT, period="P7D") -> str` — request URL; site "01646500" or "usgs-01646500" becomes "USGS-01646500".
* `fetch_usgs_json(site, parameter=GAUGE_HEIGHT, period="P7D", timeout=30.0) -> str` — follows `rel="next"` (up to `MAX_PAGES`), merges pages into one FeatureCollection.
* `parse_usgs_json(json_str) -> list[Observation]` — UTC time, `null` -> `None`, sorted by `(sensor_id, time)`. `sensor_id` = `<site>-<parameter>`, e.g. `USGS-01646500-00065`. Values in feet (`unit_of_measure == "ft"`) are converted to meters with `convert_units`; other units stay as they are. `approval_status` goes to `Observation.status`. Returns all sensors together; filter one `sensor_id` before creating a `Series`.
* `parse_log_line(line) -> Observation` — format: `<time> | <site> | <value or --> | <flag A/P/E>`, e.g. `2026-10-18 12:00:00 | 01646500 | 3.72 | A`. No offset = UTC, `--` = missing, value in meters, flag becomes status (A=Approved, P=Provisional, E=Estimated). `sensor_id` = `USGS-<site>-00065`, the same as in `parse_usgs_json`: the site code is upper-cased and gets the `USGS-` prefix if it has none, and the `-00065` suffix is added unless it is already there (`01646500`, `usgs-01646500` and `USGS-01646500-00065` give the same `sensor_id`). Errors: `ParseError` with the line text.
* `read_observations(path: str | os.PathLike[str]) -> list[Observation]` — reads `.json` or `.log`, selecting the
  parser by case-insensitive extension. Log comments and blank lines are skipped; results are sorted by
  `(sensor_id, timestamp)`. Unsupported formats, empty files, decoding and parsing errors raise `ParseError`;
  file access errors raise `OSError`.
* `stream_observations(path: str | os.PathLike[str]) -> Iterator[Observation]` — reads a station log line by line
  (UTF-8, a byte order mark is allowed) and yields `parse_log_line` of every line in file order,
  unsorted, so the memory does not grow with the size of the file. Empty lines and `#` comments are skipped, as in
  `read_observations`. The file is closed when the generator is exhausted or closed.
  Nothing happens until the first `next()`: a file that cannot be opened or read, text that is not UTF-8 and a line
  that is not in the log format raise `ParseError` from `next()` (`<file>:<line number>: ...` for a bad line); the
  observations before a bad line have already been yielded. An empty file yields nothing.
* `ArchiveReader(path: str | os.PathLike[str], member: str | None = None)` — context manager (`__enter__` / `__exit__`)
  for `.zip` and `.gz` archives wrapping `.json` or `.log` data (e.g. `station.log.gz` or a `.zip` archive).
  Inside `with ArchiveReader(path) as archive:`, iterating (`for obs in archive`) yields observations lazily for `.log`
  files; `archive.iter_observations()` is the equivalent explicit method, and `archive.read_observations()` returns
  a sorted list. `archive.close()` closes the open handles; the context manager also closes them on exit or error.
  Unsupported extensions, missing files, corrupted archives, ambiguous members and malformed data raise `ParseError`.
* `clean_observations(observations, min_value=-3.0, max_value=30.0, window=5, n_sigmas=5.0, min_deviation=0.15) -> tuple[list[Observation], list[str]]` — values in meters; UTC, drops duplicate timestamps, out-of-range values and spikes (Hampel filter per sensor: a value farther than `n_sigmas` robust deviations and `min_deviation` from the median of `window` neighbours on each side); `None` is kept. An observation that is not in UTC is replaced by a UTC copy made with `dataclasses.replace`; the input observations are not changed. Returns (cleaned, log of rejected with the reason). Non-positive `window`, `n_sigmas` or `min_deviation` raise `ValueError`. `Series` rejects duplicate timestamps, so call this before creating a `Series`.
* Data sources checked on 2026-11-01: USGS Water Data API and NOAA NCEI Access Data Service (daily `PRCP` in mm) answer; Kaggle downloads need an account and an API key.

Added in week 7 (role B):
* `generate_synthetic_observations(start, count=672, step_minutes=15, sensor_id="SYN-0001-00065", base=1.5,
  daily_amplitude=0.2, trend_per_day=0.01, noise=0.02, missing_share=0.02, outlier_share=0.005, seed=None)
  -> list[Observation]` — a water level series in meters (base + trend + daily cycle + noise) as a backup source
  when USGS is not available. A `missing_share` of the values are gaps (`None`) and an `outlier_share` are 1 m above
  or below, so cleaning and gap filling can be shown on it; status is `"Synthetic"`; the same `seed` gives the same
  series. A `start` without a time zone, a non-positive `count` or `step_minutes`, a negative `noise` or a share
  outside [0, 1) raise `ValueError`.
* `export_csv(observations, path, encoding="utf-8", delimiter=",", decimals=3) -> int` — columns `time` (ISO, UTC),
  `sensor_id`, `value` (`decimals` digits; a gap is an empty cell), `status`; returns the number of rows.
* `export_forecast_csv(result: ForecastResult, path, encoding="utf-8", delimiter=",", decimals=3) -> int` — columns
  `time`, `value` and, when the forecast has a band, `lower`, `upper`.
* `export_json(observations, path, encoding="utf-8", indent=2) -> int` — `{"schema_version": 1, "observations":
  [Observation.to_dict(), ...]}`, so `Observation.from_dict` reads every item back; non-Latin text is not escaped.
* For all exports an unknown encoding, a delimiter that is not one character or negative `decimals` raise
  `ValueError`; a text that the encoding cannot write raises `UnicodeEncodeError`; a file that cannot be written
  raises `OSError`.


---

## 3. Computational Core (`src/aquamonitor/core.py`)

* `moving_average(values: list[float], window: int) -> list[float]` — calculates moving average.
* `moving_median(values: list[float], window: int) -> list[float]` — calculates moving median.
* `moving_std(values: list[float], window: int) -> list[float]` — calculates moving sample standard deviation (N - 1); a window of one element gives 0.0.
* `linear_interpolate(series: Series, max_gap: timedelta | None = None) -> list[float]` — restores missing values (`None`) in a `Series`; a gap longer than `max_gap` raises `MissingDataError`.
* `calculate_metrics(y_true: list[float], y_pred: list[float]) -> dict[str, float]` — returns `{"RMSE", "MAE", "MAPE", "R2"}`; MAPE is in percent and skips points where the true value is 0; MAPE and R2 are `NaN` when they are undefined; empty lists or different lengths raise `ValueError`.

Added in week 2 (role C):
* `linear_interpolate` fills `None` linearly in real time between the known neighbours; gaps at the start or the end
  take the nearest known value; an empty series gives `[]`; a series with no known values raises `MissingDataError`;
  a non-`Series` argument raises `TypeError`.
* `nearest_interpolate(series: Series) -> list[float]` — fills `None` with the nearest known value in time
  (the earlier one on a tie); same errors as `linear_interpolate`.
* `interpolation_error(series: Series, method: str = "linear", every: int = 5) -> float` — hides every `every`-th
  known point inside the series, interpolates (`"linear"` or `"nearest"`) and returns the mean absolute error
  on the hidden points; bad `method`, `every < 2` or a too short series raise `ValueError`.
* `naive_forecast(values: list[float], horizon: int) -> list[float]` — repeats the last value `horizon` times
  (baseline for Demonstration 1); `horizon` is counted in steps of the series.
* `hours_to_steps(timestamps: list[datetime], hours: float) -> int` — converts a horizon in hours to steps using
  the median interval between timestamps (5-minute data: 12 hours = 144 steps).

Added in week 3 (role C):
* `INTERPOLATORS` maps `"linear"` and `"nearest"` to their interpolation functions.
* `evaluate_forecast(values: list[float], horizon: int, forecaster=naive_forecast) -> dict[str, float]` — holds out the last `horizon` points, forecasts them from the rest and returns the `calculate_metrics` result; this is what `forecast` in the CLI calls for Demonstration 1. The series must be longer than `horizon` and without gaps.
* `walk_forward(values: list[float], horizon: int, min_train: int, forecaster=naive_forecast) -> dict[str, float]` — moves the cut forward by `horizon` points from `min_train`, forecasts the next `horizon` points each time and averages the metrics (windows where a metric is `NaN` are left out of its average); a too short series raises `ValueError`.
* `forecast_timestamps(timestamps: list[datetime], steps: int) -> list[datetime]` — times of the next `steps` forecast points, step = median interval; used to draw "facts + forecast" on the time axis.

Added in week 4 (role C):
* `Forecaster = Callable[[list[float], int], list[float]]` — the type of every forecast model: history and number of
  steps in, forecast out; `evaluate_forecast` and `walk_forward` take `forecaster: Forecaster`.
* `Vector` is the NumPy floating-array type alias used for regression computations inside `core`.
* `FORECASTERS: dict[str, Forecaster]` — models by name: `"naive"`, `"ols"` and `"ar"`. A new model is added here
  and must work with `evaluate_forecast` and `walk_forward` unchanged; a test runs every registered model through them.
* `get_forecaster(name: str) -> Forecaster` — returns the model; an unknown name raises `ValueError` that lists the
  available names.
* NaN and infinity are bad data: the rolling statistics, `naive_forecast`, `calculate_metrics`, `evaluate_forecast`
  and `walk_forward` raise `ValueError` for them, also when a model returns them.
* `hours_to_steps` raises `ValueError` for NaN, infinity or too many hours (before, `--horizon inf` crashed the CLI
  with `OverflowError`).
* Convention of the module: functions that need time (gap filling, `hours_to_steps`, `forecast_timestamps`) take a
  `Series` or its timestamps; pure computations (rolling statistics, forecasts, metrics) take `list[float]`.

Added in week 6 (role C):
* `ols_forecast(values: list[float], horizon: int, window: int | None = None) -> list[float]` — a straight line
  `a + b·t` fitted by ordinary least squares to the last `window` points (all when `None`) through the normal
  equations `(XᵀX)·coef = Xᵀy` (`numpy.linalg.solve`), continued for `horizon` steps. Fewer than two points for the
  fit raise `ValueError`. Registered as `"ols"`.
* `ar_forecast(values: list[float], horizon: int, p: int = 3, rain: list[float] | None = None) -> list[float]` —
  autoregression `level[t] = c + Σ φᵢ·level[t-i] + Σ γᵢ·rain[t-i]`, `i = 1..p`, fitted by least squares and run
  step by step (each forecast point is a lag of the next one). Registered as `"ar"` (without rain).
  * `rain` is an exogenous input aligned with `values` step by step (e.g. the `rain` column of
    `analytics.merge_level_and_rain`). It must cover the history; amounts after it are the rain expected during the
    forecast, and missing ones count as dry (`0.0`). Rain is bound with `functools.partial(ar_forecast, rain=...)`
    (rule 7), so `evaluate_forecast` and `walk_forward` work unchanged: the rain after the cut is the "future" rain.
  * `p` that is not a positive integer, a history of no more than `p` points, rain shorter than the history,
    negative rain and NaN or infinity raise `ValueError`.
* Both models solve the normal equations when the columns are independent; when they are not (a flat river makes
  the lag columns equal to the intercept) or there are fewer rows than coefficients, `numpy.linalg.lstsq` gives the
  solution with the smallest coefficients. NumPy stays inside `core.py`: the models return plain `float`s, and a
  forecast with NaN or infinity raises `ValueError`.


Added in week 7 (role C):
* `residual_confidence_band(predicted, residuals)` returns `(lower, upper)` as lists of floats,
  or `None` when fewer than two residuals are available. It uses the NumPy 95th percentile of
  the absolute residuals as the half-width at every forecast step.
* An empty forecast or non-finite input or bounds raise `ValueError`. Non-numeric input
  raises `TypeError`.


Added in week 5 (role C):
* `moving_average`, `moving_median` and `moving_std` are vectorized with NumPy (`numpy` is allowed in `core.py`
  only, rule 4). Input and output stay `list[float]`: the result has plain Python `float`s, never NumPy types.
  Windows, the start of the series (fewer than `window` points), results and errors are as before.
* The results equal the pure Python ones up to floating-point rounding (about 1e-14), not bit for bit, so
  compare them with a tolerance (`math.isclose`, `assertAlmostEqual`) and not with `==`.
* `moving_average_pure`, `moving_median_pure` and `moving_std_pure` — the pure Python versions, kept as the
  reference for tests and benchmarks; the other modules call the NumPy ones.
* `benchmark_rolling(sizes=(1000, 10000, 100000, 1000000), window=10, repeats=1, seed=0)`
  returns rows with `size`, `window`, `statistic`, `python_seconds`, `numpy_seconds` and `speedup`.
  It measures the best duration across repetitions on identical seeded inputs, excluding data generation.
  Invalid sizes, window or repeats raise `ValueError`. Timings depend on the machine.
* The input is validated by `_validate` with C-level calls for a plain list of `int` / `float`; the errors and their
  messages are the same as before. Long series are processed in blocks of about 32 MB (`_BLOCK_ELEMENTS`).
* Speed-up on 10^3-10^6 points (`bench_rolling.py`, window 10 and 100): average 5-16x, median 3.5-15x,
  std 9-20x; the median gains least (10^6 points: 3.5x and 3.9x), std most (15x and 20x).
  The cost is still O(n * window).


---

## 4. Analytics (`src/aquamonitor/analytics.py`)

* `Period` is imported from `domain` (section 1); every period has a grouping key in `analytics`.
* `aggregate_by_period(series: Series, period: Period = "day") -> dict[str, dict[str, float | int | None]]`
  — groups observations by period and computes statistics.
  * Keys: `"YYYY-MM-DD"` (day), `"YYYY-Www"` (ISO 8601 week, e.g. 2025-12-29 belongs to `"2026-W01"`), `"YYYY-MM"` (month);
    grouping uses the time zone of the timestamps (UTC for USGS data); keys go in chronological order.
  * Values: `{"min", "max", "avg", "count", "missing_count"}`; `min`/`max`/`avg` are rounded to 2 digits and are
    `None` for a period in which every value is missing.
  * An unknown `period` raises `ValueError` (checked before the loop, so also for an empty series).
* `generate_console_report(series: Series, period: Period = "day") -> str` — returns the summary table as text;
  it does not print (the CLI prints it). A `None` statistic is shown as `-`.

Pandas pipeline (week 5, role D). DataFrames do not leave `analytics` and the notebook (rule 4 of section 0):
* `series_to_frame(series: Series, column: str = "level") -> DataFrame` — one column of floats on a UTC time
  index; a missing value is `NaN`; an empty series raises `ValueError`.
* `resample_frame(frame, rule: str = "1h", how: str = "mean") -> DataFrame` — regular step (`"1h"`, `"1D"`);
  `"mean"` for levels, `"sum"` for rain; a step without data is `NaN`; unknown `how` or `rule` raises `ValueError`.
* `smooth(frame, window: str = "3h") -> DataFrame` — rolling mean over the last `window` of time.
* `merge_level_and_rain(level: Series, rain: Series, rule: str = "1h") -> DataFrame` — columns `level` (mean) and
  `rain` (sum) merged on one regular time index (outer join, no holes in the index).
* `lag_correlation(level: Series, rain: Series, max_lag_hours: int = 48) -> dict[int, float]` — correlation of the
  hourly level with the rain `lag` hours earlier for every lag 0..`max_lag_hours`; plain floats (`NaN` where it
  cannot be computed), so other modules use it without pandas. A bad `max_lag_hours` raises `ValueError`.
* The rain series needs hourly (or finer) data for the lags to mean hours; its source is chosen by role B.

Week 7 report: `notebooks/report.ipynb` loads the local USGS sample through `services`,
displays observed and forecast time series, a histogram, hourly averages and an hourly
boxplot, and exports model accuracy and Python/NumPy rolling-statistic timings to CSV.
The output directory defaults to `notebooks/output/` and can be set with
`AQUAMONITOR_REPORT_DIR`. Jupyter is an optional separate installation.

Plots (week 3; matplotlib is imported inside the functions, `pyplot` is not used):
* `PLOT_STYLE: dict[str, Any]` and `styled_figure(title: str, xlabel: str, ylabel: str) -> tuple[Figure, Axes]`
  — the common look of every plot (size, grid, colours, axis labels).
* `build_time_series_plot(series: Series, output_path: str, forecast: list[tuple[datetime, float]] | None = None,
  unit: str = "m") -> None` — PNG of the observed levels (gaps break the line) and, if given, the forecast points;
  a series with no known values raises `ValueError`.
* `build_level_histogram(series: Series, output_path: str, bins: int = 20, unit: str = "m") -> None`
  — PNG histogram of the known levels; `bins` that is not a positive integer or a series without values raises `ValueError`.
* `format_metrics_table(metrics: dict[str, float], unit: str = "m") -> str` — console table of forecast quality:
  RMSE and MAE in `unit`, MAPE in percent, R2 without a unit, `NaN` shown as `-`.

Added in week 5 (role D) — plots as `Figure` (rule 5 of section 0):
* `make_time_series_figure(series: Series, forecast: ForecastResult | list[tuple[datetime, float]] | None = None,
  unit: str = "m") -> Figure` — returns a chart with the `"Observed"` line and, when given a forecast, the
  `"Forecast"` line. Since week 8, it also accepts a `ForecastResult` and shades the area between `lower`
  and `upper` when both are available. The shaded area is labelled `"Confidence band"`.
* `make_level_histogram_figure(series: Series, bins: int = 20, unit: str = "m") -> Figure` — the same histogram as
  `build_level_histogram`, returned instead of saved.
* Both raise `ValueError` like their `build_*` pairs. `build_*` now only call `make_*` and save the PNG, so the CLI
  keeps working; the tkinter window shows the `Figure` with `FigureCanvasTkAgg`.

Added in week 6 (role D) — seasonal profiles and statistics of gauges (DataFrames stay in `analytics` and the
notebook, rule 4):
* `SEASONS = ("winter", "spring", "summer", "autumn")` — meteorological seasons of the northern hemisphere
  (December, January, February are winter).
* `stations_frame(series_list: list[Series]) -> DataFrame` — one long table of several gauges: columns
  `sensor_id`, `time` (UTC), `level` (NaN for a gap), `month` (1–12), `season` (ordered category). No series, an
  empty series or two series with the same `sensor_id` raise `ValueError`.
* `station_statistics(series_list) -> DataFrame` — `groupby("sensor_id")`: `count` (known values), `missing`,
  `mean`, `std`, `min`, `median`, `max`, one row per gauge.
* `seasonal_profile(series_list, by: str = "month", stat: ProfileStat = "mean") -> DataFrame` — `pivot_table`
  with the months (1–12) or seasons as rows in calendar order and the sensor ids as columns;
  `ProfileStat = Literal["mean", "median", "min", "max", "std", "count"]`. Another `by` or `stat` raises
  `ValueError`.
* `make_monthly_boxplot_figure(series: Series, unit: str = "m") -> Figure` — a box of the levels for every month
  with data; a series without known values raises `ValueError`.
* `make_lag_heatmap_figure(correlations: dict[str, dict[int, float]]) -> Figure` — rows are the names (gauges,
  months), columns the lags, a cell the correlation from `lag_correlation` (colors from -1 to 1, NaN stays empty);
  nothing to draw raises `ValueError`.

---

## 5. Services, infrastructure and presentation

### `services.py`
* `LoadedSeries` — frozen dataclass with `series: Series`, `rejected: list[str]` (cleaning log) and
  `sensors: list[str]` (all sensor IDs found in the input).
* `make_level_gauge(sensor_id, level_range=None, *, name="Level Gauge", unit="m", calibration_offset=0.0,
  max_depth=15.0) -> LevelGauge` — constructs a gauge with the optional configured range.
* `load_series(path: str, sensor_id: str | None = None) -> LoadedSeries` — reads `.json` or `.log`, cleans
  observations and selects one sensor. Missing observations, an unknown sensor or an ambiguous selection raise
  `HydroError`; file access errors raise `OSError`.
* `fetch_to_file(site: str, period: str, out_path: str) -> int` — fetches gauge data, writes JSON and returns
  the number of observations.
* `run_forecast(series: Series, horizon_hours: float, model: str = "naive") -> ForecastResult` — interpolates gaps,
  selects a registered model, forecasts and calculates metrics on held-out points. When at least two residuals are
  available, it sets `lower` and `upper` using `residual_confidence_band`; otherwise the bounds are `None`.
  Metrics are `None` if the series is no longer than the horizon. Invalid horizons or model names raise `ValueError`.
* `build_report(series: Series, period: Period = "day") -> str` — returns the formatted aggregation report.
  The four application scenarios (`load_series`, `fetch_to_file`, `run_forecast`, `build_report`) use `@log_call`
  and `@timed`.

### `infra.py`
* `logger` — the `"aquamonitor"` logger used by the whole package.
* `CONFIG_SECTION = "aquamonitor"` — INI section read by `load_config`.
* `setup_logging(log_filename: str = "aquamonitor.log") -> None` — writes INFO and higher to the file
  (UTF-8, `asctime levelname name: message`); called once at the start of `main()`.
* `@timed` — logs the execution time of the function at INFO, also when it raises.
* `@log_call` — logs every call and, if the function raises, the exception with its traceback, then re-raises it.
* `@retry(attempts, *, delay=0.0, exceptions=(Exception,))` — retries selected exceptions up to `attempts`, logging
  before each retry and sleeping `delay` seconds; invalid arguments raise `ValueError`.
* `@cached` — caches results by hashable positional and keyword arguments; unhashable arguments bypass the cache.
  The decorated function exposes `cache_clear()`.
* `AppConfig` — frozen dataclass with the default of every setting: `period: str = "P7D"`,
  `group_by: str = "day"`, `horizon: float = 12.0` (hours). `period` and `group_by` must be
  non-empty strings and `horizon` a positive finite number (not `bool`), otherwise `ValueError`;
  an `int` horizon becomes `float`. A changed copy is made with `dataclasses.replace`.
  `level_range: tuple[float, float] | None = None` (minimum, maximum for `LevelGauge`) and
  `alert_thresholds: tuple[float, float, float] | None = None` (watch, warning, danger in meters
  for `domain.Threshold`) come from a JSON list or an INI string `"1.5, 2.5, 3.5"`; the numbers
  must be finite and grow, otherwise `ValueError`.
* `load_config(config_path: str) -> AppConfig` (moved here from `cli.py`):
  * `.json` — one object with the settings at the top level; a JSON that is broken or is not an
    object raises `ValueError`.
  * `.ini` — the `[aquamonitor]` section; strings are converted to the field types.
  * A missing file or a missing `[aquamonitor]` section logs a warning and returns `AppConfig()`;
    a setting that is not in the file keeps its default; an unknown key is logged and ignored;
    another extension or an invalid value (for example `horizon <= 0`) raises `ValueError`.

### `cli.py`
* `DEFAULTS = AppConfig()` supplies help-text defaults; `Handler` is the callable type for command handlers.
* `main()` reads the settings once with `infra.load_config`; `period` (for `fetch`),
  `group_by` (for `report`) and `horizon` in hours (for `forecast`) come from `AppConfig`,
  and a command-line argument wins over the configuration. The defaults in the help texts
  are read from `AppConfig`, too.
* `main() -> None` — `aquamonitor [--config FILE] <command>`, default `--config config.json`:
  * `fetch --site CODE [--period P7D] --out FILE` — downloads gauge height (`00065`) with `fetch_usgs_json`
    and saves the JSON text to `FILE`.
  * `report --input FILE [--sensor ID] [--group-by day|week|month] [--plot PNG]` (the choices of `--group-by` come
    from `domain.Period`) — reads a saved USGS JSON or station log file via `services.load_series` and prints
    `services.build_report` (default `day`);
    `--plot` saves `build_level_histogram`.
  * `forecast --input FILE [--sensor ID] [--horizon HOURS] [--plot PNG]` — reads and cleans the file, fills gaps with
    `linear_interpolate`, converts hours to steps with `hours_to_steps` and prints a naive forecast (default 12 hours);
    `--plot` saves `build_time_series_plot` with the forecast. When the series is longer than the horizon,
    it also prints `format_metrics_table(evaluate_forecast(values, steps))` for the held-out last hours;
    otherwise a note says there is not enough data.
  * `--sensor` is required only when the file holds several sensors.
  * The number of rejected records is printed to stderr as `[CLEAN] Rejected N records`; details go to the log.
* Exit codes: `0` success; `1` — `HydroError`, `ValueError` or `OSError` (message `Error: ...` on stderr, no traceback)
  or no command given (help is printed); `2` — invalid arguments (argparse).
* Installation: `pip install -e .` provides the `aquamonitor` command and the `aquamonitor-gui` window;
  `python -m aquamonitor` with arguments runs the CLI, without arguments it opens the window.
* `run_tests.py` (repository root) runs all tests without installing the package; exit code 0 or 1.

Window (`src/aquamonitor/ui.py`, week 5, role E) — Model-View-Presenter:
* Week 7: Enter starts Load (a second request is ignored while loading). Changing the station
  or either date clears the loaded series, text, chart and alarms; an older in-flight result
  is discarded. Closing the window during a download discards the pending callback.
  Domain errors, including invalid alarm thresholds, are shown in the window.
* `MainWindow(root, config: AppConfig)` — the view: station (list of `STATIONS` or any USGS site number),
  dates "From" / "To", horizon slider 1–48 h, buttons "Load" and "Forecast", a status line and a text field
  with the result. Errors are shown with `messagebox`; it has no logic of its own.
* `MainPresenter(view, run_in_background=run_now, api=services, data_dir=None)` — `on_load()` checks the input,
  downloads the period with `services.fetch_to_file` in a background thread and loads it with
  `services.load_series`; `on_forecast()` calls `services.run_forecast` and shows `describe_forecast`.
   After loading, the chart shows observed levels. After a forecast, the presenter passes
  the full `ForecastResult` to `analytics.make_time_series_figure`, so the chart shows
  observed levels, the forecast line and a confidence band when both bounds are available.
  It displays the chart with `view.show_chart(figure)` and the alarm panel with `view.show_alerts(...)`.
  `HydroError`, `ValueError` and `OSError` are shown as messages, the window keeps working. It does not
  import tkinter, so tests use a fake view.
* `parse_inputs(site, start, end, horizon, today=None) -> tuple[str, str, float]` — site number (8–15 digits),
  USGS period `"YYYY-MM-DD/YYYY-MM-DD"` and horizon; a bad value raises `ValueError` with a message for the user
  (start not before end, end in the future, more than 366 days, horizon outside 1–48 h).
* `thread_runner(root)` runs the download in a thread and returns its result to the window through
  `root.after`.
* `describe_forecast(series, result) -> str` formats the forecast and held-out metrics. `run_now(job, on_done,
  on_error)` runs a job synchronously; `Runner` describes this callback interface, and `View` is the presenter
  protocol implemented by `MainWindow`. `MainWindow.bind(on_load, on_forecast, on_inputs_changed)` connects
  controls, while `MainPresenter.on_inputs_changed()` invalidates the current data.
* `main()` loads configuration and starts the window; `STATIONS`, `MAX_DAYS`, `HORIZON_HOURS` and `ALERT_COLORS`
  define the offered station, input limits and indicator colors.

Chart and alarm panel (week 6, role E):
* `MainPresenter(..., threshold: Threshold | None = None)`; `ui.main` builds the `Threshold` from
  `AppConfig.alert_thresholds`, or passes `None` when they are not set.
* `alert_indicators(series, threshold, forecast=None) -> list[Indicator]` — three indicators, no tkinter:
  "Now" (`threshold.level_of` of the last known value), "Forecast peak" (of the highest forecast value)
  and "Period" (the highest level of `threshold.evaluate(series)`). `Indicator(text, level)` is a frozen
  dataclass; `level` is `None` when there is no value or no threshold.
* `MainWindow` draws the `Figure` with `FigureCanvasTkAgg` to the right of the controls and colors each
  indicator by `ALERT_COLORS` (grey unknown, green NORMAL, yellow WATCH, orange WARNING, red DANGER).

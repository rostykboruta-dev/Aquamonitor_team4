import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from typing import Any, Literal


class HydroError(Exception):
    """Base project exception."""


class SensorError(HydroError):
    """Sensor or sensor parameter error."""


class CalibrationError(SensorError):
    """Sensor calibration error."""


class MissingDataError(HydroError):
    """Missing data or chronology violation error."""


class ThresholdError(HydroError):
    """Invalid alarm threshold (levels that are not numbers or not in order)."""


# Aggregation period of a report: one row per day, ISO week or month.
# The command line and the window take their choices from typing.get_args(Period).
Period = Literal["day", "week", "month"]


def _is_number(value: object) -> bool:
    """Returns True for int or float values, but not for bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# Factors that convert a value from a source unit to the project unit.
UNIT_FACTORS: dict[tuple[str, str], float] = {
    ("ft", "m"): 0.3048,
    ("in", "mm"): 25.4,
}


def convert_units(value: int | float, from_unit: str, to_unit: str) -> float:
    """Converts a value between units, e.g. USGS feet to meters.

    Raises:
        SensorError: If value is not a number or the conversion is unknown.
    """
    if not _is_number(value):
        raise SensorError("Value to convert must be a number.")
    if from_unit == to_unit:
        return float(value)
    try:
        return float(value) * UNIT_FACTORS[(from_unit, to_unit)]
    except KeyError:
        raise SensorError(f"Cannot convert {from_unit!r} to {to_unit!r}.") from None


class Sensor:
    """Base class for all hydrological sensors.

    Args:
        sensor_id (str): Unique identifier of the sensor.
        name (str): Human-readable name of the sensor.
        unit (str): Unit of measurement.
        calibration_offset (float): Calibration offset to apply to raw values.

    Raises:
        SensorError: If sensor_id is empty or not a string.
        CalibrationError: If calibration_offset is not a number or is a boolean.
    """

    def __init__(
        self,
        sensor_id: str,
        name: str,
        unit: str,
        calibration_offset: float = 0.0,
    ) -> None:
        if not isinstance(sensor_id, str) or not sensor_id:
            raise SensorError("sensor_id must be a non-empty string.")
        if isinstance(calibration_offset, bool) or not isinstance(
            calibration_offset, (int, float)
        ):
            raise CalibrationError("calibration_offset must be a number.")

        self.sensor_id: str = sensor_id
        self.name: str = name
        self.unit: str = unit
        self.calibration_offset: float = float(calibration_offset)

    def apply_calibration(self, raw_value: int | float) -> float:
        """Applies calibration offset to the raw value.

        Args:
            raw_value (int | float): The raw measured value to calibrate.

        Raises:
            SensorError: If raw_value is not a number or is a boolean.
        """
        if isinstance(raw_value, bool) or not isinstance(
            raw_value, (int, float)
        ):
            raise SensorError("Raw value must be a number.")
        return float(raw_value) + self.calibration_offset

    def validate_value(self, value: float) -> None:
        """Checks a calibrated value; the base sensor accepts any number.

        Subclasses override it to reject physically impossible values.
        """

    def measure(
        self,
        timestamp: datetime,
        raw_value: int | float | None,
        status: str | None = None,
        unit: str | None = None,
    ) -> "Observation":
        """Creates an observation of this sensor from a raw reading.

        The reading is converted to the sensor unit, then the calibration
        offset (given in the sensor unit) is applied and the value is validated.
        A missing reading (None) stays missing.

        Args:
            timestamp (datetime): Timezone-aware time of the reading.
            raw_value (int | float | None): Value as the source reported it.
            status (str | None): Data status from the source, e.g. "Provisional".
            unit (str | None): Unit of raw_value, e.g. "ft" from USGS;
                None means it is already in the sensor unit.

        Raises:
            SensorError: If the value is not a number, the unit cannot be
                converted or the value fails validation.
        """
        value = None
        if raw_value is not None:
            if unit is not None:
                raw_value = convert_units(raw_value, unit, self.unit)
            value = self.apply_calibration(raw_value)
            self.validate_value(value)
        return Observation(timestamp, self.sensor_id, value, status)


class LevelGauge(Sensor):
    """Water level gauge sensor (in meters).

    USGS reports gauge height in feet, so readings from it are converted with
    measure(..., unit="ft").

    Args:
        max_depth (int | float): Descriptive depth of the channel; it is not
            used for validation because a constant does not fit every river.
        level_range (tuple[float, float] | None): Allowed (minimum, maximum)
            level, taken from the configuration; None disables the check.

    Raises:
        SensorError: If max_depth is not a positive number or level_range is
            not a pair of numbers with minimum below maximum.
    """

    def __init__(
        self,
        sensor_id: str,
        name: str = "Level Gauge",
        unit: str = "m",
        calibration_offset: float = 0.0,
        max_depth: int | float = 15.0,
        level_range: tuple[float, float] | None = None,
    ) -> None:
        super().__init__(sensor_id, name, unit, calibration_offset)
        if (
            isinstance(max_depth, bool)
            or not isinstance(max_depth, (int, float))
            or max_depth <= 0
        ):
            raise SensorError("max_depth must be a positive number.")
        self.max_depth: float = float(max_depth)

        if level_range is not None:
            if (
                not isinstance(level_range, tuple)
                or len(level_range) != 2
                or not all(_is_number(limit) for limit in level_range)
                or level_range[0] >= level_range[1]
            ):
                raise SensorError("level_range must be (minimum, maximum) numbers.")
            level_range = (float(level_range[0]), float(level_range[1]))
        self.level_range: tuple[float, float] | None = level_range

    def validate_value(self, value: float) -> None:
        """Rejects a level outside level_range.

        Raises:
            SensorError: If the level is outside the allowed range.
        """
        if self.level_range is not None:
            low, high = self.level_range
            if not low <= value <= high:
                raise SensorError(
                    f"level {value} {self.unit} is outside [{low}, {high}]."
                )


class RainGauge(Sensor):
    """Precipitation sensor (in millimeters)."""

    def __init__(
        self,
        sensor_id: str,
        name: str = "Rain Gauge",
        unit: str = "mm",
        calibration_offset: float = 0.0,
    ) -> None:
        super().__init__(sensor_id, name, unit, calibration_offset)


class TemperatureSensor(Sensor):
    """Water or air temperature sensor (in degC)."""

    def __init__(
        self,
        sensor_id: str,
        name: str = "Temp Sensor",
        unit: str = "degC",
        calibration_offset: float = 0.0,
    ) -> None:
        super().__init__(sensor_id, name, unit, calibration_offset)


# Version of the dictionaries made by to_dict; from_dict refuses any other.
SCHEMA_VERSION = 1


def _check_schema(data: object, kind: str) -> dict[str, Any]:
    """Returns data if it is a dictionary of the current schema version.

    Raises:
        HydroError: If data is not a dict or its schema_version is not SCHEMA_VERSION.
    """
    if not isinstance(data, dict):
        raise HydroError(f"{kind} data must be a dict, got {type(data).__name__}.")
    version = data.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise HydroError(
            f"Unsupported {kind} schema_version {version!r}, expected {SCHEMA_VERSION}."
        )
    return data


def _field(data: dict[str, Any], key: str, kind: str) -> Any:
    """Returns data[key].

    Raises:
        HydroError: If the key is missing.
    """
    try:
        return data[key]
    except KeyError:
        raise HydroError(f"{kind} data has no {key!r}.") from None


def _parse_time(text: object, kind: str) -> datetime:
    """Reads a time written by datetime.isoformat().

    Raises:
        HydroError: If text is not an ISO 8601 string.
    """
    if not isinstance(text, str):
        raise HydroError(f"{kind} time must be an ISO 8601 string, got {text!r}.")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise HydroError(f"{kind} time {text!r} is not in ISO 8601 format.") from None


@dataclass(frozen=True)
class Observation:
    """A single measurement entity at a hydrological station.

    A frozen dataclass: two observations with equal fields are equal (and have
    the same hash), and a field cannot be changed after creation. A changed copy
    is made with dataclasses.replace, which runs the checks again.

    Args:
        timestamp (datetime): UTC or timezone-aware datetime of the observation.
        sensor_id (str): ID of the sensor that recorded the observation.
        value (int | float | None): Measured value or None if missing;
            an int becomes a float.
        status (str | None): Data status from the source, e.g. "Provisional"
            or "Approved" for USGS; None if the source does not give one.

    Raises:
        SensorError: If timestamp is invalid/naive, sensor_id is empty, value
            has incorrect type, or status is not a non-empty string or None.
    """

    timestamp: datetime
    sensor_id: str
    value: float | None
    status: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.timestamp, datetime):
            raise SensorError("timestamp must be a datetime object.")
        if self.timestamp.tzinfo is None:
            raise SensorError("timestamp must contain timezone info (tzinfo).")
        if not isinstance(self.sensor_id, str) or not self.sensor_id:
            raise SensorError("sensor_id must be a non-empty string.")

        if self.value is not None:
            if not _is_number(self.value):
                raise SensorError("value must be a number or None.")
            object.__setattr__(self, "value", float(self.value))
        if self.status is not None and (not isinstance(self.status, str) or not self.status):
            raise SensorError("status must be a non-empty string or None.")

    def is_missing(self) -> bool:
        """Returns True if the observation value is missing."""
        return self.value is None

    def to_dict(self) -> dict[str, Any]:
        """Returns the observation as a dictionary of plain values, ready for JSON."""
        return {
            "schema_version": SCHEMA_VERSION,
            "timestamp": self.timestamp.isoformat(),
            "sensor_id": self.sensor_id,
            "value": self.value,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Observation":
        """Creates an observation from a dictionary made by to_dict.

        Raises:
            HydroError: If data is not such a dictionary, its schema_version is
                unknown or a key other than "status" is missing.
            SensorError: If a value is invalid, e.g. a time without a time zone.
        """
        kind = "Observation"
        data = _check_schema(data, kind)
        return cls(
            _parse_time(_field(data, "timestamp", kind), kind),
            _field(data, "sensor_id", kind),
            _field(data, "value", kind),
            data.get("status"),
        )

    def __repr__(self) -> str:
        status = f", status={self.status!r}" if self.status is not None else ""
        return (
            f"Observation(timestamp={self.timestamp.isoformat()!r}, "
            f"sensor_id={self.sensor_id!r}, value={self.value}{status})"
        )

    # Ordering compares (timestamp, sensor_id) only. functools.total_ordering is not used:
    # it builds > and <= from the dataclass __eq__, which also compares value and status,
    # so two readings of the same time with different values would be both > and < each other.
    def _order_key(self) -> tuple[datetime, str]:
        return self.timestamp, self.sensor_id

    def __lt__(self, other: object) -> bool:
        """Orders observations chronologically by timestamp (and sensor_id on a tie)."""
        if not isinstance(other, Observation):
            return NotImplemented
        return self._order_key() < other._order_key()

    def __le__(self, other: object) -> bool:
        """True if this observation is not later than other (same order as __lt__)."""
        if not isinstance(other, Observation):
            return NotImplemented
        return self._order_key() <= other._order_key()

    def __gt__(self, other: object) -> bool:
        """True if this observation is later than other (same order as __lt__)."""
        if not isinstance(other, Observation):
            return NotImplemented
        return self._order_key() > other._order_key()

    def __ge__(self, other: object) -> bool:
        """True if this observation is not earlier than other (same order as __lt__)."""
        if not isinstance(other, Observation):
            return NotImplemented
        return self._order_key() >= other._order_key()

class Series:
    """A collection of observations for a specific sensor.

    Args:
        sensor_id (str): Identifier of the sensor associated with this series.
        observations (list[Observation] | None): Optional initial list of observations.

    Raises:
        SensorError: If sensor_id is empty, observations is not a list,
            observation type is invalid, or sensor_id mismatches.
        MissingDataError: If timestamps are not strictly increasing.
    """

    def __init__(
        self,
        sensor_id: str,
        observations: list[Observation] | None = None,
    ) -> None:
        if not isinstance(sensor_id, str) or not sensor_id:
            raise SensorError("sensor_id must be a non-empty string.")

        self.sensor_id: str = sensor_id
        self._observations: list[Observation] = []

        if observations is not None:
            if not isinstance(observations, list):
                raise SensorError("observations must be a list.")
            for obs in observations:
                self.add_observation(obs)

    def add_observation(self, observation: Observation) -> None:
        """Adds a single observation to the series with validation checks.

        Args:
            observation (Observation): The observation object to add.

        Raises:
            SensorError: If observation is not an Observation instance or sensor_id mismatches.
            MissingDataError: If the timestamp is not later than the previous one
                (an earlier time or a duplicate).
        """
        if not isinstance(observation, Observation):
            raise SensorError("Can only add Observation objects.")
        if observation.sensor_id != self.sensor_id:
            raise SensorError("Observation sensor_id does not match the series.")
        if self._observations:
            previous = self._observations[-1].timestamp
            if observation.timestamp < previous:
                raise MissingDataError("Chronology violation: timestamp is earlier than previous.")
            if observation.timestamp == previous:
                raise MissingDataError("Chronology violation: duplicate timestamp.")
        self._observations.append(observation)

    def values(self) -> list[float | None]:
        """Returns a list of all measurement values."""
        return [obs.value for obs in self._observations]

    def timestamps(self) -> list[datetime]:
        """Returns a list of all timestamps."""
        return [obs.timestamp for obs in self._observations]

    def get_valid_observations(self) -> list[Observation]:
        """Returns a list of observations without missing values."""
        return [obs for obs in self._observations if not obs.is_missing()]

    def count_missing(self) -> int:
        """Returns the count of missing measurements."""
        return sum(1 for obs in self._observations if obs.is_missing())

    def __len__(self) -> int:
        return len(self._observations)

    def __iter__(self) -> Iterator[Observation]:
        """Iterates over the observations in chronological order."""
        return iter(self._observations)

    def __getitem__(self, index: int | slice) -> "Observation | Series":
        """Returns a single observation by index or a new Series for a slice.

        Raises:
            TypeError: If index is not an int or a slice (a bool is not an index).
            MissingDataError: If a negative step would put two or more observations
                in reverse time order, e.g. series[::-1].
        """
        if isinstance(index, bool):
            raise TypeError("Series indices must be integers or slices, not bool.")
        if isinstance(index, int):
            return self._observations[index]
        if isinstance(index, slice):
            selected = self._observations[index]
            if index.step is not None and index.step < 0 and len(selected) > 1:
                raise MissingDataError(
                    f"A Series must stay in time order, so a slice with a negative step "
                    f"({index.step}) cannot be taken; use list(series)[::-1] or "
                    f"reversed(list(series)) to walk it backwards."
                )
            return Series(self.sensor_id, selected)
        raise TypeError(
            f"Series indices must be integers or slices, not {type(index).__name__}."
        )

    def __eq__(self, other: object) -> bool:
        """Returns True if both series belong to the same sensor and hold equal observations."""
        if not isinstance(other, Series):
            return NotImplemented
        return (
                self.sensor_id == other.sensor_id
                and self._observations == other._observations
        )

    def __repr__(self) -> str:
        return f"Series(sensor_id={self.sensor_id!r}, count={len(self)})"

    def to_dict(self) -> dict[str, Any]:
        """Returns the series as a dictionary; each observation is Observation.to_dict()."""
        return {
            "schema_version": SCHEMA_VERSION,
            "sensor_id": self.sensor_id,
            "observations": [obs.to_dict() for obs in self._observations],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Series":
        """Creates a series from a dictionary made by to_dict.

        Raises:
            HydroError: If data is not such a dictionary, its schema_version is
                unknown, a key is missing or "observations" is not a list.
            SensorError: If an observation is invalid or belongs to another sensor.
            MissingDataError: If the times do not strictly increase.
        """
        kind = "Series"
        data = _check_schema(data, kind)
        items = _field(data, "observations", kind)
        if not isinstance(items, list):
            raise HydroError("Series observations must be a list.")
        return cls(
            _field(data, "sensor_id", kind),
            [Observation.from_dict(item) for item in items],
        )


def _forecast_numbers(items: object, name: str) -> list[float]:
    """Returns a copy of a list of finite numbers as floats.

    Raises:
        HydroError: If items is not a list or holds anything but finite numbers.
    """
    if not isinstance(items, list):
        raise HydroError(f"ForecastResult {name} must be a list.")
    for item in items:
        if not _is_number(item) or not math.isfinite(item):
            raise HydroError(f"ForecastResult {name} must hold finite numbers, got {item!r}.")
    return [float(item) for item in items]


def _forecast_times(items: object) -> list[datetime]:
    """Returns a copy of a non-empty list of increasing timezone-aware times.

    Raises:
        HydroError: If items is not such a list.
    """
    if not isinstance(items, list) or not items:
        raise HydroError("ForecastResult timestamps must be a non-empty list.")
    for moment in items:
        if not isinstance(moment, datetime) or moment.tzinfo is None:
            raise HydroError(
                f"ForecastResult timestamps must be timezone-aware datetimes, got {moment!r}."
            )
    for previous, moment in zip(items, items[1:]):
        if moment <= previous:
            raise HydroError("ForecastResult timestamps must strictly increase.")
    return list(items)


def _forecast_metrics(metrics: object) -> dict[str, float] | None:
    """Returns a copy of the metrics with float values; NaN is allowed.

    Raises:
        HydroError: If metrics is not None or a dict of names to numbers.
    """
    if metrics is None:
        return None
    if not isinstance(metrics, dict):
        raise HydroError("ForecastResult metrics must be a dict or None.")
    for name, value in metrics.items():
        if not isinstance(name, str) or not name or not _is_number(value):
            raise HydroError(
                f"ForecastResult metrics must map names to numbers, got {name!r}: {value!r}."
            )
    return {name: float(value) for name, value in metrics.items()}


@dataclass(frozen=True)
class ForecastResult:
    """A forecast for one sensor: times, values and an optional confidence band.

    The lists are copied, so changing the lists passed in does not change the result.

    Args:
        sensor_id: Sensor of the series that was forecast.
        model: Name of the forecast model, e.g. "naive".
        timestamps: Timezone-aware times of the forecast points, strictly increasing.
        values: Forecast value at each time.
        lower: Lower bound of the confidence band at each time, or None.
        upper: Upper bound of the confidence band at each time, or None.
        metrics: Quality of the model on held-out data, e.g. {"RMSE": 0.02};
            NaN is allowed (MAPE and R2 can be undefined); None if not evaluated.

    Raises:
        HydroError: If sensor_id or model is empty, the forecast has no points,
            the lists differ in length, a time is naive or the times do not
            increase, a value or bound is not a finite number, only one bound is
            given, lower is greater than upper at any point, or the metrics are
            not names mapped to numbers.
    """

    sensor_id: str
    model: str
    timestamps: list[datetime]
    values: list[float]
    lower: list[float] | None = None
    upper: list[float] | None = None
    metrics: dict[str, float] | None = None

    def __post_init__(self) -> None:
        for name in ("sensor_id", "model"):
            text = getattr(self, name)
            if not isinstance(text, str) or not text.strip():
                raise HydroError(f"ForecastResult {name} must be a non-empty string.")

        timestamps = _forecast_times(self.timestamps)
        values = _forecast_numbers(self.values, "values")
        if len(values) != len(timestamps):
            raise HydroError(
                f"ForecastResult has {len(timestamps)} timestamps but {len(values)} values."
            )

        if (self.lower is None) != (self.upper is None):
            raise HydroError("ForecastResult lower and upper must be given together.")
        lower = upper = None
        if self.lower is not None:
            lower = _forecast_numbers(self.lower, "lower")
            upper = _forecast_numbers(self.upper, "upper")
            if not len(lower) == len(upper) == len(values):
                raise HydroError(
                    f"ForecastResult has {len(values)} values but {len(lower)} lower "
                    f"and {len(upper)} upper bounds."
                )
            for i, (low, high) in enumerate(zip(lower, upper)):
                if low > high:
                    raise HydroError(
                        f"ForecastResult lower is greater than upper at point {i}: "
                        f"{low} > {high}."
                    )

        object.__setattr__(self, "timestamps", timestamps)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "lower", lower)
        object.__setattr__(self, "upper", upper)
        object.__setattr__(self, "metrics", _forecast_metrics(self.metrics))

    def to_dict(self) -> dict[str, Any]:
        """Returns the forecast as a dictionary of plain values, ready for JSON."""
        return {
            "schema_version": SCHEMA_VERSION,
            "sensor_id": self.sensor_id,
            "model": self.model,
            "timestamps": [moment.isoformat() for moment in self.timestamps],
            "values": list(self.values),
            "lower": None if self.lower is None else list(self.lower),
            "upper": None if self.upper is None else list(self.upper),
            "metrics": None if self.metrics is None else dict(self.metrics),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ForecastResult":
        """Creates a forecast from a dictionary made by to_dict.

        "lower", "upper" and "metrics" may be missing; they are then None.

        Raises:
            HydroError: If data is not such a dictionary, its schema_version is
                unknown, a required key is missing or a value is invalid.
        """
        kind = "ForecastResult"
        data = _check_schema(data, kind)
        stamps = _field(data, "timestamps", kind)
        if not isinstance(stamps, list):
            raise HydroError("ForecastResult timestamps must be a list.")
        return cls(
            sensor_id=_field(data, "sensor_id", kind),
            model=_field(data, "model", kind),
            timestamps=[_parse_time(text, kind) for text in stamps],
            values=_field(data, "values", kind),
            lower=data.get("lower"),
            upper=data.get("upper"),
            metrics=data.get("metrics"),
        )


# --- Alarm model ---

class AlertLevel(IntEnum):
    """How dangerous a water level is; the levels compare in order (NORMAL < ... < DANGER)."""

    NORMAL = 0
    WATCH = 1
    WARNING = 2
    DANGER = 3


@dataclass(frozen=True)
class AlertEvent:
    """One episode in which the level stayed at the same alert level (WATCH or higher).

    Args:
        sensor_id: Sensor of the series.
        level: Alert level of the whole episode.
        start: Time of the first observation at this level.
        end: Time of the last observation at this level.
        peak: Highest value in the episode, in the unit of the series.
    """

    sensor_id: str
    level: AlertLevel
    start: datetime
    end: datetime
    peak: float


@dataclass(frozen=True)
class Threshold:
    """Levels from which WATCH, WARNING and DANGER start, in the unit of the series.

    A value equal to a limit already belongs to the higher level.

    Raises:
        ThresholdError: If a limit is not a finite number (a bool is not a number)
            or the limits do not grow: watch < warning < danger.
    """

    watch: float
    warning: float
    danger: float

    def __post_init__(self) -> None:
        limits = (self.watch, self.warning, self.danger)
        if not all(_is_number(limit) and math.isfinite(limit) for limit in limits):
            raise ThresholdError("threshold limits must be finite numbers.")
        if not self.watch < self.warning < self.danger:
            raise ThresholdError("threshold limits must grow: watch < warning < danger.")
        for name, limit in zip(("watch", "warning", "danger"), limits):
            object.__setattr__(self, name, float(limit))

    def to_dict(self) -> dict[str, Any]:
        """Returns the limits as a dictionary of plain values, ready for JSON or a config file."""
        return {
            "schema_version": SCHEMA_VERSION,
            "watch": self.watch,
            "warning": self.warning,
            "danger": self.danger,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Threshold":
        """Creates the limits from a dictionary made by to_dict.

        Args:
            data: {"schema_version": 1, "watch": ..., "warning": ..., "danger": ...}.

        Returns:
            Threshold: The limits, checked as in the constructor.

        Raises:
            HydroError: If data is not such a dictionary, its schema_version is
                unknown or a limit is missing.
            ThresholdError: If the limits are not finite numbers or do not grow.
        """
        kind = "Threshold"
        data = _check_schema(data, kind)
        return cls(
            watch=_field(data, "watch", kind),
            warning=_field(data, "warning", kind),
            danger=_field(data, "danger", kind),
        )

    def level_of(self, value: float | None) -> AlertLevel:
        """Return the alert level of one value; a missing value (None) is NORMAL."""
        if value is None or value < self.watch:
            return AlertLevel.NORMAL
        if value < self.warning:
            return AlertLevel.WATCH
        if value < self.danger:
            return AlertLevel.WARNING
        return AlertLevel.DANGER

    def evaluate(self, series: Series) -> list[AlertEvent]:
        """Return the episodes of the series at WATCH or higher, in time order.

        Consecutive known values at the same level form one event; a change of the
        level starts a new one. Missing values (None) are skipped and do not split
        an event.
        """
        events: list[AlertEvent] = []
        current: AlertEvent | None = None
        for obs in series:
            if obs.value is None:
                continue
            level = self.level_of(obs.value)
            if current is not None and level == current.level:
                current = AlertEvent(current.sensor_id, level, current.start, obs.timestamp,
                                     max(current.peak, obs.value))
                continue
            if current is not None:
                events.append(current)
            current = (AlertEvent(series.sensor_id, level, obs.timestamp, obs.timestamp, obs.value)
                       if level > AlertLevel.NORMAL else None)
        if current is not None:
            events.append(current)
        return events


def _check_coordinate(value: float | None, limit: float, name: str) -> float | None:
    """Validates a latitude or longitude; None means unknown.

    Raises:
        HydroError: If the value is not a number within [-limit, limit].
    """
    if value is None:
        return None
    if not _is_number(value) or not -limit <= value <= limit:
        raise HydroError(f"{name} must be a number in [-{limit}, {limit}].")
    return float(value)


class Station:
    """A hydrological station as a composition of its sensors.

    Args:
        code (str): Station code, e.g. "USGS-01646500".
        name (str): Human-readable name of the station.
        latitude (float | None): Latitude in degrees, None if unknown.
        longitude (float | None): Longitude in degrees, None if unknown.

    Raises:
        HydroError: If code or name is empty or a coordinate is out of range.
    """

    def __init__(
        self,
        code: str,
        name: str,
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> None:
        if not isinstance(code, str) or not code.strip():
            raise HydroError("Station code must be a non-empty string.")
        if not isinstance(name, str) or not name.strip():
            raise HydroError("Station name must be a non-empty string.")

        self.code: str = code
        self.name: str = name
        self.latitude: float | None = _check_coordinate(latitude, 90.0, "latitude")
        self.longitude: float | None = _check_coordinate(longitude, 180.0, "longitude")
        self._sensors: dict[str, Sensor] = {}

    def add_sensor(self, sensor: Sensor) -> None:
        """Attaches a sensor to the station.

        Raises:
            SensorError: If sensor is not a Sensor or its id is already used.
        """
        if not isinstance(sensor, Sensor):
            raise SensorError("Can only add Sensor objects.")
        if sensor.sensor_id in self._sensors:
            raise SensorError(f"Sensor {sensor.sensor_id!r} is already on the station.")
        self._sensors[sensor.sensor_id] = sensor

    def get_sensor(self, sensor_id: str) -> Sensor:
        """Returns the sensor with the given id.

        Raises:
            SensorError: If the station has no such sensor.
        """
        try:
            return self._sensors[sensor_id]
        except KeyError:
            raise SensorError(f"Station {self.code!r} has no sensor {sensor_id!r}.") from None

    @property
    def sensors(self) -> list[Sensor]:
        """Sensors of the station in the order they were added."""
        return list(self._sensors.values())

    def __len__(self) -> int:
        return len(self._sensors)

    def __repr__(self) -> str:
        return f"Station(code={self.code!r}, name={self.name!r}, sensors={len(self)})"


class Basin:
    """A river basin as a collection of stations.

    Args:
        name (str): Name of the basin, e.g. "Potomac".

    Raises:
        HydroError: If name is empty.
    """

    def __init__(self, name: str) -> None:
        if not isinstance(name, str) or not name.strip():
            raise HydroError("Basin name must be a non-empty string.")
        self.name: str = name
        self._stations: dict[str, Station] = {}

    def add_station(self, station: Station) -> None:
        """Adds a station to the basin.

        Raises:
            HydroError: If station is not a Station or its code is already used.
        """
        if not isinstance(station, Station):
            raise HydroError("Can only add Station objects.")
        if station.code in self._stations:
            raise HydroError(f"Station {station.code!r} is already in the basin.")
        self._stations[station.code] = station

    def get_station(self, code: str) -> Station:
        """Returns the station with the given code.

        Raises:
            HydroError: If the basin has no such station.
        """
        try:
            return self._stations[code]
        except KeyError:
            raise HydroError(f"Basin {self.name!r} has no station {code!r}.") from None

    @property
    def stations(self) -> list[Station]:
        """Stations of the basin in the order they were added."""
        return list(self._stations.values())

    def __len__(self) -> int:
        return len(self._stations)
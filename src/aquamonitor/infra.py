import configparser
import functools
import json
import logging
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")

logger = logging.getLogger("aquamonitor")

CONFIG_SECTION = "aquamonitor"

# --- Logging ---


def setup_logging(log_filename: str = "aquamonitor.log") -> None:
    """Configure logging to write INFO and higher messages to a file.

    Args:
        log_filename: Path of the log file.
    """
    logging.basicConfig(
        filename=log_filename,
        encoding="utf-8",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )


# --- Decorators ---


def timed(func: Callable[..., Any]) -> Callable[..., Any]:
    """Log the execution time of the decorated function."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        try:
            return func(*args, **kwargs)
        finally:
            logger.info("%s took %.4f s", func.__name__, time.perf_counter() - start)

    return wrapper


def log_call(func: Callable[..., Any]) -> Callable[..., Any]:
    """Log each call of the decorated function and any exception it raises."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        logger.info("call %s", func.__name__)
        try:
            return func(*args, **kwargs)
        except Exception:
            logger.exception("%s failed", func.__name__)
            raise

    return wrapper


def retry(
    attempts: int,
    *,
    delay: float = 0.0,
    exceptions: tuple[type[BaseException], ...] = (Exception,),
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Retry a function up to `attempts` times when specified exceptions occur.

    Args:
        attempts: Total number of attempts (must be >= 1).
        delay: Pause in seconds between attempts (must be >= 0).
        exceptions: Exception types that trigger a retry.

    Raises:
        ValueError: If `attempts < 1` or `delay < 0`.
    """
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
        raise ValueError(f"attempts must be an integer >= 1, got {attempts!r}.")
    if (
        isinstance(delay, bool)
        or not isinstance(delay, (int, float))
        or not math.isfinite(delay)
        or delay < 0
    ):
        raise ValueError(f"delay must be a non-negative finite number, got {delay!r}.")

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            for attempt in range(1, attempts + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions:
                    if attempt == attempts:
                        raise
                    logger.warning(
                        "%s failed on attempt %d/%d, retrying...",
                        func.__name__,
                        attempt,
                        attempts,
                    )
                    if delay > 0:
                        time.sleep(delay)
            raise AssertionError("unreachable")

        return wrapper

    return decorator


def cached(func: Callable[P, R]) -> Callable[P, R]:
    """Cache function results in memory by positional and keyword arguments."""
    cache: dict[tuple[Any, ...], R] = {}

    def make_key(args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[Any, ...] | None:
        try:
            kw_items = tuple(sorted(kwargs.items()))
            key = (args, kw_items)
            hash(key)
            return key
        except TypeError:
            return None

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        key = make_key(args, kwargs)
        if key is None:
            return func(*args, **kwargs)
        if key not in cache:
            cache[key] = func(*args, **kwargs)
        return cache[key]

    def cache_clear() -> None:
        cache.clear()

    wrapper.cache_clear = cache_clear  # type: ignore[attr-defined]
    return wrapper


# --- Configuration ---


def _parse_growing_numbers(raw: Any, name: str, count: int) -> tuple[float, ...] | None:
    """Parse `count` growing numbers of a setting such as `level_range`; None stays None.

    Accepts a list or tuple (JSON, code) or a string "1, 2" or "1 2" (INI).

    Raises:
        ValueError: If there are not exactly `count` finite numbers (a bool is not a
            number) or each number is not greater than the one before it.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",")] if "," in raw else raw.split()
        try:
            items: list[Any] = [float(part) for part in parts]
        except ValueError:
            raise ValueError(f"{name} must be numbers, got {raw!r}.") from None
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        raise ValueError(f"{name} must be {count} numbers or None, got {raw!r}.")
    if len(items) != count:
        raise ValueError(f"{name} must have {count} numbers, got {raw!r}.")
    for item in items:
        if (
            isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(item)
        ):
            raise ValueError(f"{name} must be finite numbers, got {raw!r}.")
    if any(low >= high for low, high in zip(items, items[1:])):
        raise ValueError(f"{name} must grow from left to right, got {raw!r}.")
    return tuple(float(item) for item in items)


@dataclass(frozen=True)
class AppConfig:
    """Settings of the application; the only place where their defaults live.

    Args:
        period: Period of `fetch` as an ISO 8601 duration, e.g. "P7D".
        group_by: Aggregation period of `report`: "day", "week" or "month".
        horizon: Forecast horizon of `forecast` in hours.
        level_range: Optional `(minimum, maximum)` water level bounds for `LevelGauge`.
        alert_thresholds: Optional `(watch, warning, danger)` water levels in meters
            from which the alarm levels of `domain.Threshold` start.

    Raises:
        ValueError: If period or group_by is not a non-empty string, horizon
            is not a positive finite number (a bool is not a number), or
            level_range or alert_thresholds is not a growing list of finite numbers.
    """

    period: str = "P7D"
    group_by: str = "day"
    horizon: float = 12.0
    level_range: tuple[float, float] | None = None
    alert_thresholds: tuple[float, float, float] | None = None

    def __post_init__(self) -> None:
        for name in ("period", "group_by"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string, got {value!r}.")
        horizon = self.horizon
        if (
            isinstance(horizon, bool)
            or not isinstance(horizon, (int, float))
            or not math.isfinite(horizon)
            or horizon <= 0
        ):
            raise ValueError(f"horizon must be a positive number of hours, got {horizon!r}.")
        object.__setattr__(self, "horizon", float(horizon))
        object.__setattr__(self, "level_range",
                           _parse_growing_numbers(self.level_range, "level_range", 2))
        object.__setattr__(self, "alert_thresholds",
                           _parse_growing_numbers(self.alert_thresholds, "alert_thresholds", 3))


def _read_settings(config_path: str) -> dict[str, Any]:
    """Read the raw settings of a .json or .ini file; {} if there is nothing to read.

    Raises:
        ValueError: If the extension is not .json or .ini, or the file is broken.
    """
    if config_path.endswith(".json"):
        with open(config_path, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError as exc:
                raise ValueError(f"broken configuration {config_path!r}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"configuration {config_path!r} must be a JSON object.")
        return data
    if config_path.endswith(".ini"):
        parser = configparser.ConfigParser()
        try:
            parser.read(config_path, encoding="utf-8")
        except configparser.Error as exc:
            raise ValueError(f"broken configuration {config_path!r}: {exc}") from exc
        if not parser.has_section(CONFIG_SECTION):
            logger.warning("No [%s] section in %r, using defaults.", CONFIG_SECTION, config_path)
            return {}
        return dict(parser[CONFIG_SECTION])
    raise ValueError("Configuration format must be .json or .ini")


def load_config(config_path: str) -> AppConfig:
    """Read the settings from a JSON or INI file.

    A JSON file holds one object with the settings at the top level. An INI file
    keeps them in the [aquamonitor] section; its values are strings and are
    converted to the types of AppConfig. A setting that is not in the file keeps
    its default; an unknown key is logged and ignored.

    Args:
        config_path: Path to the configuration file (.json or .ini).

    Returns:
        AppConfig: The settings; all defaults if the file or the INI section is missing.

    Raises:
        ValueError: If the extension is not .json or .ini, the file is broken or
            is not a JSON object, or a value is invalid (for example a horizon
            that is not a positive number).
    """
    if not os.path.exists(config_path):
        logger.warning("Configuration file %r not found, using defaults.", config_path)
        return AppConfig()
    settings = _read_settings(config_path)
    known = {field.name for field in fields(AppConfig)}
    for key in sorted(set(settings) - known):
        logger.warning("Unknown setting %r in %r ignored.", key, config_path)
    values = {key: value for key, value in settings.items() if key in known}
    if isinstance(values.get("horizon"), str):
        try:
            values["horizon"] = float(values["horizon"])
        except ValueError:
            raise ValueError(f"horizon must be a number, got {values['horizon']!r}.") from None
    return AppConfig(**values)
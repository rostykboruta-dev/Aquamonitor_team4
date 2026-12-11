import configparser
import functools
import json
import logging
import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, fields
from typing import Any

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


# --- Configuration ---

@dataclass(frozen=True)
class AppConfig:
    """Settings of the application; the only place where their defaults live.

    Args:
        period: Period of `fetch` as an ISO 8601 duration, e.g. "P7D".
        group_by: Aggregation period of `report`: "day", "week" or "month".
        horizon: Forecast horizon of `forecast` in hours.

    Raises:
        ValueError: If period or group_by is not a non-empty string, or horizon
            is not a positive finite number (a bool is not a number).
    """

    period: str = "P7D"
    group_by: str = "day"
    horizon: float = 12.0

    def __post_init__(self) -> None:
        for name in ("period", "group_by"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string, got {value!r}.")
        horizon = self.horizon
        if (isinstance(horizon, bool) or not isinstance(horizon, (int, float))
                or not math.isfinite(horizon) or horizon <= 0):
            raise ValueError(f"horizon must be a positive number of hours, got {horizon!r}.")
        object.__setattr__(self, "horizon", float(horizon))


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
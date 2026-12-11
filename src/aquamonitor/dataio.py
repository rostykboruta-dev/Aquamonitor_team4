import codecs
import csv
import dataclasses
import gzip
import io
import json
import math
import os
import random
import re
import statistics
import types
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Any

from aquamonitor.domain import (
    SCHEMA_VERSION, ForecastResult, HydroError, Observation, SensorError, convert_units,
)

USGS_URL = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items"

MAX_PAGES = 100

GAUGE_HEIGHT = "00065"

_SUPPORTED_DATA_EXTS = {".json", ".log"}

def _site_id(site: str) -> str:
    """Returns the site id in upper case.

    "USGS-" is added if the id has no agency prefix.
    """
    site = site.upper()
    return site if "-" in site else f"USGS-{site}"


def _sensor_id(site: str) -> str:
    """Returns "<site id>-00065"; the suffix is not repeated if it is already there."""
    site_id = _site_id(site)
    suffix = f"-{GAUGE_HEIGHT}"
    return site_id if site_id.endswith(suffix) else site_id + suffix


_LOG_RE = re.compile(
    r"^\s*(?P<time>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)"
    r"\s*\|\s*(?P<site>[A-Za-z0-9-]+)"
    r"\s*\|\s*(?P<value>-?\d+(?:\.\d+)?|--)"
    r"\s*\|\s*(?P<flag>[APE])\s*$"
)
_FLAGS = {"A": "Approved", "P": "Provisional", "E": "Estimated"}


class ParseError(HydroError):
    """Data could not be read or parsed."""


def _read_url(url: str, timeout: float) -> str:
    """Downloads one URL and returns the response text.

    Raises:
        ParseError: If the network or the server fails.
    """
    request = urllib.request.Request(url, headers={"Accept": "application/geo+json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8")
    except (urllib.error.URLError, TimeoutError, UnicodeDecodeError) as exc:
        raise ParseError(f"cannot read {url}: {exc}") from exc


def _next_url(document: object, base_url: str) -> str | None:
    """Returns the absolute URL of the page with rel="next", or None."""
    links = document.get("links") if isinstance(document, dict) else None
    if not isinstance(links, list):
        return None
    for link in links:
        if isinstance(link, dict) and link.get("rel") == "next" and link.get("href"):
            return urllib.parse.urljoin(base_url, link["href"])
    return None


def fetch_usgs_json(site: str, parameter: str = GAUGE_HEIGHT, period: str = "P7D",
                    timeout: float = 30.0) -> str:
    """Downloads measurements from the USGS Water Data API and returns the JSON text.

    Follows the `rel="next"` links, so a long period is read completely.
    One page is returned as is; several pages are merged into one FeatureCollection.
    At most MAX_PAGES pages are read.

    Raises:
        ValueError: If site is empty.
        ParseError: If the network or the server fails, a page is not valid JSON,
            the pages loop or there are more than MAX_PAGES of them.
    """
    url = build_usgs_url(site, parameter, period)
    first_text = text = _read_url(url, timeout)
    seen, features = {url}, []
    for page in range(1, MAX_PAGES + 1):
        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ParseError(f"page {page} is not valid JSON: {exc}") from exc
        page_features = document.get("features") if isinstance(document, dict) else None
        if not isinstance(page_features, list):
            raise ParseError(f"page {page} has no 'features' list.")
        features.extend(page_features)

        next_url = _next_url(document, url)
        if next_url is None:
            break
        if next_url in seen:
            raise ParseError(f"paging loop detected at {next_url}")
        seen.add(next_url)
        url, text = next_url, _read_url(next_url, timeout)
    else:
        raise ParseError(f"more than {MAX_PAGES} pages, stopped.")

    if page == 1:
        return first_text
    return json.dumps({"type": "FeatureCollection", "features": features,
                       "numberReturned": len(features)})


def build_usgs_url(site: str, parameter: str = GAUGE_HEIGHT, period: str = "P7D") -> str:
    """Builds the request URL for the measurements of one site and parameter.

    Args:
        site: Site number ("01646500") or full id ("USGS-01646500").
        parameter: USGS parameter code, "00065" is the gauge height.
        period: ISO 8601 duration ("P7D", "PT6H") or interval "2026-10-01/2026-10-07".

    Raises:
        ValueError: If site is empty.
    """
    site = site.strip()
    if not site:
        raise ValueError("site must not be empty.")
    site = _site_id(site)
    query = {"f": "json", "monitoring_location_id": site, "parameter_code": parameter,
             "time": period, "limit": 10_000, "skipGeometry": "true"}
    return f"{USGS_URL}?{urllib.parse.urlencode(query)}"


def parse_usgs_json(json_str: str) -> list[Observation]:
    """Parses a USGS JSON response (GeoJSON `features`) into observations.

    Timestamps become UTC and a null value becomes a missing observation
    (value None). Gauge height in feet (`unit_of_measure` "ft") is converted
    to meters; other units are kept as they are. The `approval_status` of the
    record becomes `Observation.status`. The sensor_id is "<site>-<parameter>",
    e.g. "USGS-01646500-00065".

    Returns:
        Observations sorted by sensor_id and time, so the slice of one sensor
        can be put into a Series directly. An empty response gives an empty list.

    Raises:
        ParseError: If the text is not valid JSON, has no `features` list
            or a record is malformed.
    """
    if not isinstance(json_str, str):
        raise ParseError("JSON input must be a string.")
    try:
        document = json.loads(json_str)
    except json.JSONDecodeError as exc:
        raise ParseError(f"invalid JSON: {exc}") from exc
    features = document.get("features") if isinstance(document, dict) else None
    if not isinstance(features, list):
        raise ParseError("expected a JSON object with a 'features' list.")

    observations = []
    for index, feature in enumerate(features):
        try:
            props = feature["properties"]
            sensor_id = f"{props['monitoring_location_id']}-{props['parameter_code']}"
            timestamp = datetime.fromisoformat(props["time"])
            raw_value = props.get("value")
            if raw_value is None:
                value = None
            elif isinstance(raw_value, bool):
                raise ValueError("boolean is not a measurement")
            else:
                value = float(raw_value)
                if not math.isfinite(value):
                    raise ValueError(f"value is not finite: {raw_value!r}")
            if value is not None and props.get("unit_of_measure") == "ft":
                value = convert_units(value, "ft", "m")
            status = props.get("approval_status")
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            observations.append(Observation(
                timestamp.astimezone(timezone.utc), sensor_id, value, status))
        except (KeyError, TypeError, ValueError, SensorError) as exc:
            raise ParseError(f"malformed record #{index}: {exc!r}") from exc
    return sorted(observations, key=lambda obs: (obs.sensor_id, obs.timestamp))


def parse_log_line(line: str) -> Observation:
    """Parses one line of a station log into an observation.

    Value is in meters; the flag becomes the status (A=Approved, P=Provisional, E=Estimated).

    Format: ``<time> | <site> | <value or --> | <flag>``, e.g.
    ``2026-10-18 12:00:00 | 01646500 | 3.72 | A``. Time without an offset is UTC;
    ``--`` means a missing value; flag is A, P or E. The sensor_id is
    "USGS-<site>-00065", as in parse_usgs_json: the site code is upper-cased,
    gets the "USGS-" prefix (unless it already has one) and the "-00065" gauge
    height suffix (unless it already has it).

    Raises:
        ParseError: If the line does not match the format or the time is invalid.
            The message contains the line.
    """
    if not isinstance(line, str):
        raise ParseError(f"log line must be a string, got {type(line).__name__}.")
    match = _LOG_RE.match(line)
    if match is None:
        raise ParseError(f"line does not match the log format: {line!r}")
    try:
        timestamp = datetime.fromisoformat(match["time"].replace(" ", "T"))
    except ValueError as exc:
        raise ParseError(f"bad timestamp in line {line!r}: {exc}") from exc
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    raw = match["value"]
    value = None if raw == "--" else float(raw)
    return Observation(timestamp.astimezone(timezone.utc),
                       _sensor_id(match["site"]), value, _FLAGS[match["flag"]])


def read_observations(path: str | os.PathLike[str]) -> list[Observation]:
    """Reads observations from a `.json` (USGS GeoJSON) or `.log` (station log) file.

    Selects the parser by case-insensitive file extension. Empty lines and `#`
    comments are ignored in `.log` files. Returns observations sorted by
    `(sensor_id, timestamp)`.

    Raises:
        OSError: If the file cannot be opened or read.
        ParseError: If the extension is unsupported, the file is empty or has no
            observations, cannot be decoded as UTF-8, or contains malformed data.
    """
    file_path = Path(path)
    ext = file_path.suffix.lower()
    if ext not in {".json", ".log"}:
        raise ParseError(f"unsupported file extension {file_path.suffix!r} for {file_path}")

    with file_path.open("rb") as fh:
        raw_bytes = fh.read()

    if not raw_bytes:
        raise ParseError(f"empty observation file: {file_path}")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ParseError(f"cannot decode {file_path} as UTF-8: {exc}") from exc

    if ext == ".json":
        observations = parse_usgs_json(text)
    else:
        observations = []
        for line_no, raw_line in enumerate(text.splitlines(), start=1):
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            try:
                observations.append(parse_log_line(raw_line))
            except ParseError as exc:
                raise ParseError(f"{file_path}:{line_no}: {exc}") from exc

    if not observations:
        raise ParseError(f"no observations found in {file_path}")

    return sorted(observations, key=lambda obs: (obs.sensor_id, obs.timestamp))


def stream_observations(path: str | os.PathLike[str]) -> Iterator[Observation]:
    """Reads a station log line by line and yields one observation per line.

    The file is never loaded whole, so a log of any size takes the memory of
    one line. Every line is parsed with parse_log_line; empty lines and `#`
    comments are skipped, as in read_observations. Unlike read_observations,
    the observations come in file order, unsorted. The file is UTF-8 (a byte
    order mark is allowed) and is closed when the generator is exhausted,
    closed or garbage-collected.

    Being a generator, it does nothing until the first observation is asked
    for, so the errors below are raised by next(), not by the call itself.

    Args:
        path: Path to the log file.

    Yields:
        Observation: The observation of the next line, in file order.

    Raises:
        ParseError: If the file cannot be opened or read, or a line is not in
            the log format; the message is "<file>:<line number>: ..." as in
            read_observations.
    """
    file_path = Path(path)
    try:
        file = file_path.open("r", encoding="utf-8-sig")
    except OSError as exc:
        raise ParseError(f"cannot open log {file_path}: {exc}") from exc
    with file:
        line_no = 0
        try:
            for line_no, line in enumerate(file, start=1):
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                try:
                    observation = parse_log_line(line)
                except ParseError as exc:
                    raise ParseError(f"{file_path}:{line_no}: {exc}") from exc
                yield observation
        except (OSError, UnicodeDecodeError) as exc:
            raise ParseError(f"cannot read log {file_path} after line {line_no}: {exc}") from exc


# --- Archive reading ---


def _iter_log_stream(stream: IO[str], source_label: str) -> Iterator[Observation]:
    """Yield observations line by line from an open text stream."""
    line_no = 0
    try:
        for line_no, line in enumerate(stream, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            try:
                observation = parse_log_line(line)
            except ParseError as exc:
                raise ParseError(f"{source_label}:{line_no}: {exc}") from exc
            yield observation
    except (OSError, UnicodeDecodeError, EOFError, zlib.error, zipfile.BadZipFile) as exc:
        raise ParseError(
            f"cannot read archive {source_label} after line {line_no}: {exc}"
        ) from exc


class ArchiveReader:
    """Context manager for reading observations from `.zip` and `.gz` archives.

    Supports `.gz` files wrapping `.json` or `.log` (e.g. ``station.log.gz``)
    and `.zip` archives containing a `.json` or `.log` member. All underlying
    file handles are guaranteed to close on exit, even when an error occurs.

    Args:
        path: Path to a `.zip` or `.gz` archive.
        member: Optional member name inside a `.zip` archive (required if the
            archive holds multiple `.json`/`.log` files).
    """

    def __init__(self, path: str | os.PathLike[str], member: str | None = None) -> None:
        self.path = Path(path)
        self.member = member
        self._resources: list[IO[Any]] = []
        self._zip: zipfile.ZipFile | None = None
        self._inner_ext: str = ""
        self._source_label: str = str(self.path)
        self._entered = False
        self._consumed = False

    def __enter__(self) -> "ArchiveReader":
        if self._entered:
            raise ParseError(f"archive {self.path} is already open.")
        ext = self.path.suffix.lower()
        if ext not in {".zip", ".gz"}:
            raise ParseError(
                f"unsupported archive extension {self.path.suffix!r} for {self.path}"
            )
        try:
            if ext == ".gz":
                self._open_gz()
            else:
                self._open_zip()
        except Exception:
            self.close()
            raise
        self._entered = True
        return self

    def _open_gz(self) -> None:
        if self.member is not None:
            raise ParseError("member parameter is supported only for .zip archives.")
        inner_name = self.path.with_suffix("").name
        inner_ext = Path(inner_name).suffix.lower()
        if inner_ext not in _SUPPORTED_DATA_EXTS:
            raise ParseError(
                f"unsupported inner file extension {Path(inner_name).suffix!r} in {self.path}"
            )
        try:
            gz_stream = gzip.open(self.path, "rt", encoding="utf-8-sig")
        except OSError as exc:
            raise ParseError(f"cannot open gzip archive {self.path}: {exc}") from exc
        self._resources.append(gz_stream)
        self._inner_ext = inner_ext
        self._source_label = f"{self.path}:{inner_name}"

    def _open_zip(self) -> None:
        try:
            zf = zipfile.ZipFile(self.path, "r")
        except (OSError, zipfile.BadZipFile) as exc:
            raise ParseError(f"cannot open zip archive {self.path}: {exc}") from exc
        self._zip = zf

        candidates = [
            info.filename
            for info in zf.infolist()
            if not info.is_dir()
            and not info.filename.startswith("__MACOSX/")
            and Path(info.filename).suffix.lower() in _SUPPORTED_DATA_EXTS
        ]
        if self.member is not None:
            if self.member not in candidates:
                raise ParseError(
                    f"member {self.member!r} not found in {self.path}; "
                    f"available: {', '.join(candidates) or 'none'}"
                )
            chosen = self.member
        else:
            if not candidates:
                raise ParseError(f"no .json or .log files found in {self.path}")
            if len(candidates) > 1:
                raise ParseError(
                    f"several data files in {self.path}, choose one with member: "
                    f"{', '.join(candidates)}"
                )
            chosen = candidates[0]

        try:
            raw_stream = zf.open(chosen, "r")
        except (OSError, KeyError, zipfile.BadZipFile) as exc:
            raise ParseError(f"cannot open member {chosen!r} in {self.path}: {exc}") from exc
        self._resources.append(raw_stream)
        text_stream = io.TextIOWrapper(raw_stream, encoding="utf-8-sig")
        self._resources.append(text_stream)
        self._inner_ext = Path(chosen).suffix.lower()
        self._source_label = f"{self.path}:{chosen}"

    def _active_text_stream(self) -> IO[str]:
        if not self._entered or not self._resources:
            raise ParseError("ArchiveReader must be used inside a 'with' block.")
        if self._consumed:
            raise ParseError(f"archive {self.path} has already been read.")
        self._consumed = True
        return self._resources[-1]

    def iter_observations(self) -> Iterator[Observation]:
        """Yield observations from the open archive without loading `.log` files into memory."""
        stream = self._active_text_stream()
        if self._inner_ext == ".log":
            yield from _iter_log_stream(stream, self._source_label)
            return
        try:
            text = stream.read()
        except (OSError, UnicodeDecodeError, EOFError, zlib.error, zipfile.BadZipFile) as exc:
            raise ParseError(f"cannot read archive {self._source_label}: {exc}") from exc
        if not text.strip():
            raise ParseError(f"empty observation file in archive: {self._source_label}")
        yield from parse_usgs_json(text)

    def __iter__(self) -> Iterator[Observation]:
        return self.iter_observations()

    def read_observations(self) -> list[Observation]:
        """Read all observations from the archive, sorted by `(sensor_id, timestamp)`."""
        observations = list(self.iter_observations())
        if not observations:
            raise ParseError(f"no observations found in archive {self._source_label}")
        return sorted(observations, key=lambda obs: (obs.sensor_id, obs.timestamp))

    def close(self) -> None:
        """Close all open streams and the archive handle."""
        while self._resources:
            resource = self._resources.pop()
            try:
                resource.close()
            except Exception:
                pass
        if self._zip is not None:
            try:
                self._zip.close()
            except Exception:
                pass
            self._zip = None
        self._entered = False

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        self.close()


def _find_spikes(observations: list[Observation], window: int, n_sigmas: float,
                 min_deviation: float) -> dict[int, str]:
    """Hampel filter: finds values far from the median of their neighbours.

    Observations must be sorted by (sensor_id, time); each sensor is checked
    on its own, missing values are skipped. A value is a spike when it differs
    from the median of `window` neighbours on each side by more than
    `n_sigmas` robust deviations and by more than `min_deviation`. A steady
    rise is not a spike because the median follows the trend.

    Returns:
        Index in `observations` -> reason for every spike.
    """
    groups: dict[str, list[tuple[int, float]]] = {}
    for index, obs in enumerate(observations):
        if obs.value is not None:
            groups.setdefault(obs.sensor_id, []).append((index, obs.value))
    spikes: dict[int, str] = {}
    for pairs in groups.values():
        indexes = [index for index, _ in pairs]
        values = [value for _, value in pairs]
        for pos, index in enumerate(indexes):
            near = values[max(0, pos - window): pos + window + 1]
            centre = statistics.median(near)
            mad = statistics.median(abs(x - centre) for x in near)
            limit = max(n_sigmas * 1.4826 * mad, min_deviation)
            if abs(values[pos] - centre) > limit:
                spikes[index] = (f"spike {values[pos]}: differs from median "
                                 f"{centre:.3f} by more than {limit:.3f}")
    return spikes


def clean_observations(
        observations: list[Observation],
        min_value: float = -3.0,
        max_value: float = 30.0,
        window: int = 5,
        n_sigmas: float = 5.0,
        min_deviation: float = 0.15,
) -> tuple[list[Observation], list[str]]:
    """Cleans observations: UTC time, duplicates, out-of-range values and spikes.

    Values are in meters. Missing values (None) are gaps, not outliers, so they are kept.
    The result is sorted by (sensor_id, time).

    Args:
        observations: Observations of any sensors and time offsets.
        min_value: Lowest allowed value (inclusive).
        max_value: Highest allowed value (inclusive).
        window: Neighbours on each side that the spike check compares with.
        n_sigmas: Spike threshold in robust standard deviations.
        min_deviation: Smallest difference from the neighbours' median (meters)
            that can be a spike, so normal noise on a flat river is kept.

    Returns:
        A tuple (cleaned observations, log of rejected records, one string each).

    Raises:
        ValueError: If window, n_sigmas or min_deviation is not positive.
    """
    if window < 1 or n_sigmas <= 0 or min_deviation <= 0:
        raise ValueError("window, n_sigmas and min_deviation must be positive.")
    kept: list[Observation] = []
    rejected: list[str] = []
    seen: set[tuple[str, datetime]] = set()
    for obs in sorted(observations, key=lambda o: (o.sensor_id, o.timestamp)):
        stamp = obs.timestamp.astimezone(timezone.utc)
        label = f"{obs.sensor_id} {stamp.isoformat()}"
        if (obs.sensor_id, stamp) in seen:
            rejected.append(f"{label}: duplicate timestamp")
            continue
        seen.add((obs.sensor_id, stamp))
        if obs.value is not None and not min_value <= obs.value <= max_value:
            rejected.append(f"{label}: value {obs.value} outside [{min_value}, {max_value}]")
            continue
        if obs.timestamp.utcoffset() != timedelta(0):
            try:
                obs = dataclasses.replace(obs, timestamp=stamp)
            except TypeError:
                obs = Observation(stamp, obs.sensor_id, obs.value, obs.status)
        kept.append(obs)
    spikes = _find_spikes(kept, window, n_sigmas, min_deviation)
    for index in sorted(spikes):
        obs = kept[index]
        rejected.append(f"{obs.sensor_id} {obs.timestamp.isoformat()}: {spikes[index]}")
    return [obs for i, obs in enumerate(kept) if i not in spikes], rejected


# --- Synthetic data (week 7) ---

def generate_synthetic_observations(
        start: datetime,
        count: int = 7 * 96,
        step_minutes: int = 15,
        sensor_id: str = "SYN-0001-00065",
        base: float = 1.5,
        daily_amplitude: float = 0.2,
        trend_per_day: float = 0.01,
        noise: float = 0.02,
        missing_share: float = 0.02,
        outlier_share: float = 0.005,
        seed: int | None = None,
) -> list[Observation]:
    """Generates a water level series (meters) when real data is not available.

    level = base + trend + daily cycle + noise; some values are replaced by gaps
    (None) and by outliers 1 m above or below, so cleaning and gap filling can be
    shown on it. The same seed gives the same series.

    Raises:
        ValueError: If start has no time zone, count or step_minutes is not a
            positive integer, noise is negative, or a share is outside [0, 1).
    """
    if start.tzinfo is None:
        raise ValueError("start must contain time zone info.")
    for name, number in (("count", count), ("step_minutes", step_minutes)):
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            raise ValueError(f"{name} must be a positive integer.")
    if noise < 0 or not 0 <= missing_share < 1 or not 0 <= outlier_share < 1:
        raise ValueError("noise must be >= 0 and the shares must be in [0, 1).")
    rng = random.Random(seed)
    observations = []
    for i in range(count):
        moment = start + timedelta(minutes=step_minutes * i)
        days = i * step_minutes / 1440
        level = (base + trend_per_day * days + daily_amplitude * math.sin(2 * math.pi * days)
                 + rng.gauss(0, noise))
        roll = rng.random()
        if roll < missing_share + outlier_share and roll >= missing_share:
            level += rng.choice((-1.0, 1.0))  # an outlier
        value = None if roll < missing_share else round(level, 3)
        observations.append(Observation(moment.astimezone(timezone.utc), sensor_id, value,
                                        "Synthetic"))
    return observations


# --- Export of results (week 7) ---

def _check_format(encoding: str, delimiter: str = ",", decimals: int = 0) -> None:
    """Raises ValueError for an unknown encoding, a delimiter that is not one character
    or negative decimals."""
    try:
        codecs.lookup(encoding)
    except LookupError:
        raise ValueError(f"unknown encoding {encoding!r}.") from None
    if len(delimiter) != 1 or not isinstance(decimals, int) or decimals < 0:
        raise ValueError("delimiter must be one character and decimals a non-negative integer.")


def export_csv(observations: Iterable[Observation], path: str | os.PathLike[str],
               encoding: str = "utf-8", delimiter: str = ",", decimals: int = 3) -> int:
    """Writes observations to a CSV file: time (ISO, UTC), sensor_id, value, status.

    A missing value or status is an empty cell; values have `decimals` digits.

    Returns:
        The number of written rows (without the header).

    Raises:
        ValueError: If the encoding is unknown, delimiter is not one character or
            decimals is negative.
        OSError: If the file cannot be written; UnicodeEncodeError if a text
            cannot be written in the chosen encoding.
    """
    _check_format(encoding, delimiter, decimals)
    rows = 0
    with open(path, "w", encoding=encoding, newline="") as fh:
        writer = csv.writer(fh, delimiter=delimiter)
        writer.writerow(["time", "sensor_id", "value", "status"])
        for obs in observations:
            value = "" if obs.value is None else f"{obs.value:.{decimals}f}"
            writer.writerow([obs.timestamp.astimezone(timezone.utc).isoformat(),
                             obs.sensor_id, value, obs.status or ""])
            rows += 1
    return rows


def export_forecast_csv(result: ForecastResult, path: str | os.PathLike[str],
                        encoding: str = "utf-8", delimiter: str = ",", decimals: int = 3) -> int:
    """Writes a forecast to a CSV file: time, value and, if present, lower and upper.

    Returns the number of written rows; raises like export_csv.
    """
    _check_format(encoding, delimiter, decimals)
    band = result.lower is not None and result.upper is not None
    with open(path, "w", encoding=encoding, newline="") as fh:
        writer = csv.writer(fh, delimiter=delimiter)
        writer.writerow(["time", "value"] + (["lower", "upper"] if band else []))
        for i, (moment, value) in enumerate(zip(result.timestamps, result.values)):
            row = [moment.astimezone(timezone.utc).isoformat(), f"{value:.{decimals}f}"]
            if result.lower is not None and result.upper is not None:
                row += [f"{result.lower[i]:.{decimals}f}", f"{result.upper[i]:.{decimals}f}"]
            writer.writerow(row)
    return len(result.values)


def export_json(observations: Iterable[Observation], path: str | os.PathLike[str],
                encoding: str = "utf-8", indent: int | None = 2) -> int:
    """Writes observations to a JSON file as {"schema_version", "observations": [...]}.

    Every item is Observation.to_dict(), so Observation.from_dict reads it back;
    non-Latin text is kept as is (ensure_ascii=False).

    Returns:
        The number of written observations.

    Raises:
        ValueError: If the encoding is unknown.
        OSError: If the file cannot be written.
    """
    _check_format(encoding)
    items = [obs.to_dict() for obs in observations]
    with open(path, "w", encoding=encoding) as fh:
        json.dump({"schema_version": SCHEMA_VERSION, "observations": items}, fh,
                  ensure_ascii=False, indent=indent)
    return len(items)

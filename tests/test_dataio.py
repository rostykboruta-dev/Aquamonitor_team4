import json
import os
import tempfile
import types
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from aquamonitor.dataio import (
    ParseError,
    build_usgs_url,
    clean_observations,
    export_csv,
    export_forecast_csv,
    export_json,
    fetch_usgs_json,
    generate_synthetic_observations,
    parse_log_line,
    parse_usgs_json,
    read_observations,
    stream_observations,
    gzip,
    zipfile,
    ArchiveReader
)
from aquamonitor.domain import ForecastResult, HydroError, Observation, Series

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE = Path(__file__).parent / "data" / "usgs_sample.json"
NEXT = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items?cursor=abc"


def feature(time: str, value, site: str = "USGS-123", parameter: str = "00065") -> dict:
    return {"type": "Feature", "properties": {
        "monitoring_location_id": site, "parameter_code": parameter,
        "time": time, "value": value, "unit_of_measure": "ft"}}


def fake_response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(payload).encode("utf-8")
    return response


class TestParseUsgsJson(unittest.TestCase):

    def test_real_sample_gives_sorted_utc_observations(self) -> None:
        """A saved response of the USGS API is turned into observations."""
        result = parse_usgs_json(SAMPLE.read_text(encoding="utf-8"))

        self.assertEqual(len(result), 48)
        self.assertEqual(result[0].sensor_id, "USGS-01646500-00065")
        self.assertIsInstance(result[0].value, float)
        self.assertEqual(result[0].timestamp.utcoffset(), timedelta(0))
        stamps = [obs.timestamp for obs in result]
        self.assertEqual(stamps, sorted(stamps))

    def test_result_fits_into_series(self) -> None:
        """Observations of one sensor satisfy the chronology rule of Series."""
        result = parse_usgs_json(SAMPLE.read_text(encoding="utf-8"))

        self.assertEqual(len(Series(result[0].sensor_id, result)), 48)

    def test_null_value_is_missing_and_offset_becomes_utc(self) -> None:
        text = json.dumps({"features": [
            feature("2026-10-18T15:05:00+03:00", "3.7"),
            feature("2026-10-18T12:00:00+00:00", None),
        ]})
        result = parse_usgs_json(text)

        self.assertIsNone(result[0].value)
        self.assertAlmostEqual(result[1].value, 3.7 * 0.3048)
        self.assertTrue(result[0].is_missing())
        self.assertEqual(result[1].timestamp, datetime(2026, 10, 18, 12, 5, tzinfo=timezone.utc))

    def test_empty_response_gives_empty_list(self) -> None:
        self.assertEqual(parse_usgs_json('{"features": []}'), [])

    def test_bad_input_raises_parse_error(self) -> None:
        good_time = "2026-10-18T12:00:00+00:00"
        bad_inputs = {
            "not json": "{oops",
            "empty string": "",
            "json array": "[]",
            "no features": '{"hello": 1}',
            "features not a list": '{"features": 5}',
            "feature is not an object": '{"features": [null]}',
            "no properties": '{"features": [{"type": "Feature"}]}',
            "no time": json.dumps({"features": [{"properties": {
                "monitoring_location_id": "USGS-1", "parameter_code": "00065", "value": "1"}}]}),
            "bad timestamp": json.dumps({"features": [feature("yesterday", "1")]}),
            "text value": json.dumps({"features": [feature(good_time, "Ice")]}),
        }
        for name, text in bad_inputs.items():
            with self.subTest(name), self.assertRaises(ParseError):
                parse_usgs_json(text)

    def test_non_string_input_raises_parse_error(self) -> None:
        with self.assertRaises(ParseError):
            parse_usgs_json(None)  # type: ignore[arg-type]

    def test_parse_error_belongs_to_project_hierarchy(self) -> None:
        self.assertTrue(issubclass(ParseError, HydroError))

    def test_bool_and_nan_values_raise_parse_error(self) -> None:
        """True, NaN and infinity are not valid measurements."""
        for bad in (True, "NaN", "inf", float("nan")):
            with self.subTest(repr(bad)), self.assertRaises(ParseError):
                parse_usgs_json(json.dumps(
                    {"features": [feature("2026-10-18T12:00:00+00:00", bad)]}))


class TestUsgsRequest(unittest.TestCase):

    def test_build_url_adds_agency_prefix(self) -> None:
        url = build_usgs_url(" 01646500 ", period="PT6H")

        self.assertIn("monitoring_location_id=USGS-01646500", url)
        self.assertIn("parameter_code=00065", url)
        self.assertIn("time=PT6H", url)

    def test_build_url_keeps_full_id_and_rejects_empty_site(self) -> None:
        self.assertIn("monitoring_location_id=USGS-01646500", build_usgs_url("USGS-01646500"))
        with self.assertRaises(ValueError):
            build_usgs_url("   ")

    def test_fetch_returns_response_text(self) -> None:
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"features": []}'
        with patch("urllib.request.urlopen", return_value=response) as urlopen:
            text = fetch_usgs_json("01646500", period="P1D", timeout=5)

        self.assertEqual(text, '{"features": []}')
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 5)
        self.assertIn("time=P1D", urlopen.call_args.args[0].full_url)

    def test_network_failure_becomes_parse_error(self) -> None:
        for failure in (urllib.error.URLError("no network"), TimeoutError("slow")):
            with self.subTest(type(failure).__name__), \
                    patch("urllib.request.urlopen", side_effect=failure):
                with self.assertRaises(ParseError):
                    fetch_usgs_json("01646500")


class TestUsgsPaging(unittest.TestCase):

    def test_two_pages_are_merged(self) -> None:
        """Pages linked by rel="next" become one response."""
        page1 = {"features": [feature("2026-10-18T10:00:00+00:00", "1.0")],
                 "links": [{"rel": "next", "href": NEXT}]}
        page2 = {"features": [feature("2026-10-18T10:05:00+00:00", "1.1"),
                              feature("2026-10-18T10:10:00+00:00", "1.2")],
                 "links": [{"rel": "self", "href": NEXT}]}
        with patch("urllib.request.urlopen",
                   side_effect=[fake_response(page1), fake_response(page2)]) as urlopen:
            text = fetch_usgs_json("01646500")

        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(urlopen.call_args_list[1].args[0].full_url, NEXT)
        values = [o.value for o in parse_usgs_json(text)]
        self.assertEqual(len(values), 3)
        for got, feet in zip(values, [1.0, 1.1, 1.2]):
            self.assertAlmostEqual(got, feet * 0.3048)

    def test_paging_loop_raises_parse_error(self) -> None:
        """A next link to an already seen page is not followed forever."""
        page = {"features": [], "links": [{"rel": "next", "href": NEXT}]}
        with patch("urllib.request.urlopen",
                   side_effect=lambda *a, **k: fake_response(page)):
            with self.assertRaises(ParseError):
                fetch_usgs_json("01646500")

    def test_too_many_pages_raises_parse_error(self) -> None:
        """Endless unique pages stop at MAX_PAGES."""

        def pages(request, timeout):
            href = NEXT + "x" * len(request.full_url)  # every URL is new
            return fake_response({"features": [], "links": [{"rel": "next", "href": href}]})

        with patch("urllib.request.urlopen", side_effect=pages), \
                patch("aquamonitor.dataio.MAX_PAGES", 3):
            with self.assertRaises(ParseError):
                fetch_usgs_json("01646500")

    def test_broken_second_page_raises_parse_error(self) -> None:
        page1 = {"features": [], "links": [{"rel": "next", "href": NEXT}]}
        bad = MagicMock()
        bad.__enter__.return_value.read.return_value = b"{oops"
        with patch("urllib.request.urlopen", side_effect=[fake_response(page1), bad]):
            with self.assertRaises(ParseError):
                fetch_usgs_json("01646500")


class TestParseLogLine(unittest.TestCase):

    def test_normal_line(self) -> None:
        obs = parse_log_line("2026-10-18 12:00:00 | 01646500 | 3.72 | A")

        self.assertEqual(obs.sensor_id, "USGS-01646500-00065")
        self.assertEqual(obs.value, 3.72)
        self.assertEqual(obs.timestamp, datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc))

    def test_full_site_id_is_not_prefixed_twice(self) -> None:
        obs = parse_log_line("2026-10-18 12:00:00 | USGS-01646500 | 3.72 | A")

        self.assertEqual(obs.sensor_id, "USGS-01646500-00065")

    def test_full_sensor_id_is_not_repeated(self) -> None:
        obs = parse_log_line("2026-10-18 12:00:00 | USGS-01646500-00065 | 3.72 | A")

        self.assertEqual(obs.sensor_id, "USGS-01646500-00065")

    def test_lowercase_site_matches_json_sensor_id(self) -> None:
        obs = parse_log_line("2026-10-18 12:00:00 | usgs-01646500 | 3.72 | A")

        self.assertEqual(obs.sensor_id, "USGS-01646500-00065")

    def test_missing_value_and_offset(self) -> None:
        obs = parse_log_line("2026-10-18T12:00+03:00 | 01646500 | -- | P")

        self.assertTrue(obs.is_missing())
        self.assertEqual(obs.timestamp, datetime(2026, 10, 18, 9, 0, tzinfo=timezone.utc))

    def test_bad_lines_raise_parse_error_with_context(self) -> None:
        bad_lines = ["", "garbage", "2026-10-18 12:00:00 | 01646500 | 3.7 | X",
                     "2026-10-18 12:00:00 | 01646500 | abc | A",
                     "2026-13-01 12:00:00 | 01646500 | 3.7 | A",
                     "2026-10-18 12:00:00 | 01646500 | 3.7"]
        for line in bad_lines:
            with self.subTest(line), self.assertRaises(ParseError) as ctx:
                parse_log_line(line)
            self.assertIn(line, str(ctx.exception))

    def test_non_string_raises_parse_error(self) -> None:
        with self.assertRaises(ParseError):
            parse_log_line(None)  # type: ignore[arg-type]

    def test_flag_becomes_status(self) -> None:
        obs = parse_log_line("2026-10-18 12:00:00 | 01646500 | 3.72 | P")
        self.assertEqual(obs.status, "Provisional")


class TestReadObservations(unittest.TestCase):
    """Week 4: read_observations(path) for .json and .log files."""

    def test_reads_json_file_sorted_by_sensor_and_time(self) -> None:
        payload = {"features": [
            feature("2026-10-18T12:10:00+00:00", "2.0", site="USGS-01646500"),
            feature("2026-10-18T12:00:00+00:00", "1.0", site="USGS-01646500"),
        ]}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "observations.JSON"
            path.write_text(json.dumps(payload), encoding="utf-8")

            result = read_observations(path)

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].sensor_id, "USGS-01646500-00065")
        self.assertEqual(result[0].timestamp, datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc))
        self.assertEqual(result[1].timestamp, datetime(2026, 10, 18, 12, 10, tzinfo=timezone.utc))

    def test_reads_log_file_skips_blanks_and_comments_and_sorts(self) -> None:
        content = (
            "# Station log sample\n"
            "\n"
            "2026-10-18 12:15:00 | 01646500 | 3.80 | A\n"
            "   # inline comment line\n"
            "2026-10-18 12:00:00 | 01646500 | 3.72 | P\n"
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "station.LOG"
            path.write_text(content, encoding="utf-8")

            result = read_observations(path)

        self.assertEqual(len(result), 2)
        self.assertEqual([o.sensor_id for o in result],
                         ["USGS-01646500-00065", "USGS-01646500-00065"])
        self.assertEqual([o.timestamp for o in result], [
            datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc),
            datetime(2026, 10, 18, 12, 15, tzinfo=timezone.utc),
        ])
        self.assertEqual([o.status for o in result], ["Provisional", "Approved"])

    def test_log_error_includes_path_and_line_number(self) -> None:
        content = (
            "# header\n"
            "2026-10-18 12:00:00 | 01646500 | 3.72 | A\n"
            "bad log line here\n"
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.log"
            path.write_text(content, encoding="utf-8")

            with self.assertRaises(ParseError) as ctx:
                read_observations(path)

        msg = str(ctx.exception)
        self.assertIn(str(path), msg)
        self.assertIn("3", msg)

    def test_unsupported_extension_raises_parse_error(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.csv"
            path.write_text("a,b\n1,2\n", encoding="utf-8")

            with self.assertRaises(ParseError):
                read_observations(path)

    def test_empty_or_comments_only_or_invalid_utf8_raises_parse_error(self) -> None:
        with TemporaryDirectory() as tmp:
            empty = Path(tmp) / "empty.log"
            empty.write_bytes(b"")
            with self.assertRaises(ParseError):
                read_observations(empty)

            comments_only = Path(tmp) / "comments.log"
            comments_only.write_text("# only comments\n\n", encoding="utf-8")
            with self.assertRaises(ParseError):
                read_observations(comments_only)

            bad_utf8 = Path(tmp) / "broken.json"
            bad_utf8.write_bytes(b"\xff\xfe\xfd")
            with self.assertRaises(ParseError):
                read_observations(bad_utf8)

    def test_missing_file_raises_os_error(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                read_observations(Path(tmp) / "missing.json")

    def test_repo_data_samples_if_present(self) -> None:
        data_dir = REPO_ROOT / "data"
        if not data_dir.exists():
            self.skipTest("data/ directory not present yet")
        samples = [p for p in data_dir.iterdir() if p.is_file() and p.suffix.lower() in {".json", ".log"}]
        self.assertGreater(len(samples), 0)
        for sample in samples:
            with self.subTest(sample.name):
                obs = read_observations(sample)
                self.assertGreater(len(obs), 0)


class TestStreamObservations(unittest.TestCase):

    LINES = ["2026-10-18 12:00:00 | 01646500 | 3.72 | A",
             "2026-10-18 12:15:00 | 01646500 | -- | P",
             "2026-10-18 12:30:00 | 01646500 | 3.80 | E"]

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, data: bytes, name: str = "station.log") -> str:
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_yields_every_line_in_file_order(self) -> None:
        text = "\n".join([self.LINES[0], "", "   ", self.LINES[1], self.LINES[2]])
        observations = list(stream_observations(self.write(text.encode("utf-8"))))

        self.assertEqual(observations, [parse_log_line(line) for line in self.LINES])

    def test_windows_line_ends_and_byte_order_mark(self) -> None:
        data = b"\xef\xbb\xbf" + "\r\n".join(self.LINES).encode("utf-8") + b"\r\n"

        self.assertEqual(list(stream_observations(self.write(data))),
                         [parse_log_line(line) for line in self.LINES])

    def test_is_a_lazy_generator(self) -> None:
        path = self.write("\n".join(self.LINES).encode("utf-8"))
        with patch("aquamonitor.dataio.parse_log_line", wraps=parse_log_line) as parse:
            stream = stream_observations(path)
            self.assertIsInstance(stream, types.GeneratorType)
            self.assertEqual(parse.call_count, 0)

            first = next(stream)
            self.assertEqual(parse.call_count, 1)
            stream.close()

        self.assertEqual(first.value, 3.72)

    def test_closing_early_releases_the_file(self) -> None:
        path = self.write("\n".join(self.LINES).encode("utf-8"))
        stream = stream_observations(path)
        next(stream)
        stream.close()

        os.remove(path)  # Windows refuses to delete a file that is still open
        self.assertFalse(os.path.exists(path))

    def test_bad_line_raises_parse_error_with_its_number(self) -> None:
        text = "\n".join([self.LINES[0], "", "garbage", self.LINES[2]])
        stream = stream_observations(self.write(text.encode("utf-8")))

        self.assertEqual(next(stream).value, 3.72)
        with self.assertRaises(ParseError) as ctx:
            next(stream)
        self.assertIn("station.log:3:", str(ctx.exception))
        self.assertIn("garbage", str(ctx.exception))

    def test_comment_lines_are_skipped(self) -> None:
        text = "\n".join(["# station 01646500", self.LINES[0], "  # checked", self.LINES[1]])

        self.assertEqual(list(stream_observations(self.write(text.encode("utf-8")))),
                         [parse_log_line(line) for line in self.LINES[:2]])

    def test_gives_the_observations_of_read_observations(self) -> None:
        text = "\n".join(["# log", self.LINES[2], "", self.LINES[0], self.LINES[1]])
        path = Path(self.write(text.encode("utf-8")))

        streamed = list(stream_observations(path))
        self.assertEqual(sorted(streamed), read_observations(path))
        self.assertEqual([obs.value for obs in streamed], [3.80, 3.72, None])

    def test_missing_file_raises_parse_error_on_first_next(self) -> None:
        stream = stream_observations(os.path.join(self.tmp.name, "absent.log"))

        with self.assertRaisesRegex(ParseError, "cannot open"):
            next(stream)

    def test_text_that_is_not_utf8_raises_parse_error(self) -> None:
        data = (self.LINES[0] + "\n").encode("utf-8") + b"\xff\xfe broken\n"
        stream = stream_observations(self.write(data))

        with self.assertRaisesRegex(ParseError, "cannot read"):
            list(stream)

    def test_empty_file_yields_nothing(self) -> None:
        self.assertEqual(list(stream_observations(self.write(b""))), [])


class TestCleanObservations(unittest.TestCase):

    def test_outlier_duplicate_and_offset(self) -> None:
        utc = timezone.utc
        plus3 = timezone(timedelta(hours=3))
        data = [
            Observation(datetime(2026, 10, 18, 12, 0, tzinfo=utc), "S1", 3.0),
            Observation(datetime(2026, 10, 18, 12, 0, tzinfo=utc), "S1", 3.1),  # duplicate
            Observation(datetime(2026, 10, 18, 12, 5, tzinfo=utc), "S1", 999.0),  # outlier
            Observation(datetime(2026, 10, 18, 15, 10, tzinfo=plus3), "S1", None),
        ]
        cleaned, rejected = clean_observations(data)

        self.assertEqual([o.value for o in cleaned], [3.0, None])
        self.assertEqual(cleaned[1].timestamp, datetime(2026, 10, 18, 12, 10, tzinfo=utc))
        self.assertEqual(len(rejected), 2)
        self.assertIn("duplicate", rejected[0])
        self.assertIn("999.0", rejected[1])

    def test_utc_copy_keeps_the_input_unchanged(self) -> None:
        plus3 = timezone(timedelta(hours=3))
        original = Observation(datetime(2026, 10, 18, 15, 10, tzinfo=plus3), "S1", 3.0, "Approved")

        cleaned, _ = clean_observations([original])

        self.assertEqual(cleaned, [Observation(datetime(2026, 10, 18, 12, 10, tzinfo=timezone.utc),
                                               "S1", 3.0, "Approved")])
        self.assertEqual(original.timestamp.utcoffset(), timedelta(hours=3))

    def test_utc_observation_is_kept_as_it_is(self) -> None:
        obs = Observation(datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc), "S1", 3.0)

        self.assertIs(clean_observations([obs])[0][0], obs)

    def test_empty_input(self) -> None:
        self.assertEqual(clean_observations([]), ([], []))

    def test_boundaries_are_inclusive(self) -> None:
        now = datetime(2026, 10, 18, tzinfo=timezone.utc)
        data = [Observation(now, "S1", -3.0),
                Observation(now + timedelta(minutes=5), "S1", 30.0)]
        self.assertEqual(len(clean_observations(data)[0]), 2)


class TestUsgsUnitsAndStatus(unittest.TestCase):

    def test_feet_become_meters_and_other_units_stay(self) -> None:
        result = parse_usgs_json(SAMPLE.read_text(encoding="utf-8"))
        self.assertAlmostEqual(result[0].value, 2.86 * 0.3048)

        item = feature("2026-10-18T12:00:00+00:00", "5")
        item["properties"]["unit_of_measure"] = "ft^3/s"
        self.assertEqual(parse_usgs_json(json.dumps({"features": [item]}))[0].value, 5.0)

    def test_status_is_kept(self) -> None:
        result = parse_usgs_json(SAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(result[0].status, "Provisional")

    def test_missing_status_is_none(self) -> None:
        result = parse_usgs_json(json.dumps({"features": [
            feature("2026-10-18T12:00:00+00:00", "1")]}))
        self.assertIsNone(result[0].status)

    def test_bad_status_raises_parse_error(self) -> None:
        item = feature("2026-10-18T12:00:00+00:00", "1")
        item["properties"]["approval_status"] = 5
        with self.assertRaises(ParseError):
            parse_usgs_json(json.dumps({"features": [item]}))


class TestSpikes(unittest.TestCase):
    """Week 3: statistical outliers in clean_observations."""

    def setUp(self) -> None:
        self.start = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)

    def level(self, minutes: int, value, sensor: str = "S1") -> Observation:
        return Observation(self.start + timedelta(minutes=minutes), sensor, value)

    def test_spike_is_rejected_with_reason(self) -> None:
        data = [self.level(5 * i, 1.0 + 0.01 * (i % 2)) for i in range(12)]
        data[6] = self.level(30, 2.5)
        cleaned, rejected = clean_observations(data)

        self.assertNotIn(2.5, [o.value for o in cleaned])
        self.assertEqual(len(cleaned), 11)
        self.assertEqual(len(rejected), 1)
        self.assertIn("spike 2.5", rejected[0])

    def test_steady_rise_is_not_a_spike(self) -> None:
        """A flood wave rising 0.1 m every 5 minutes is kept."""
        data = [self.level(5 * i, 1.0 + 0.1 * i) for i in range(30)]

        self.assertEqual(clean_observations(data), (data, []))

    def test_sensors_are_checked_separately(self) -> None:
        data = [self.level(5 * i, 1.0, "level") for i in range(8)]
        data += [self.level(5 * i, 25.0, "other") for i in range(8)]

        self.assertEqual(len(clean_observations(data)[0]), 16)

    def test_real_sample_keeps_every_point(self) -> None:
        observations = parse_usgs_json(SAMPLE.read_text(encoding="utf-8"))
        cleaned, rejected = clean_observations(observations)

        self.assertEqual((len(cleaned), rejected), (len(observations), []))

    def test_invalid_spike_parameters(self) -> None:
        for kwargs in ({"window": 0}, {"n_sigmas": 0}, {"min_deviation": -1.0}):
            with self.subTest(kwargs), self.assertRaises(ValueError):
                clean_observations([], **kwargs)


class TestSyntheticData(unittest.TestCase):
    """Week 7: a synthetic series as a backup data source."""

    START = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def test_series_has_the_asked_length_step_and_shape(self) -> None:
        obs = generate_synthetic_observations(self.START, count=96, step_minutes=15, seed=1,
                                              missing_share=0, outlier_share=0)

        self.assertEqual(len(obs), 96)
        self.assertEqual(obs[1].timestamp - obs[0].timestamp, timedelta(minutes=15))
        self.assertTrue(all(1.0 < o.value < 2.0 for o in obs))  # base 1.5 +- 0.2 cycle + noise
        Series(obs[0].sensor_id, obs)  # time strictly increases

    def test_same_seed_gives_the_same_series(self) -> None:
        first = generate_synthetic_observations(self.START, seed=5)
        self.assertEqual(first, generate_synthetic_observations(self.START, seed=5))
        self.assertNotEqual(first, generate_synthetic_observations(self.START, seed=6))

    def test_gaps_and_outliers_are_there_and_cleaning_finds_the_outliers(self) -> None:
        obs = generate_synthetic_observations(self.START, count=2000, seed=3,
                                              missing_share=0.05, outlier_share=0.01)

        gaps = sum(o.value is None for o in obs)
        self.assertTrue(50 <= gaps <= 150)
        _, rejected = clean_observations(obs)
        self.assertTrue(rejected and all("spike" in reason for reason in rejected))

    def test_bad_arguments_raise_value_error(self) -> None:
        bad = [{"count": 0}, {"count": 2.5}, {"step_minutes": -15}, {"step_minutes": True},
               {"noise": -0.1}, {"missing_share": 1.0}, {"outlier_share": -0.1}]
        for kwargs in bad:
            with self.subTest(kwargs), self.assertRaises(ValueError):
                generate_synthetic_observations(self.START, **kwargs)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            generate_synthetic_observations(datetime(2026, 12, 1))


class TestExport(unittest.TestCase):
    """Week 7: export of results to CSV and JSON."""

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        start = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        self.obs = [Observation(start, "S1", 1.23456, "Approved"),
                    Observation(start + timedelta(hours=1), "S1", None, None),
                    Observation(start + timedelta(hours=2), "S1", 2.0, "Попередні")]

    def path(self, name: str) -> str:
        return os.path.join(self.tmp.name, name)

    def test_csv_with_delimiter_decimals_and_encoding(self) -> None:
        rows = export_csv(self.obs, self.path("a.csv"), encoding="cp1251", delimiter=";", decimals=2)

        self.assertEqual(rows, 3)
        with open(self.path("a.csv"), encoding="cp1251", newline="") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(lines[0], "time;sensor_id;value;status")
        self.assertEqual(lines[1], "2026-12-01T12:00:00+00:00;S1;1.23;Approved")
        self.assertEqual(lines[2], "2026-12-01T13:00:00+00:00;S1;;")  # a gap is an empty cell
        self.assertTrue(lines[3].endswith(";Попередні"))

    def test_json_reads_back_into_the_same_observations(self) -> None:
        count = export_json(self.obs, self.path("a.json"))

        with open(self.path("a.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(count, 3)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual([Observation.from_dict(item) for item in data["observations"]], self.obs)
        with open(self.path("a.json"), encoding="utf-8") as fh:
            self.assertIn("Попередні", fh.read())  # not escaped as \\u...

    def test_forecast_csv_with_and_without_band(self) -> None:
        stamps = [o.timestamp for o in self.obs]
        plain = ForecastResult("S1", "naive", stamps, [1.0, 1.0, 1.0])
        banded = ForecastResult("S1", "ar", stamps, [1.0, 1.1, 1.2], [0.9, 1.0, 1.1], [1.1, 1.2, 1.3])

        export_forecast_csv(plain, self.path("p.csv"))
        export_forecast_csv(banded, self.path("b.csv"), decimals=1)

        with open(self.path("p.csv"), encoding="utf-8") as fh:
            self.assertEqual(fh.readline().strip(), "time,value")
        with open(self.path("b.csv"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(lines[0], "time,value,lower,upper")
        self.assertTrue(lines[2].endswith(",1.1,1.0,1.2"))

    def test_bad_format_raises_value_error(self) -> None:
        for kwargs in ({"encoding": "no-such-codec"}, {"delimiter": ";;"}, {"decimals": -1}):
            with self.subTest(kwargs), self.assertRaises(ValueError):
                export_csv(self.obs, self.path("x.csv"), **kwargs)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            export_json(self.obs, self.path("x.json"), encoding="no-such-codec")
        with self.assertRaises(UnicodeEncodeError):
            export_csv(self.obs, self.path("x.csv"), encoding="ascii")  # Cyrillic status


class TestArchiveReader(unittest.TestCase):
    """Week 6: ArchiveReader context manager for .zip and .gz archives."""

    LINES = [
        "2026-10-18 12:15:00 | 01646500 | 3.80 | A",
        "2026-10-18 12:00:00 | 01646500 | 3.72 | P",
    ]

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _path(self, name: str) -> Path:
        return Path(self.tmp.name) / name

    def test_reads_gz_log_streaming_and_sorted(self) -> None:
        gz_path = self._path("station.log.gz")
        content = "# comment\n" + "\n".join(self.LINES) + "\n"
        with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
            fh.write(content)

        with ArchiveReader(gz_path) as archive:
            streamed = list(archive)
        self.assertEqual([obs.value for obs in streamed], [3.80, 3.72])

        with ArchiveReader(gz_path) as archive:
            sorted_obs = archive.read_observations()
        self.assertEqual([obs.value for obs in sorted_obs], [3.72, 3.80])

    def test_reads_gz_json(self) -> None:
        gz_path = self._path("usgs.json.gz")
        with gzip.open(gz_path, "wb") as fh:
            fh.write(SAMPLE.read_bytes())

        with ArchiveReader(gz_path) as archive:
            obs = archive.read_observations()
        self.assertEqual(len(obs), 48)
        self.assertEqual(obs[0].sensor_id, "USGS-01646500-00065")

    def test_reads_zip_log_and_json_and_selects_member(self) -> None:
        zip_path = self._path("bundle.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("readme.txt", "ignored")
            zf.writestr("logs/station.log", "\n".join(self.LINES))
            zf.writestr("usgs.json", SAMPLE.read_text(encoding="utf-8"))

        # Multiple supported files require explicit member
        with self.assertRaises(ParseError):
            with ArchiveReader(zip_path):
                pass

        with ArchiveReader(zip_path, member="logs/station.log") as archive:
            obs_log = archive.read_observations()
        self.assertEqual(len(obs_log), 2)

        with ArchiveReader(zip_path, member="usgs.json") as archive:
            obs_json = archive.read_observations()
        self.assertEqual(len(obs_json), 48)

    def test_single_file_zip_works_without_member_name(self) -> None:
        zip_path = self._path("single.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("notes.md", "metadata")
            zf.writestr("data.log", self.LINES[0])

        with ArchiveReader(zip_path) as archive:
            obs = list(archive)
        self.assertEqual(len(obs), 1)
        self.assertEqual(obs[0].value, 3.80)

    def test_closes_underlying_handles_even_on_error(self) -> None:
        zip_path = self._path("bad_inside.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("station.log", f"{self.LINES[0]}\nbad line\n")

        reader = ArchiveReader(zip_path)
        with self.assertRaises(ParseError):
            with reader as archive:
                list(archive)

        self.assertIsNone(reader._zip)
        self.assertEqual(reader._resources, [])
        os.remove(zip_path)  # Windows fails if the file handle was leaked
        self.assertFalse(zip_path.exists())

    def test_closes_handles_when_exception_raised_inside_with_block(self) -> None:
        gz_path = self._path("interrupt.log.gz")
        with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
            fh.write("\n".join(self.LINES))

        reader = ArchiveReader(gz_path)
        with self.assertRaises(RuntimeError):
            with reader as archive:
                it = iter(archive)
                next(it)
                raise RuntimeError("boom")

        self.assertEqual(reader._resources, [])
        os.remove(gz_path)
        self.assertFalse(gz_path.exists())

    def test_bad_archives_and_usage_errors_raise_parse_error(self) -> None:
        # Unsupported archive extension
        rar_path = self._path("data.rar")
        rar_path.write_bytes(b"Rar!")
        with self.assertRaises(ParseError):
            with ArchiveReader(rar_path):
                pass

        # Gzip without inner .json/.log extension
        plain_gz = self._path("data.gz")
        with gzip.open(plain_gz, "wb") as fh:
            fh.write(b"hello")
        with self.assertRaises(ParseError):
            with ArchiveReader(plain_gz):
                pass

        # Corrupted zip & gzip
        corrupt_zip = self._path("broken.zip")
        corrupt_zip.write_bytes(b"not a zip")
        with self.assertRaises(ParseError):
            with ArchiveReader(corrupt_zip):
                pass

        corrupt_gz = self._path("broken.log.gz")
        corrupt_gz.write_bytes(b"not a gzip")
        with self.assertRaises(ParseError):
            with ArchiveReader(corrupt_gz) as archive:
                list(archive)

        # Missing file
        with self.assertRaises(ParseError):
            with ArchiveReader(self._path("absent.zip")):
                pass

        # Calling methods outside 'with'
        valid_gz = self._path("valid.log.gz")
        with gzip.open(valid_gz, "wt", encoding="utf-8") as fh:
            fh.write(self.LINES[0])
        reader = ArchiveReader(valid_gz)
        with self.assertRaises(ParseError):
            reader.read_observations()

if __name__ == "__main__":
    unittest.main()
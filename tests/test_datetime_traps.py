import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from datetime_traps import main, scan_file, scan_text  # noqa: E402
from datetime_traps.cli import Finding  # noqa: E402


def codes(source):
    return [f.code for f in scan_text(source)]


def run_cli(argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if stdin_text is None:
            rc = main(argv)
        else:
            with mock.patch.object(sys, "stdin",
                                   io.StringIO(stdin_text)):
                rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class Utcnow(unittest.TestCase):
    def test_utcnow(self):
        self.assertIn('utcnow-naive', codes('x = datetime.utcnow()'))

    def test_utcnow_attr(self):
        self.assertIn('utcnow-naive', codes('x = datetime.datetime.utcnow()'))

    def test_now_utc_ok(self):
        self.assertNotIn('utcnow-naive', codes('x = datetime.now(timezone.utc)'))

    def test_utcfromtimestamp(self):
        self.assertIn('utcfromtimestamp-naive', codes('x = datetime.utcfromtimestamp(ts)'))

    def test_fromtimestamp_utc_ok(self):
        self.assertNotIn('utcfromtimestamp-naive', codes('x = datetime.fromtimestamp(ts, tz=timezone.utc)'))

class NaiveNow(unittest.TestCase):
    def test_created_at(self):
        self.assertIn('naive-now-stored-as-utc', codes('created_at = datetime.now()'))

    def test_utc_name(self):
        self.assertIn('naive-now-stored-as-utc', codes('start_utc = datetime.now()'))

    def test_kwarg(self):
        self.assertIn('naive-now-stored-as-utc', codes('save(created_at=datetime.now())'))

    def test_aware_ok(self):
        self.assertNotIn('naive-now-stored-as-utc', codes('created_at = datetime.now(timezone.utc)'))

    def test_zoneinfo_ok(self):
        self.assertNotIn('naive-now-stored-as-utc', codes("created_at = datetime.now(ZoneInfo('Asia/Hong_Kong'))"))

    def test_generic_info(self):
        self.assertIn('naive-now-local', codes('wall = datetime.now()'))

    def test_generic_aware_ok(self):
        self.assertNotIn('naive-now-local', codes('wall = datetime.now(timezone.utc)'))

    def test_specific_suppresses_info(self):
        self.assertNotIn('naive-now-local', codes('created_at = datetime.now()'))

    def test_constructor_utc(self):
        self.assertIn('naive-datetime-utc-name', codes('epoch_utc = datetime(1970, 1, 1)'))

    def test_constructor_tz_ok(self):
        self.assertNotIn('naive-datetime-utc-name', codes('epoch_utc = datetime(1970, 1, 1, tzinfo=timezone.utc)'))

    def test_constructor_plain_ok(self):
        self.assertNotIn('naive-datetime-utc-name', codes('party = datetime(2026, 12, 20, 19, 0)'))

class Compare(unittest.TestCase):
    def test_naive_aware(self):
        self.assertIn('naive-aware-compare', codes('a = datetime.now()\nb = datetime.now(timezone.utc)\nif a < b: pass'))

    def test_aware_naive(self):
        self.assertIn('naive-aware-compare', codes('a = datetime.now(timezone.utc)\nb = datetime.utcnow()\nif a == b: pass'))

    def test_aware_aware_ok(self):
        self.assertNotIn('naive-aware-compare', codes('a = datetime.now(timezone.utc)\nb = datetime.now(timezone.utc)\nif a < b: pass'))

    def test_naive_naive_ok(self):
        self.assertNotIn('naive-aware-compare', codes('a = datetime.now()\nb = datetime.now()\nif a < b: pass'))

    def test_subtract(self):
        self.assertIn('naive-aware-subtract', codes('a = datetime.now(timezone.utc)\nb = datetime.utcnow()\nd = a - b'))

    def test_subtract_aware_ok(self):
        self.assertNotIn('naive-aware-subtract', codes('a = datetime.now(timezone.utc)\nb = datetime.now(timezone.utc)\nd = a - b'))

    def test_min_aware(self):
        self.assertIn('naive-min-max-compare', codes('a = datetime.now(timezone.utc)\nif a > datetime.min: pass'))

    def test_max_aware(self):
        self.assertIn('naive-min-max-compare', codes('a = datetime.now(timezone.utc)\nif a < datetime.max: pass'))

    def test_min_aware_sentinel_ok(self):
        self.assertNotIn('naive-min-max-compare', codes('a = datetime.now(timezone.utc)\nif a > datetime.min.replace(tzinfo=timezone.utc): pass'))

    def test_datetime_date(self):
        self.assertIn('datetime-date-compare', codes('a = datetime.now(timezone.utc)\nif a == date.today(): pass'))

    def test_datetime_date_ctor(self):
        self.assertIn('datetime-date-compare', codes('a = datetime.now(timezone.utc)\nif a > date(2026, 1, 1): pass'))

    def test_date_date_ok(self):
        self.assertNotIn('datetime-date-compare', codes('a = date.today()\nb = date(2026, 1, 1)\nif a > b: pass'))

    def test_dt_date_ok(self):
        self.assertNotIn('datetime-date-compare', codes('a = datetime.now(timezone.utc)\nif a.date() > date(2026, 1, 1): pass'))

class Pytz(unittest.TestCase):
    def test_replace_direct(self):
        self.assertIn('pytz-replace-tzinfo', codes("x = dt.replace(tzinfo=pytz.timezone('America/New_York'))"))

    def test_replace_var(self):
        self.assertIn('pytz-replace-tzinfo', codes("ny = pytz.timezone('America/New_York')\nx = dt.replace(tzinfo=ny)"))

    def test_replace_utc_ok(self):
        self.assertNotIn('pytz-replace-tzinfo', codes('x = dt.replace(tzinfo=timezone.utc)'))

    def test_replace_zoneinfo_ok(self):
        self.assertNotIn('pytz-replace-tzinfo', codes("x = dt.replace(tzinfo=ZoneInfo('America/New_York'))"))

    def test_localize_ok(self):
        self.assertNotIn('pytz-replace-tzinfo', codes("ny = pytz.timezone('America/New_York')\nx = ny.localize(dt)"))

    def test_arithmetic(self):
        self.assertIn('pytz-arithmetic-no-normalize', codes("ny = pytz.timezone('America/New_York')\nx = ny.localize(dt)\ny = x + timedelta(days=1)"))

    def test_normalize_ok(self):
        self.assertNotIn('pytz-arithmetic-no-normalize', codes("ny = pytz.timezone('America/New_York')\nx = ny.localize(dt)\ny = ny.normalize(x + timedelta(days=1))"))

    def test_zoneinfo_arithmetic_ok(self):
        self.assertNotIn('pytz-arithmetic-no-normalize', codes("x = datetime.now(ZoneInfo('America/New_York'))\ny = x + timedelta(hours=1)"))

class Timestamp(unittest.TestCase):
    def test_naive_timestamp(self):
        self.assertIn('naive-timestamp', codes('x = datetime.utcnow()\nts = x.timestamp()'))

    def test_now_timestamp(self):
        self.assertIn('naive-timestamp', codes('ts = datetime.now().timestamp()'))

    def test_aware_timestamp_ok(self):
        self.assertNotIn('naive-timestamp', codes('x = datetime.now(timezone.utc)\nts = x.timestamp()'))

    def test_fromtimestamp_no_tz(self):
        self.assertIn('fromtimestamp-no-tz', codes('x = datetime.fromtimestamp(ts)'))

    def test_fromtimestamp_tz_kw_ok(self):
        self.assertNotIn('fromtimestamp-no-tz', codes('x = datetime.fromtimestamp(ts, tz=timezone.utc)'))

    def test_fromtimestamp_tz_pos_ok(self):
        self.assertNotIn('fromtimestamp-no-tz', codes('x = datetime.fromtimestamp(ts, timezone.utc)'))

    def test_milliseconds_name(self):
        self.assertIn('fromtimestamp-milliseconds', codes('x = datetime.fromtimestamp(created_ms, tz=timezone.utc)'))

    def test_milliseconds_literal(self):
        self.assertIn('fromtimestamp-milliseconds', codes('x = datetime.fromtimestamp(1766000000000, tz=timezone.utc)'))

    def test_seconds_ok(self):
        self.assertNotIn('fromtimestamp-milliseconds', codes('x = datetime.fromtimestamp(created_s, tz=timezone.utc)'))

    def test_milliseconds_divided_ok(self):
        self.assertNotIn('fromtimestamp-milliseconds', codes('x = datetime.fromtimestamp(created_ms / 1000, tz=timezone.utc)'))

class Parsing(unittest.TestCase):
    def test_two_digit_year(self):
        self.assertIn('strptime-two-digit-year', codes("x = datetime.strptime(s, '%m/%d/%y')"))

    def test_four_digit_year_ok(self):
        self.assertNotIn('strptime-two-digit-year', codes("x = datetime.strptime(s, '%m/%d/%Y')"))

    def test_strftime_two_digit_ok(self):
        self.assertNotIn('strptime-two-digit-year', codes("x = dt.strftime('%y')"))

    def test_literal_z(self):
        self.assertIn('strptime-literal-z', codes("x = datetime.strptime(s, '%Y-%m-%dT%H:%M:%SZ')"))

    def test_offset_format_ok(self):
        self.assertNotIn('strptime-literal-z', codes("x = datetime.strptime(s, '%Y-%m-%dT%H:%M:%S%z')"))

    def test_fromisoformat_z(self):
        self.assertIn('fromisoformat-z', codes("x = datetime.fromisoformat('2026-12-20T09:00:00Z')"))

    def test_fromisoformat_offset_ok(self):
        self.assertNotIn('fromisoformat-z', codes("x = datetime.fromisoformat('2026-12-20T09:00:00+00:00')"))

    def test_fromisoformat_var_ok(self):
        self.assertNotIn('fromisoformat-z', codes('x = datetime.fromisoformat(text)'))

class Formatting(unittest.TestCase):
    def test_isoformat_z(self):
        self.assertIn('isoformat-manual-z', codes("s = dt.isoformat() + 'Z'"))

    def test_isoformat_fstring_z(self):
        self.assertIn('isoformat-manual-z', codes("s = f'{dt.isoformat()}Z'"))

    def test_isoformat_plain_ok(self):
        self.assertNotIn('isoformat-manual-z', codes('s = dt.isoformat()'))

    def test_percent_s(self):
        self.assertIn('strftime-percent-s', codes("s = dt.strftime('%s')"))

    def test_normal_format_ok(self):
        self.assertNotIn('strftime-percent-s', codes("s = dt.strftime('%Y-%m-%d')"))

    def test_week_u(self):
        self.assertIn('week-number-format', codes("s = dt.strftime('%Y week %U')"))

    def test_week_w(self):
        self.assertIn('week-number-format', codes("s = dt.strftime('%W')"))

    def test_week_v_no_g(self):
        self.assertIn('week-number-format', codes("s = dt.strftime('%Y-W%V')"))

    def test_iso_week_ok(self):
        self.assertNotIn('week-number-format', codes("s = dt.strftime('%G-W%V')"))

class Calendar(unittest.TestCase):
    def test_month_30(self):
        self.assertIn('timedelta-month-approx', codes('subscription_month = timedelta(days=30)'))

    def test_month_31_kwarg(self):
        self.assertIn('timedelta-month-approx', codes('renew(expiry=timedelta(days=31))'))

    def test_month_in_renewal(self):
        self.assertIn('timedelta-month-approx', codes('renewal = start + timedelta(days=30)'))

    def test_generic_30_ok(self):
        self.assertNotIn('timedelta-month-approx', codes('pause = timedelta(days=30)'))

    def test_week_expiry_ok(self):
        self.assertNotIn('timedelta-month-approx', codes('trial_expiry = timedelta(days=7)'))

    def test_year_365(self):
        self.assertIn('timedelta-year-approx', codes('annual_expiry = timedelta(days=365)'))

    def test_year_366(self):
        self.assertIn('timedelta-year-approx', codes('validity_year = timedelta(days=366)'))

    def test_generic_365_ok(self):
        self.assertNotIn('timedelta-year-approx', codes('window = timedelta(days=365)'))

    def test_leap_replace(self):
        self.assertIn('leap-day-replace-year', codes('x = dt.replace(year=dt.year + 1)'))

    def test_leap_replace_minus(self):
        self.assertIn('leap-day-replace-year', codes('x = dt.replace(year=dt.year - 1)'))

    def test_replace_year_literal_ok(self):
        self.assertNotIn('leap-day-replace-year', codes('x = dt.replace(year=2030)'))

    def test_month_replace(self):
        self.assertIn('month-replace-overflow', codes('x = dt.replace(month=dt.month + 1)'))

    def test_month_replace_literal_ok(self):
        self.assertNotIn('month-replace-overflow', codes('x = dt.replace(month=1, day=1)'))

    def test_dst_day(self):
        self.assertIn('dst-day-arithmetic', codes("x = datetime.now(ZoneInfo('America/New_York'))\ny = x + timedelta(days=1)"))

    def test_dst_week(self):
        self.assertIn('dst-day-arithmetic', codes('x = datetime.now(timezone.utc)\ny = x + timedelta(weeks=1)'))

    def test_hours_ok(self):
        self.assertNotIn('dst-day-arithmetic', codes("x = datetime.now(ZoneInfo('America/New_York'))\ny = x + timedelta(hours=1)"))

    def test_naive_day_ok(self):
        self.assertNotIn('dst-day-arithmetic', codes('x = datetime.now()\ny = x + timedelta(days=1)'))

class Zones(unittest.TestCase):
    def test_fixed_offset_hours(self):
        self.assertIn('fixed-offset-timezone', codes('eastern = timezone(timedelta(hours=-5))'))

    def test_fixed_offset_minutes(self):
        self.assertIn('fixed-offset-timezone', codes('india = timezone(timedelta(minutes=330))'))

    def test_fixed_zero_ok(self):
        self.assertNotIn('fixed-offset-timezone', codes('utc = timezone(timedelta(0))'))

    def test_zoneinfo_ok(self):
        self.assertNotIn('fixed-offset-timezone', codes("eastern = ZoneInfo('America/New_York')"))

    def test_tzinfo_stripped(self):
        self.assertIn('tzinfo-stripped', codes('x = datetime.now(timezone.utc)\ny = x.replace(tzinfo=None)'))

    def test_tzinfo_strip_unknown_ok(self):
        self.assertNotIn('tzinfo-stripped', codes('y = dt.replace(tzinfo=None)'))

    def test_astimezone_no_arg(self):
        self.assertIn('astimezone-no-arg', codes('y = dt.astimezone()'))

    def test_astimezone_arg_ok(self):
        self.assertNotIn('astimezone-no-arg', codes('y = dt.astimezone(timezone.utc)'))

    def test_combine_no_tz(self):
        self.assertIn('combine-no-tz', codes('x = datetime.combine(d, t)'))

    def test_combine_tz_ok(self):
        self.assertNotIn('combine-no-tz', codes('x = datetime.combine(d, t, tzinfo=timezone.utc)'))

    def test_date_today(self):
        self.assertIn('date-today-local-tz', codes('x = date.today()'))

    def test_aware_date_ok(self):
        self.assertNotIn('date-today-local-tz', codes('x = datetime.now(timezone.utc).date()'))

class Epoch(unittest.TestCase):
    def test_mktime_gmtime(self):
        self.assertIn('mktime-utc-tuple', codes('x = time.mktime(time.gmtime())'))

    def test_mktime_utc_var(self):
        self.assertIn('mktime-utc-tuple', codes('x = time.mktime(utc_tuple)'))

    def test_mktime_local_ok(self):
        self.assertNotIn('mktime-utc-tuple', codes('x = time.mktime(time.localtime())'))

    def test_timegm_local(self):
        self.assertIn('timegm-local-tuple', codes('x = calendar.timegm(time.localtime())'))

    def test_timegm_gmtime_ok(self):
        self.assertNotIn('timegm-local-tuple', codes('x = calendar.timegm(time.gmtime())'))

class Deadline(unittest.TestCase):
    def test_time_deadline(self):
        self.assertIn('deadline-wall-clock', codes('deadline = time.time() + 30'))

    def test_now_timeout(self):
        self.assertIn('deadline-wall-clock', codes('timeout = datetime.now(timezone.utc) + timedelta(seconds=5)'))

    def test_compare_deadline(self):
        self.assertIn('deadline-wall-clock', codes('if datetime.now() < deadline: pass'))

    def test_monotonic_ok(self):
        self.assertNotIn('deadline-wall-clock', codes('deadline = time.monotonic() + 30'))

    def test_monotonic_compare_ok(self):
        self.assertNotIn('deadline-wall-clock', codes('if time.monotonic() < deadline: pass'))

class Misc(unittest.TestCase):
    def test_syntax_error(self):
        self.assertIn('syntax-error', codes('def broken(:'))


class Cli(unittest.TestCase):
    def write(self, text, name="sample.py"):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, name)
        with open(path, "w") as fh:
            fh.write(text)
        return tmp, path

    def test_clean_file_exit_0(self):
        _, path = self.write(
            "from datetime import datetime, timezone\n"
            "now = datetime.now(timezone.utc)\n")
        rc, out, _ = run_cli([path])
        self.assertEqual(rc, 0)
        self.assertIn("0 error(s), 0 warning(s), 0 info", out)

    def test_warning_exit_1(self):
        _, path = self.write("x = datetime.utcnow()\n")
        rc, out, _ = run_cli([path])
        self.assertEqual(rc, 1)
        self.assertIn("utcnow-naive", out)

    def test_info_only_exit_0(self):
        _, path = self.write("x = date.today()\n")
        rc, out, _ = run_cli([path])
        self.assertEqual(rc, 0)
        self.assertIn("date-today-local-tz", out)

    def test_json_format_parses(self):
        _, path = self.write("x = datetime.utcnow()\n")
        rc, out, _ = run_cli(["--format", "json", path])
        self.assertEqual(rc, 1)
        payload = json.loads(out)
        self.assertEqual(payload["files"], 1)
        self.assertEqual(payload["summary"]["warning"], 1)
        self.assertEqual(payload["findings"][0]["code"],
                         "utcnow-naive")

    def test_stdin(self):
        rc, out, _ = run_cli(["-"], stdin_text="x = datetime.utcnow()\n")
        self.assertEqual(rc, 1)
        self.assertIn("<stdin>:1:", out)

    def test_directory_scan(self):
        tmp, _ = self.write("x = datetime.utcnow()\n")
        rc, out, _ = run_cli([tmp])
        self.assertEqual(rc, 1)
        self.assertIn("1 file(s)", out)

    def test_missing_path_exit_2(self):
        rc, _, err = run_cli(["/nonexistent/nope.py"])
        self.assertEqual(rc, 2)
        self.assertIn("no such file", err)

    def test_no_paths_is_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli([])
        self.assertEqual(ctx.exception.code, 2)

    def test_version(self):
        with self.assertRaises(SystemExit) as ctx:
            run_cli(["--version"])
        self.assertEqual(ctx.exception.code, 0)

    def test_scan_file(self):
        _, path = self.write("x = datetime.utcnow()\n")
        findings = scan_file(path)
        self.assertEqual([f.code for f in findings], ["utcnow-naive"])
        self.assertEqual(findings[0].file, path)

    def test_finding_str_and_dict(self):
        finding = Finding("a.py", 3, "warning", "utcnow-naive", "msg")
        self.assertEqual(str(finding),
                         "a.py:3: warning utcnow-naive: msg")
        self.assertEqual(finding.as_dict()["line"], 3)

    def test_syntax_error_is_error_finding(self):
        findings = scan_text("def broken(:")
        self.assertEqual(findings[0].severity, "error")
        self.assertEqual(findings[0].code, "syntax-error")

    def test_findings_sorted_by_line(self):
        findings = scan_text(
            "b = date.today()\na = datetime.utcnow()\n")
        self.assertEqual([f.line for f in findings], [1, 2])

    def test_scanned_code_is_not_executed(self):
        findings = scan_text(
            "raise SystemExit\nx = datetime.utcnow()\n")
        self.assertIn("utcnow-naive", [f.code for f in findings])


if __name__ == "__main__":
    unittest.main()

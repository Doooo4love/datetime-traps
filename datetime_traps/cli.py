"""Scan Python for datetime mistakes that quietly produce wrong times.

A token that should live for an hour expires in eight hours on one
server and already expired on another. A reminder fires an hour
late twice a year. A ``created_at`` column holds local wall-clock
times from three regions, all labelled UTC. None of that raises:
``datetime.utcnow()`` returns a naive datetime that looks like UTC
but carries no timezone, ``datetime.now()`` returns whatever the
machine's local clock says, and subtracting one from an aware
datetime is the rare case that does raise -- usually in
production, on the one code path nobody tested.

datetime-traps parses Python source with the standard library
``ast`` module and flags the shapes that produce those bugs,
explaining in plain English what actually happens and what to do
instead -- usually ``datetime.now(timezone.utc)``, ``ZoneInfo``
for a named city, ``time.monotonic()`` for deadlines, and real
calendar arithmetic for months and years. Each finding is a
prompt to look, with the mechanism spelled out.

It is a focused trap-finder, not a type checker. It never imports
or executes the code it scans, and it only knows what names and
literal shapes tell it: a variable assigned ``datetime.now()``
anywhere in the file counts as naive, with no scope or branch
analysis. Standard library only, Python 3.9+.
"""

import argparse
import ast
import json
import os
import re
import sys
from typing import Dict, List, NamedTuple, Optional, Set

__version__ = "0.1.0"

SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}


class Finding(NamedTuple):
    file: str
    line: int
    severity: str  # "error", "warning" or "info"
    code: str
    message: str

    def __str__(self):
        return "%s:%d: %s %s: %s" % (self.file, self.line,
                                     self.severity, self.code,
                                     self.message)

    def as_dict(self):
        return {"file": self.file, "line": self.line,
                "severity": self.severity, "code": self.code,
                "message": self.message}


# ------------------------------------------------------------------
# Name classification. Several rules key off names, because the
# same naive datetime that is fine for a wall-clock display is a
# bug in a column called created_at_utc.
# ------------------------------------------------------------------

UTC_TOKENS = {"utc", "gmt", "zulu"}
EXPIRY_TOKENS = {
    "expiry", "expire", "expires", "expiration", "renew", "renewal",
    "billing", "subscription", "deadline", "timeout", "valid",
    "validity", "month", "monthly", "year", "yearly", "annual",
    "annually", "anniversary", "trial", "retention", "ttl",
}
DEADLINE_TOKENS = {
    "deadline", "timeout", "expires", "expiry", "cutoff", "until",
    "end", "stop", "limit",
}


def _tokens(name):
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name or "")
    return [t.lower() for t in re.split(r"[^A-Za-z]+", parts) if t]


def _has_token(name, tokens):
    return any(t in tokens for t in _tokens(name))


def _is_utc_name(name):
    return bool(name) and _has_token(name, UTC_TOKENS)


def _is_at_name(name):
    # created_at, updated_at, expires_at: names that in most
    # schemas hold an instant, and an instant needs a timezone.
    toks = _tokens(name)
    return len(toks) >= 2 and toks[-1] == "at"


# ------------------------------------------------------------------
# Small AST helpers.
# ------------------------------------------------------------------

def _call_attr(node):
    """For a Call, return (receiver_node, attribute_name).

    ``datetime.now()`` -> (Name(id='datetime'), 'now');
    ``now()`` -> (None, 'now'); anything else -> (None, None).
    """
    if not isinstance(node, ast.Call):
        return None, None
    if isinstance(node.func, ast.Attribute):
        return node.func.value, node.func.attr
    if isinstance(node.func, ast.Name):
        return None, node.func.id
    return None, None


def _dotted(node):
    """'datetime.timezone.utc' style dotted name, or None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _expr_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _expr_name(node.value)
    return None


def _target_names(node):
    names = []
    if isinstance(node, (ast.Name, ast.Attribute)):
        name = _expr_name(node)
        if name:
            names.append(name)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            names.extend(_target_names(elt))
    return names


def _string_literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _number_literal(node):
    if isinstance(node, ast.UnaryOp) and isinstance(
            node.op, (ast.USub, ast.UAdd)):
        value = _number_literal(node.operand)
        if value is None:
            return None
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Constant) and isinstance(
            node.value, (int, float)) and not isinstance(
            node.value, bool):
        return node.value
    return None


def _kwarg(node, name):
    for keyword in node.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _is_none(node):
    return isinstance(node, ast.Constant) and node.value is None


def _contains_call_attr(node, attrs):
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            _, attr = _call_attr(child)
            if attr in attrs:
                return True
    return False


def _timedelta_days(node):
    """Days value if *node* is timedelta(days=<number>), else None.

    Also handles timedelta(weeks=1) -> 7 and a positional first
    argument, which is days.
    """
    if not isinstance(node, ast.Call):
        return None
    _, attr = _call_attr(node)
    if attr != "timedelta":
        return None
    days = _kwarg(node, "days")
    if days is not None:
        return _number_literal(days)
    weeks = _kwarg(node, "weeks")
    if weeks is not None:
        value = _number_literal(weeks)
        return None if value is None else value * 7
    if node.args:
        return _number_literal(node.args[0])
    return None


def _is_timedelta_call(node):
    if not isinstance(node, ast.Call):
        return False
    _, attr = _call_attr(node)
    return attr == "timedelta"


# ------------------------------------------------------------------
# The scanner. A crude file-wide pre-pass tracks which names hold
# naive datetimes, aware datetimes, plain dates and pytz objects,
# so comparisons and arithmetic between them can be judged.
# ------------------------------------------------------------------

class _Scanner(ast.NodeVisitor):
    def __init__(self, text, filename):
        self.text = text
        self.filename = filename
        self.findings = []
        self.naive_vars = set()       # names holding naive datetimes
        self.aware_vars = set()       # names holding aware datetimes
        self.date_vars = set()        # names holding plain dates
        self.datetime_vars = set()    # names holding datetimes
        self.pytz_tz_vars = set()     # names holding pytz timezones
        self.pytz_vars = set()        # pytz-localized datetimes
        self.uses_pytz = False
        self._specific_now = set()    # id() of now() already reported
        self._seen = set()            # (line, code) already emitted
        self._normalized = set()      # id() of pytz-normalized exprs

    def add(self, node, severity, code, message):
        line = getattr(node, "lineno", 1)
        key = (line, code)
        if key in self._seen:
            return
        self._seen.add(key)
        self.findings.append(Finding(self.filename, line, severity,
                                     code, message))

    def run(self):
        try:
            tree = ast.parse(self.text, filename=self.filename)
        except SyntaxError as exc:
            self.findings.append(Finding(
                self.filename, exc.lineno or 1, "error",
                "syntax-error",
                "file does not parse (%s), so nothing in it was "
                "scanned" % (exc.msg or "syntax error")))
            return self.findings
        self._collect(tree)
        self.visit(tree)
        self.findings.sort(key=lambda f: (f.line,
                                          SEVERITY_RANK[f.severity],
                                          f.code))
        return self.findings

    # -- classification -------------------------------------------

    def classify(self, node):
        """Tags for an expression: any of 'naive', 'aware', 'date',
        'datetime', 'pytz' (pytz-localized). Empty if unknown."""
        if node is None:
            return set()
        if isinstance(node, ast.Name):
            tags = set()
            if node.id in self.naive_vars:
                tags.add("naive")
            if node.id in self.aware_vars:
                tags.add("aware")
            if node.id in self.date_vars:
                tags.add("date")
            if node.id in self.datetime_vars:
                tags.add("datetime")
            if node.id in self.pytz_vars:
                tags.add("pytz")
            return tags
        if isinstance(node, ast.BinOp) and isinstance(
                node.op, (ast.Add, ast.Sub)):
            # datetime +/- timedelta keeps the datetime's tags;
            # datetime - datetime is a timedelta, handled by callers
            # checking both sides themselves.
            left, right = self.classify(node.left), \
                self.classify(node.right)
            if _is_timedelta_call(node.right):
                return left
            if _is_timedelta_call(node.left):
                return right
            return set()
        if isinstance(node, ast.IfExp):
            return self.classify(node.body) | self.classify(node.orelse)
        if not isinstance(node, ast.Call):
            return set()
        receiver, attr = _call_attr(node)
        recv_name = _dotted(receiver) if receiver is not None else None
        recv_last = recv_name.rsplit(".", 1)[-1] if recv_name else None
        if attr in ("utcnow", "utcfromtimestamp"):
            return {"naive", "datetime"}
        if attr == "now" and recv_last in ("datetime", None):
            if node.args or _kwarg(node, "tz") is not None:
                return {"aware", "datetime"}
            return {"naive", "datetime"}
        if attr == "today" and recv_last == "date":
            return {"date"}
        if attr == "fromtimestamp":
            if len(node.args) >= 2 or _kwarg(node, "tz") is not None:
                return {"aware", "datetime"}
            return {"naive", "datetime"}
        if attr == "fromisoformat":
            return {"datetime"}  # awareness depends on the string
        if attr == "strptime":
            fmt = _string_literal(node.args[1]) if len(node.args) > 1 \
                else None
            if fmt and ("%z" in fmt or "%Z" in fmt):
                return {"aware", "datetime"}
            return {"naive", "datetime"}
        if attr == "combine":
            if _kwarg(node, "tzinfo") is not None:
                return {"aware", "datetime"}
            return {"naive", "datetime"}
        if receiver is None and attr == "datetime":
            if _kwarg(node, "tzinfo") is not None:
                return {"aware", "datetime"}
            return {"naive", "datetime"}
        if receiver is None and attr == "date":
            return {"date"}
        if attr == "date" and receiver is not None:
            return {"date"}
        if attr == "astimezone":
            return {"aware", "datetime"}
        if attr == "localize":
            return {"aware", "datetime", "pytz"}
        if attr == "normalize":
            return {"aware", "datetime", "pytz"}
        if attr == "replace" and receiver is not None:
            tzinfo = _kwarg(node, "tzinfo")
            if tzinfo is not None:
                if _is_none(tzinfo):
                    return {"naive", "datetime"}
                return {"aware", "datetime"}
            return self.classify(receiver)
        return set()

    def _collect(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names]
                module = getattr(node, "module", "") or ""
                if "pytz" in names or module == "pytz" or \
                        module.startswith("pytz."):
                    self.uses_pytz = True
        # A few passes so `b = a + timedelta(...)` after
        # `a = datetime.now()` resolves regardless of order.
        assignments = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    for name in _target_names(target):
                        assignments.append((name, node.value))
            elif isinstance(node, ast.AnnAssign) and node.value:
                for name in _target_names(node.target):
                    assignments.append((name, node.value))
        for _ in range(4):
            for name, value in assignments:
                tags = self.classify(value)
                if "naive" in tags:
                    self.naive_vars.add(name)
                if "aware" in tags:
                    self.aware_vars.add(name)
                if "date" in tags:
                    self.date_vars.add(name)
                if "datetime" in tags:
                    self.datetime_vars.add(name)
                if "pytz" in tags:
                    self.pytz_vars.add(name)
                if isinstance(value, ast.Call):
                    dotted = _dotted(value.func)
                    if dotted and "pytz" in dotted.split(".") and \
                            dotted.rsplit(".", 1)[-1] == "timezone":
                        self.pytz_tz_vars.add(name)


    # -- assignments: name-context rules --------------------------

    def _check_assignment(self, targets, value):
        names = []
        for target in targets:
            names.extend(_target_names(target))
        if not names or value is None:
            return
        tags = self.classify(value)
        _, attr = _call_attr(value) if isinstance(value, ast.Call) \
            else (None, None)
        for name in names:
            if attr == "now" and "naive" in tags and (
                    _is_utc_name(name) or _is_at_name(name)):
                self._specific_now.add(id(value))
                self.add(
                    value, "warning", "naive-now-stored-as-utc",
                    "datetime.now() with no timezone assigned to "
                    "%r: now() returns the machine's local wall "
                    "clock as a naive datetime, so the stored "
                    "value is local time wearing a UTC/instant "
                    "label -- on a server in another region it is "
                    "hours off, and nothing in the value says so "
                    "-- use datetime.now(timezone.utc)"
                    % name)
            if attr == "datetime" and "naive" in tags and \
                    _is_utc_name(name):
                self.add(
                    value, "warning", "naive-datetime-utc-name",
                    "datetime(...) with no tzinfo assigned to %r: "
                    "the constructor builds a naive datetime, so "
                    "the UTC in the name is a promise the value "
                    "does not keep -- comparisons with aware "
                    "datetimes raise TypeError and .timestamp() "
                    "reads it as local time -- pass "
                    "tzinfo=timezone.utc" % name)
            if _has_token(name, EXPIRY_TOKENS):
                for child in ast.walk(value):
                    days = _timedelta_days(child)
                    if days is not None:
                        self._check_timedelta_approx(child, days,
                                                      name)
            if _has_token(name, DEADLINE_TOKENS) and \
                    _contains_call_attr(value, ("now", "time")) and \
                    not _contains_call_attr(value, ("monotonic",)):
                # Only when a wall clock is the basis: now()/time()
                # anywhere in the expression (often + timedelta).
                for child in ast.walk(value):
                    if isinstance(child, ast.Call):
                        recv, cattr = _call_attr(child)
                        dotted = _dotted(recv) if recv is not None \
                            else None
                        if cattr == "now" or (
                                cattr == "time" and dotted in
                                ("time", None)):
                            self._specific_now.add(id(child))
                            self.add(
                                value, "warning",
                                "deadline-wall-clock",
                                "%r is computed from the wall clock: "
                                "NTP corrections, DST and manual "
                                "clock changes can move wall time "
                                "backwards or jump it forwards, so "
                                "the deadline fires late, early, "
                                "or never -- use time.monotonic() "
                                "for deadlines and timeouts, and "
                                "keep wall-clock datetimes for "
                                "display and storage" % name)
                            break

    def _check_timedelta_approx(self, node, days, context):
        if days in (30, 31):
            self.add(
                node, "warning", "timedelta-month-approx",
                "timedelta(days=%d) standing in for a month in "
                "%r: months are 28-31 days, so a subscription or "
                "expiry computed this way drifts by days over a "
                "year and lands on the wrong date after February "
                "-- use calendar arithmetic (dateutil.relativedelta"
                "(months=1), or add a month via year/month fields "
                "with the day clamped)" % (days, context))
        elif days in (365, 366):
            self.add(
                node, "warning", "timedelta-year-approx",
                "timedelta(days=%d) standing in for a year in %r: "
                "leap years have 366 days, so anniversaries and "
                "annual expiries drift a day early after each "
                "February 29 -- use calendar arithmetic "
                "(relativedelta(years=1), or replace(year=...) "
                "with a February 29 guard)"
                % (days, context))

    def visit_Assign(self, node):
        self._check_assignment(node.targets, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self._check_assignment([node.target], node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node):
        self.generic_visit(node)


    # -- calls -----------------------------------------------------

    def visit_Call(self, node):
        receiver, attr = _call_attr(node)
        dotted = _dotted(receiver) if receiver is not None else None
        recv_last = dotted.rsplit(".", 1)[-1] if dotted else None
        recv_tags = self.classify(receiver) if receiver is not None \
            else set()

        if attr == "utcnow":
            self.add(
                node, "warning", "utcnow-naive",
                "datetime.utcnow() returns a naive datetime: it is "
                "UTC wall time with no tzinfo attached (and "
                "deprecated since Python 3.12), so comparing it "
                "with an aware datetime raises TypeError and "
                ".timestamp() treats it as local time -- use "
                "datetime.now(timezone.utc)")
        elif attr == "utcfromtimestamp":
            self.add(
                node, "warning", "utcfromtimestamp-naive",
                "datetime.utcfromtimestamp() returns a naive "
                "datetime in UTC (deprecated since Python 3.12): "
                "the value looks like an instant but carries no "
                "tzinfo, so later arithmetic reads it as local "
                "time -- use datetime.fromtimestamp(ts, "
                "tz=timezone.utc)")
        elif attr == "now" and recv_last in ("datetime", None):
            if not node.args and _kwarg(node, "tz") is None and \
                    id(node) not in self._specific_now:
                self.add(
                    node, "info", "naive-now-local",
                    "datetime.now() with no timezone returns the "
                    "machine's local wall clock as a naive "
                    "datetime: fine for display, wrong the moment "
                    "it is stored, compared with an aware value, "
                    "or the server moves region -- "
                    "datetime.now(timezone.utc) for instants, "
                    "ZoneInfo(...) for a named city's wall time")
        elif attr == "today" and recv_last == "date":
            self.add(
                node, "info", "date-today-local-tz",
                "date.today() uses the machine's local timezone: "
                "on a UTC server it flips to tomorrow hours "
                "before your users in another region do, so "
                "'today' boundaries disagree with the people "
                "reading them -- derive it from an aware now in "
                "the timezone that matters: "
                "datetime.now(ZoneInfo(...)).date()")
        elif attr == "fromtimestamp":
            has_tz = len(node.args) >= 2 or \
                _kwarg(node, "tz") is not None
            if not has_tz:
                self.add(
                    node, "warning", "fromtimestamp-no-tz",
                    "datetime.fromtimestamp() with no tz converts "
                    "the epoch value to the machine's local wall "
                    "clock and drops the timezone: the same "
                    "timestamp renders hours apart on machines in "
                    "different regions -- pass tz=timezone.utc "
                    "(or a ZoneInfo) and convert for display")
            if node.args:
                arg = node.args[0]
                arg_name = _expr_name(arg) or ""
                if isinstance(arg, ast.Subscript):
                    arg_name = _string_literal(arg.slice) or arg_name
                literal = _number_literal(arg)
                if _has_token(arg_name, {"ms", "millis",
                                         "milliseconds"}) or \
                        (literal is not None and literal > 10**11):
                    self.add(
                        node, "warning",
                        "fromtimestamp-milliseconds",
                        "fromtimestamp() takes seconds, but this "
                        "argument looks like milliseconds: a "
                        "millisecond epoch read as seconds lands "
                        "tens of thousands of years in the future "
                        "(or overflows) -- divide by 1000 first, "
                        "and name the unit in the variable")
        elif attr == "timestamp" and receiver is not None:
            if "naive" in recv_tags:
                self.add(
                    node, "warning", "naive-timestamp",
                    ".timestamp() on a naive datetime assumes the "
                    "value is local wall time: a naive UTC value "
                    "on a UTC+8 machine converts to an epoch "
                    "eight hours early -- make it aware first "
                    "(replace(tzinfo=timezone.utc) only if it "
                    "really is UTC), then call .timestamp()")
        elif attr == "astimezone" and receiver is not None:
            if not node.args and _kwarg(node, "tz") is None:
                self.add(
                    node, "info", "astimezone-no-arg",
                    "astimezone() with no argument converts to "
                    "the machine's local timezone, whatever that "
                    "happens to be where this runs -- pass the "
                    "target explicitly, e.g. "
                    "astimezone(ZoneInfo('Asia/Hong_Kong')), so "
                    "the result does not change with the server")
        elif attr == "combine":
            if _kwarg(node, "tzinfo") is None:
                self.add(
                    node, "info", "combine-no-tz",
                    "datetime.combine() with no tzinfo builds a "
                    "naive datetime: the date and time are glued "
                    "together with no statement of where on Earth "
                    "they apply -- pass tzinfo=... if the result "
                    "is an instant rather than a wall-clock "
                    "reading")
        elif attr == "replace" and receiver is not None:
            self._check_replace(node, receiver)
        elif attr in ("strptime", "strftime"):
            self._check_strf(node, attr)
        elif attr == "fromisoformat":
            if node.args:
                text = _string_literal(node.args[0])
                if text and text.endswith(("Z", "z")):
                    self.add(
                        node, "warning", "fromisoformat-z",
                        "fromisoformat() with a trailing 'Z': "
                        "before Python 3.11 this raises ValueError "
                        "('Z' was not accepted), so the same code "
                        "parses on a new interpreter and crashes "
                        "on an older one -- normalize first: "
                        "text.replace('Z', '+00:00'), or require "
                        "3.11+ explicitly")
        elif attr == "mktime":
            if node.args and _contains_call_attr(
                    node.args[0], ("gmtime", "utcnow",
                                   "utcfromtimestamp")) or \
                    (node.args and _is_utc_name(
                        _expr_name(node.args[0]) or "")):
                self.add(
                    node, "warning", "mktime-utc-tuple",
                    "time.mktime() reads its tuple as local time, "
                    "but this tuple is UTC: the epoch comes out "
                    "shifted by the machine's UTC offset -- use "
                    "calendar.timegm() for a UTC tuple")
        elif attr == "timegm":
            if node.args and _contains_call_attr(
                    node.args[0], ("localtime",)):
                self.add(
                    node, "warning", "timegm-local-tuple",
                    "calendar.timegm() reads its tuple as UTC, "
                    "but time.localtime() produced local wall "
                    "time: the epoch comes out shifted by the "
                    "machine's UTC offset -- use time.mktime() "
                    "for a local tuple, or take a gmtime() tuple")
        elif attr == "timezone" and receiver is None:
            self._check_fixed_offset(node)
        elif attr == "normalize":
            for child in ast.walk(node):
                if isinstance(child, ast.BinOp):
                    self._normalized.add(id(child))
        elif attr == "timedelta":
            # Keyword-argument context: renew(timedelta(days=30))
            # is judged by the assignment rule; a bare call here
            # only counts with an expiry-ish keyword name, which
            # the parent call check below handles via keywords.
            pass

        # timedelta(days=30) passed as an expiry-ish keyword.
        for keyword in node.keywords:
            if keyword.arg and _has_token(keyword.arg, EXPIRY_TOKENS):
                days = _timedelta_days(keyword.value)
                if days is not None:
                    self._check_timedelta_approx(
                        keyword.value, days, keyword.arg)
            if keyword.arg and (_is_utc_name(keyword.arg) or
                                _is_at_name(keyword.arg)):
                kattr = _call_attr(keyword.value)[1] \
                    if isinstance(keyword.value, ast.Call) else None
                if kattr == "now" and \
                        "naive" in self.classify(keyword.value):
                    self._specific_now.add(id(keyword.value))
                    self.add(
                        keyword.value, "warning",
                        "naive-now-stored-as-utc",
                        "datetime.now() with no timezone passed "
                        "as %r: now() is the machine's local wall "
                        "clock, so the stored instant is off by "
                        "the server's UTC offset -- use "
                        "datetime.now(timezone.utc)" % keyword.arg)
        self.generic_visit(node)

    def _check_fixed_offset(self, node):
        if not node.args:
            return
        days = _timedelta_days(node.args[0])
        if _is_timedelta_call(node.args[0]):
            hours = _kwarg(node.args[0], "hours")
            minutes = _kwarg(node.args[0], "minutes")
            offset = None
            if hours is not None:
                offset = _number_literal(hours)
            elif minutes is not None:
                value = _number_literal(minutes)
                offset = None if value is None else value / 60.0
            elif days is not None:
                offset = days * 24
            if offset:  # non-zero fixed offset
                self.add(
                    node, "warning", "fixed-offset-timezone",
                    "timezone(timedelta(hours=%s)) is a fixed "
                    "offset with no daylight-saving rules: if "
                    "this stands in for a named city (New York, "
                    "London, Sydney), it is wrong by an hour for "
                    "half the year -- use "
                    "ZoneInfo('America/New_York') and let the tz "
                    "database carry the DST transitions; keep a "
                    "fixed offset only when the offset itself is "
                    "the contract" % (offset,))

    def _check_replace(self, node, receiver):
        tzinfo = _kwarg(node, "tzinfo")
        if tzinfo is not None:
            if _is_none(tzinfo):
                if "aware" in self.classify(receiver):
                    self.add(
                        node, "warning", "tzinfo-stripped",
                        "replace(tzinfo=None) strips the timezone "
                        "off an aware datetime: the wall-clock "
                        "numbers stay, the meaning goes, and "
                        "everything downstream reads it as local "
                        "or naive UTC -- convert first with "
                        "astimezone(...) if you need a particular "
                        "wall time, and keep the tzinfo")
            else:
                tz_dotted = _dotted(tzinfo.func) \
                    if isinstance(tzinfo, ast.Call) \
                    else _dotted(tzinfo)
                tz_name = _expr_name(tzinfo)
                is_pytz = (tz_dotted and "pytz" in
                           tz_dotted.split(".")) or \
                    (tz_name in self.pytz_tz_vars)
                if is_pytz:
                    self.add(
                        node, "warning", "pytz-replace-tzinfo",
                        "replace(tzinfo=<pytz timezone>) does not "
                        "do what it looks like: pytz timezones "
                        "carry historical offsets, and replace() "
                        "picks the first one (for America/New_York "
                        "that is LMT, UTC-04:56), so the instant "
                        "is off by minutes to an hour -- use "
                        "tz.localize(naive_dt) instead, or move "
                        "to ZoneInfo where replace() is correct")
        year = _kwarg(node, "year")
        if year is not None and isinstance(year, ast.BinOp):
            self.add(
                node, "warning", "leap-day-replace-year",
                "replace(year=...) with computed year: if this "
                "date is February 29, the target year usually "
                "has no February 29 and replace() raises "
                "ValueError -- anniversaries and annual renewals "
                "crash one year in four -- guard it (try/except "
                "and clamp to Feb 28 or Mar 1, whichever the "
                "business rule says) or use relativedelta")
        month = _kwarg(node, "month")
        if month is not None and isinstance(month, ast.BinOp):
            self.add(
                node, "warning", "month-replace-overflow",
                "replace(month=...) with computed month: "
                "month=13 raises ValueError in December, and "
                "January 31 shifted to February raises too "
                "because February has no 31st -- do calendar "
                "arithmetic instead (relativedelta(months=1), "
                "or compute year/month with divmod and clamp "
                "the day)")

    def _check_strf(self, node, attr):
        fmt_node = None
        if attr == "strptime" and len(node.args) > 1:
            fmt_node = node.args[1]
        elif attr == "strftime" and node.args:
            fmt_node = node.args[0]
        fmt = _string_literal(fmt_node) if fmt_node is not None \
            else None
        if fmt is None:
            return
        if attr == "strptime" and "%y" in fmt:
            self.add(
                node, "warning", "strptime-two-digit-year",
                "%y parses a two-digit year with a pivot: "
                "69-99 become 1969-1999 and 00-68 become "
                "2000-2068, so a birth year or expiry written "
                "'69' silently lands a century away from what "
                "the writer meant -- prefer %Y and four-digit "
                "years in anything stored or exchanged")
        if "%s" in fmt:
            self.add(
                node, "warning", "strftime-percent-s",
                "%s is not a portable strftime directive: it "
                "is a glibc extension for epoch seconds, absent "
                "on Windows and some other platforms, where it "
                "prints literally or raises -- use "
                "int(dt.timestamp()) for epoch seconds")
        if "%U" in fmt or "%W" in fmt:
            self.add(
                node, "info", "week-number-format",
                "%U/%W number weeks from the first Sunday/"
                "Monday of the year and call the days before it "
                "week 0: that is neither the ISO week (%V, "
                "with %G for its year) nor what most reports "
                "mean by 'week 1', so year-boundary dates land "
                "in a week that does not exist in the other "
                "system -- pick ISO (%G-W%V) or state the "
                "convention explicitly")
        elif "%V" in fmt and "%G" not in fmt:
            self.add(
                node, "info", "week-number-format",
                "%V is the ISO week number, but without %G "
                "(the ISO week-year) it pairs with the calendar "
                "year: 2027-01-01 is ISO week 53 of 2026, so "
                "formatting it with %Y gives '2027-W53', a "
                "week that never happens -- use %G-W%V "
                "together")
        if attr == "strptime" and fmt.rstrip().endswith("Z") and \
                "%z" not in fmt and "%Z" not in fmt:
            self.add(
                node, "warning", "strptime-literal-z",
                "the format ends in a literal 'Z', so strptime "
                "matches the Z and throws the information away: "
                "the result is a naive datetime that was UTC, "
                "indistinguishable from local wall time "
                "downstream -- parse with %z (after replacing "
                "'Z' with '+00:00') or attach "
                "tzinfo=timezone.utc to the result")


    # -- comparisons and arithmetic --------------------------------

    def _is_min_max(self, node):
        dotted = _dotted(node)
        return dotted in ("datetime.min", "datetime.max",
                          "datetime.datetime.min",
                          "datetime.datetime.max")

    def visit_Compare(self, node):
        operands = [node.left] + list(node.comparators)
        for left, right in zip(operands, operands[1:]):
            self._check_pair(node, left, right)
            self._check_pair(node, right, left)
        # Wall clock compared against a deadline-named value.
        for operand in operands:
            if _contains_call_attr(operand, ("now",)):
                others = [o for o in operands if o is not operand]
                if any(_has_token(_expr_name(o) or "",
                                  DEADLINE_TOKENS)
                       for o in others):
                    for child in ast.walk(operand):
                        if isinstance(child, ast.Call) and \
                                _call_attr(child)[1] == "now":
                            self._specific_now.add(id(child))
                    self.add(
                        node, "warning", "deadline-wall-clock",
                        "a deadline checked against the wall "
                        "clock: NTP corrections, DST and manual "
                        "clock changes can move wall time "
                        "backwards or jump it forwards, so the "
                        "deadline fires late, early, or never -- "
                        "use time.monotonic() for deadlines and "
                        "timeouts")
        self.generic_visit(node)

    def _check_pair(self, node, left, right):
        lt, rt = self.classify(left), self.classify(right)
        if "naive" in lt and "aware" in rt:
            self.add(
                node, "error", "naive-aware-compare",
                "comparing a naive datetime with an aware one: "
                "ordering comparisons raise TypeError ('can't "
                "compare offset-naive and offset-aware "
                "datetimes'), and == quietly returns False "
                "instead of comparing instants -- make both "
                "aware (datetime.now(timezone.utc), and attach "
                "the right tzinfo to stored values)")
        if "datetime" in lt and "date" in rt and \
                "datetime" not in rt:
            self.add(
                node, "error", "datetime-date-compare",
                "comparing a datetime with a plain date: "
                "ordering raises TypeError and == is always "
                "False, even at midnight on the same day -- "
                "compare dt.date() with the date, or combine "
                "the date into an aware datetime first")
        if self._is_min_max(left) and "aware" in rt:
            self.add(
                node, "warning", "naive-min-max-compare",
                "datetime.min/max are naive, so using one as a "
                "sentinel against an aware datetime raises "
                "TypeError on ordering comparisons -- use "
                "datetime.min.replace(tzinfo=timezone.utc) (and "
                "the same for max) as the sentinel")

    def visit_BinOp(self, node):
        left, right = node.left, node.right
        lt, rt = self.classify(left), self.classify(right)
        if isinstance(node.op, ast.Sub):
            if ("naive" in lt and "aware" in rt) or \
                    ("aware" in lt and "naive" in rt):
                self.add(
                    node, "error", "naive-aware-subtract",
                    "subtracting naive and aware datetimes "
                    "raises TypeError ('can't subtract "
                    "offset-naive and offset-aware datetimes') "
                    "-- and where it does not raise, because "
                    "one side was quietly made naive, the "
                    "duration is off by the UTC offset -- make "
                    "both aware before subtracting")
        if isinstance(node.op, (ast.Add, ast.Sub)):
            for dt_node, td_node, tags in (
                    (left, right, lt), (right, left, rt)):
                days = _timedelta_days(td_node)
                if days is not None and abs(days) >= 1 and \
                        "aware" in tags:
                    self.add(
                        node, "info", "dst-day-arithmetic",
                        "adding timedelta(days=%s) to an aware "
                        "datetime adds 24-hour periods, not "
                        "calendar days: across a daylight-saving "
                        "transition the wall-clock time shifts "
                        "by an hour, so a daily 09:00 job runs "
                        "at 10:00 (or 08:00) after the change -- "
                        "if you mean 'same wall time tomorrow', "
                        "add to the naive wall time and "
                        "re-localize, or use a calendar-aware "
                        "library" % (days,))
                if _is_timedelta_call(td_node) and "pytz" in tags \
                        and id(node) not in self._normalized:
                    self.add(
                        node, "warning",
                        "pytz-arithmetic-no-normalize",
                        "arithmetic on a pytz-localized datetime "
                        "without normalize(): pytz keeps the old "
                        "UTC offset after +/- timedelta, so "
                        "crossing a DST transition leaves the "
                        "offset wrong by an hour -- wrap it: "
                        "tz.normalize(dt + timedelta(...)), or "
                        "move to ZoneInfo, where arithmetic "
                        "recomputes the offset")
            # isoformat() + "Z"
            for a, b in ((left, right), (right, left)):
                if isinstance(node.op, ast.Add) and \
                        _contains_call_attr(a, ("isoformat",)):
                    text = _string_literal(b)
                    if text == "Z":
                        self.add(
                            node, "warning", "isoformat-manual-z",
                            "isoformat() + 'Z' appends the UTC "
                            "designator by hand: if the datetime "
                            "is naive local time, the Z is a lie; "
                            "if it is aware, isoformat() already "
                            "emitted '+00:00' and the result "
                            "('...+00:00Z') parses nowhere -- "
                            "convert to UTC, then replace "
                            "'+00:00' with 'Z', or emit the "
                            "offset as-is")
        self.generic_visit(node)

    def visit_JoinedStr(self, node):
        # f"{dt.isoformat()}Z"
        parts = node.values
        for i, part in enumerate(parts):
            if isinstance(part, ast.FormattedValue) and \
                    _contains_call_attr(part.value, ("isoformat",)):
                if i + 1 < len(parts):
                    nxt = parts[i + 1]
                    if isinstance(nxt, ast.Constant) and \
                            isinstance(nxt.value, str) and \
                            nxt.value.startswith("Z"):
                        self.add(
                            node, "warning", "isoformat-manual-z",
                            "isoformat() with a hand-appended 'Z': "
                            "if the datetime is naive local time "
                            "the Z is a lie, and if it is aware "
                            "isoformat() already emitted an "
                            "offset, so the result parses "
                            "nowhere -- convert to UTC and "
                            "replace '+00:00' with 'Z'")
        self.generic_visit(node)


def scan_text(text, filename="<stdin>"):
    """Scan Python source *text* and return a list of Finding.

    A file that does not parse yields one ``syntax-error`` finding
    rather than an exception or a silent skip.
    """
    return _Scanner(text, filename).run()


def scan_file(path):
    """Read and scan one file. Raises OSError if unreadable."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return scan_text(raw.decode("utf-8", errors="replace"),
                     filename=path)


def _collect_paths(paths):
    """Expand directories to their *.py files, recursively."""
    files = []
    errors = []
    for path in paths:
        if path == "-":
            files.append(path)
        elif os.path.isdir(path):
            found = []
            for root, dirs, names in os.walk(path):
                dirs.sort()
                if "__pycache__" in dirs:
                    dirs.remove("__pycache__")
                for name in sorted(names):
                    if name.endswith(".py"):
                        found.append(os.path.join(root, name))
            if not found:
                errors.append("datetime-traps: no *.py files "
                              "under %s" % path)
            files.extend(found)
        elif os.path.isfile(path):
            files.append(path)
        else:
            errors.append(
                "datetime-traps: %s: no such file or directory"
                % path)
    return files, errors


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="datetime-traps",
        description="Scan Python for datetime mistakes that run "
                    "fine and quietly produce the wrong time: "
                    "naive utcnow()/now() stored as UTC, naive "
                    "vs aware comparisons, pytz replace(), "
                    "timedelta(days=30) months, DST day "
                    "arithmetic. Exit code: 0 clean (info "
                    "findings don't count), 1 findings, 2 usage "
                    "problems or unreadable files.")
    parser.add_argument("paths", nargs="*", metavar="PATH",
                        help="Python files to scan; a directory is "
                             "scanned recursively for *.py, and - "
                             "reads standard input")
    parser.add_argument("--format", choices=("text", "json"),
                        default="text", help="output format")
    parser.add_argument("--version", action="version",
                        version="datetime-traps " + __version__)
    args = parser.parse_args(argv)
    if not args.paths:
        parser.error("give at least one Python file, directory, "
                     "or - for stdin")

    files, errors = _collect_paths(args.paths)
    for message in errors:
        print(message, file=sys.stderr)
    unreadable = bool(errors)

    all_findings = []
    scanned = 0
    for path in files:
        try:
            if path == "-":
                found = scan_text(sys.stdin.read(),
                                  filename="<stdin>")
            else:
                found = scan_file(path)
        except OSError as exc:
            print("datetime-traps: %s: %s"
                  % (path, exc.strerror or exc), file=sys.stderr)
            unreadable = True
            continue
        scanned += 1
        all_findings.extend(found)

    counts = {"error": 0, "warning": 0, "info": 0}
    for finding in all_findings:
        counts[finding.severity] += 1

    if args.format == "json":
        print(json.dumps({
            "files": scanned,
            "findings": [f.as_dict() for f in all_findings],
            "summary": counts,
        }, indent=2))
    else:
        for finding in all_findings:
            print(finding)
        print("datetime-traps: %d file(s), %d error(s), %d "
              "warning(s), %d info"
              % (scanned, counts["error"], counts["warning"],
                 counts["info"]))

    if unreadable:
        return 2
    if counts["error"] or counts["warning"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

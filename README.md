# datetime-traps

The password-reset link was supposed to live for an hour. On the
developer's laptop it did. In production it expired the moment it
was issued -- or, on the other region's servers, stayed valid for
nine hours. Nothing had changed in the code: `expires_at` was
`datetime.now() + timedelta(hours=1)`, a naive local wall-clock
time, and the check compared it against `datetime.utcnow()`, a
naive UTC wall-clock time. Both values look like timestamps.
Neither one says where on Earth it was read, so subtracting them
quietly includes the server's UTC offset. Move the server, change
the bug.

That class of bug is what this tool is for. Python datetimes come
in two kinds, naive and aware, and the naive kind is where the
trouble lives: `datetime.utcnow()` is UTC with the label torn off
(and deprecated since 3.12), `datetime.now()` is whatever the
machine's clock says, `dt.replace(tzinfo=pytz.timezone(...))`
picks a historical offset from before standard time, and
`timedelta(days=30)` is not a month no matter what the variable is
called. Most of these never raise. They return a plausible time
that is wrong by an hour, a day, or a century, and the wrongness
surfaces when a job fires late or a token will not die.

datetime-traps parses Python source with the standard library
`ast` module and flags the shapes that produce those bugs,
explaining in plain English what actually happens and what to do
instead -- usually `datetime.now(timezone.utc)`, `ZoneInfo` for a
named city, `time.monotonic()` for deadlines, and real calendar
arithmetic for months and years. Point it at files, a directory,
or stdin. Standard-library Python 3.9+, no dependencies, and it
never imports or executes the code it scans.

It is a focused trap-finder, not a type checker or a linter. It
does not know your types; it knows names and literal shapes. A
variable called `created_at_utc` gets instant rules, a variable
called `wall_clock` mostly gets left alone, and
`datetime.now(timezone.utc)` is recognized as the fix and never
flagged.

It's not on PyPI. Install it from GitHub:

```bash
pip install git+https://github.com/Doooo4love/datetime-traps
datetime-traps scheduler.py
```

Or clone it and run from the checkout:

```bash
git clone https://github.com/Doooo4love/datetime-traps
cd datetime-traps
python3 -m datetime_traps scheduler.py
```

## What it looks like

There's a deliberately trap-laden scheduler in `examples/`.
Checking it (output trimmed) gives:

```console
$ datetime-traps examples/scheduler.py
examples/scheduler.py:17: warning naive-now-stored-as-utc: datetime.now() with no timezone assigned to 'created_at_utc': now() returns the machine's local wall clock as a naive datetime, so the stored value is local time wearing a UTC/instant label -- on a server in another region it is hours off, and nothing in the value says so -- use datetime.now(timezone.utc)
...
examples/scheduler.py:22: warning fromtimestamp-milliseconds: fromtimestamp() takes seconds, but this argument looks like milliseconds: a millisecond epoch read as seconds lands tens of thousands of years in the future (or overflows) -- divide by 1000 first, and name the unit in the variable
...
examples/scheduler.py:27: warning pytz-replace-tzinfo: replace(tzinfo=<pytz timezone>) does not do what it looks like: pytz timezones carry historical offsets, and replace() picks the first one (for America/New_York that is LMT, UTC-04:56), so the instant is off by minutes to an hour -- use tz.localize(naive_dt) instead, or move to ZoneInfo where replace() is correct
...
examples/scheduler.py:37: error datetime-date-compare: comparing a datetime with a plain date: ordering raises TypeError and == is always False, even at midnight on the same day -- compare dt.date() with the date, or combine the date into an aware datetime first
...
examples/scheduler.py:49: warning isoformat-manual-z: isoformat() + 'Z' appends the UTC designator by hand: if the datetime is naive local time, the Z is a lie; if it is aware, isoformat() already emitted '+00:00' and the result ('...+00:00Z') parses nowhere -- convert to UTC, then replace '+00:00' with 'Z', or emit the offset as-is
...
examples/scheduler.py:65: warning timegm-local-tuple: calendar.timegm() reads its tuple as UTC, but time.localtime() produced local wall time: the epoch comes out shifted by the machine's UTC offset -- use time.mktime() for a local tuple, or take a gmtime() tuple
datetime-traps: 1 file(s), 3 error(s), 25 warning(s), 9 info
```

## Usage

```bash
datetime-traps scheduler.py            # one file
datetime-traps src/                    # a directory, scanned recursively
cat scheduler.py | datetime-traps -    # stdin
datetime-traps --format json src/      # machine-readable findings
```

Findings print as `file:line: severity rule-id: explanation`,
followed by a one-line summary. Exit codes: 0 if everything is
clean (info findings don't count), 1 if any warning or error
trap was found, 2 for usage problems and unreadable files. That
makes it easy to drop into CI or a pre-commit hook for a codebase
that stores timestamps. A file that does not parse is reported
as a `syntax-error` finding rather than silently skipped.

## What it checks

| Rule | Severity | What it catches |
| --- | --- | --- |
| `syntax-error` | error | The file does not parse, so nothing in it was scanned; reported instead of skipped |
| `naive-aware-compare` | error | Comparing a tracked naive datetime with an aware one: ordering raises TypeError, `==` quietly returns False |
| `naive-aware-subtract` | error | Subtracting naive and aware datetimes, which raises TypeError -- or is off by the UTC offset where one side was quietly made naive |
| `datetime-date-compare` | error | Comparing a datetime with a plain `date`: ordering raises, `==` is always False even at midnight |
| `utcnow-naive` | warning | `datetime.utcnow()`: UTC wall time with no tzinfo (deprecated since 3.12); `.timestamp()` reads it as local |
| `utcfromtimestamp-naive` | warning | `datetime.utcfromtimestamp()`: same torn-off label, deprecated since 3.12 |
| `naive-now-stored-as-utc` | warning | `datetime.now()` with no tz assigned to a `*_utc` / `*_at` name or keyword: local time wearing an instant's label |
| `naive-datetime-utc-name` | warning | `datetime(...)` with no `tzinfo` assigned to a `*_utc` name |
| `naive-timestamp` | warning | `.timestamp()` on a tracked naive datetime, which assumes local wall time |
| `fromtimestamp-no-tz` | warning | `datetime.fromtimestamp(ts)` with no tz: local wall clock, timezone dropped |
| `fromtimestamp-milliseconds` | warning | `fromtimestamp()` fed a `*_ms` value or a millisecond-sized literal; it takes seconds |
| `pytz-replace-tzinfo` | warning | `replace(tzinfo=<pytz timezone>)`, which picks a historical LMT offset; `tz.localize()` is the pytz way |
| `pytz-arithmetic-no-normalize` | warning | `+/- timedelta` on a pytz-localized datetime without `tz.normalize()`, leaving a stale offset across DST |
| `tzinfo-stripped` | warning | `replace(tzinfo=None)` on a tracked aware datetime: numbers stay, meaning goes |
| `fixed-offset-timezone` | warning | `timezone(timedelta(hours=-5))` standing in for a named city; no DST rules, wrong half the year. `ZoneInfo` carries the transitions |
| `naive-min-max-compare` | warning | `datetime.min` / `datetime.max` (naive) used as a sentinel against an aware datetime |
| `timedelta-month-approx` | warning | `timedelta(days=30/31)` in an expiry/renewal/subscription name or keyword: months are 28-31 days |
| `timedelta-year-approx` | warning | `timedelta(days=365/366)` in an annual/expiry name: leap years drift anniversaries |
| `leap-day-replace-year` | warning | `replace(year=dt.year + 1)`: February 29 has no counterpart most years and raises ValueError |
| `month-replace-overflow` | warning | `replace(month=dt.month + 1)`: month 13 in December, and Jan 31 has no February counterpart |
| `strptime-two-digit-year` | warning | `%y` in a strptime format: the 69/68 pivot lands years a century away from intent |
| `strptime-literal-z` | warning | A strptime format ending in a literal `Z`: matched, then thrown away, leaving a naive UTC value |
| `fromisoformat-z` | warning | `fromisoformat('...Z')`: raises ValueError before Python 3.11 |
| `isoformat-manual-z` | warning | `isoformat() + 'Z'` (or the f-string form): a lie on naive values, unparseable on aware ones |
| `strftime-percent-s` | warning | `%s` in a strftime format: a glibc extension, absent on Windows |
| `mktime-utc-tuple` | warning | `time.mktime()` (reads local) fed a UTC tuple from `gmtime()` / `utcnow()` / a `*_utc` name; `calendar.timegm()` is the UTC one |
| `timegm-local-tuple` | warning | `calendar.timegm()` (reads UTC) fed `time.localtime()` |
| `deadline-wall-clock` | warning | A deadline/timeout computed from, or checked against, `datetime.now()` / `time.time()` instead of `time.monotonic()` |
| `naive-now-local` | info | Bare `datetime.now()`: fine for display, wrong once stored or compared across regions |
| `date-today-local-tz` | info | `date.today()` flips at the machine's local midnight, not your users' |
| `dst-day-arithmetic` | info | `aware_dt + timedelta(days=1)`: 24-hour periods, so wall time shifts an hour across DST |
| `astimezone-no-arg` | info | `astimezone()` with no argument converts to whatever the machine's local zone is |
| `combine-no-tz` | info | `datetime.combine(d, t)` with no `tzinfo` builds a naive datetime |
| `week-number-format` | info | `%U` / `%W` week numbers, or ISO `%V` without its week-year `%G` |

## What it is not

It is not a linter, a type checker, or a proof that your time
handling is right. It will not tell you whether your business
rule for a February 29 anniversary is February 28 or March 1,
whether a daily job should follow wall time or elapsed time
across DST, or which timezone your users think "today" means.
It finds the places where the code quietly disagrees with the
time everyone thinks they wrote, and explains the disagreement.

## Limitations

Honest ones, so you know where the edges are:

- It has no types. Naive/aware/date tracking is file-wide and
  crude: a name assigned `datetime.now()` anywhere counts as
  naive, with no scopes or branch analysis. Reusing one name for
  a naive and later an aware value can produce a finding you
  have to dismiss by eye, and values that arrive as function
  parameters are unknown unless a name gives them away.
- Name-based rules key off names (`*_utc`, `*_at`, `expiry`,
  `deadline`, ...), so a naive instant stored in a variable
  called `x` slips past them -- though the bare-`now()` info
  finding still fires -- and a deliberately naive `created_at`
  in a single-region wall-clock system will draw a warning it
  may not deserve. The finding is a prompt, not a verdict.
- Format-string rules only see string literals. A format built
  at runtime, or read from config, is invisible.
- `fromisoformat()` awareness depends on the string being
  parsed, so its result is tracked as a datetime of unknown
  awareness and comparisons against it are not judged.
- It reads one file at a time and does not follow imports, so a
  naive datetime manufactured three modules away is invisible
  unless the receiving name says `*_utc` or `*_at`.
- Only `*.py` files are picked up when scanning a directory.
  Notebooks and code embedded in strings have to be extracted
  first -- or piped in through stdin.

## Contributing

Issues and pull requests are welcome. A new rule needs a positive
and a negative test, a stable rule id, and a message that
explains the actual behavior -- what the stored value means, what
the comparison or conversion really does -- plus the fix. Rules
that would fire on ordinary aware-datetime code
(`datetime.now(timezone.utc)`, `ZoneInfo`, `astimezone(tz)`) will
be asked to narrow themselves by name or shape first; keeping
false positives low is the whole point.

## Development

```bash
python3 -m unittest discover -s tests -v
```

MIT licensed.

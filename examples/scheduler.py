"""A scheduler that looks fine and fires at the wrong hour.

Every line here runs. Several of them quietly produce a time
that is not the time written in the source. This is the file
datetime-traps is pointed at in the README; it is deliberately
trap-laden, not code to copy.
"""

import calendar
import time
from datetime import date, datetime, timedelta, timezone

import pytz


def schedule(job, starts_at):
    created_at_utc = datetime.now()
    stamped = datetime.utcnow()
    legacy = datetime.utcfromtimestamp(job["epoch"])
    local = datetime.fromtimestamp(job["epoch"])
    epoch = stamped.timestamp()
    millis = datetime.fromtimestamp(job["created_ms"], tz=timezone.utc)
    wall = datetime.now()
    epoch_utc = datetime(1970, 1, 1)

    ny = pytz.timezone("America/New_York")
    wrong_offset = starts_at.replace(tzinfo=ny)
    localized = ny.localize(starts_at)
    shifted = localized + timedelta(days=1)

    aware_now = datetime.now(timezone.utc)
    if created_at_utc < aware_now:
        print("this comparison raises TypeError")
    age = aware_now - stamped
    if aware_now > datetime.min:
        print("so does this sentinel")
    if aware_now == date.today():
        print("never printed, and ordering would raise")

    renewal = aware_now + timedelta(days=30)
    subscription_month = timedelta(days=30)
    annual_expiry = timedelta(days=365)
    tomorrow_same_wall = aware_now + timedelta(days=1)

    parsed = datetime.strptime("03/04/69", "%m/%d/%y")
    zulu = datetime.strptime("2026-12-20T09:00:00Z",
                             "%Y-%m-%dT%H:%M:%SZ")
    iso = datetime.fromisoformat("2026-12-20T09:00:00Z")
    label = aware_now.isoformat() + "Z"
    epoch_text = aware_now.strftime("%s")
    week = aware_now.strftime("%Y week %U")

    anniversary = starts_at.replace(year=starts_at.year + 1)
    next_month = starts_at.replace(month=starts_at.month + 1)
    eastern = timezone(timedelta(hours=-5))
    stripped = aware_now.replace(tzinfo=None)
    combined = datetime.combine(date.today(), starts_at.time())
    here = aware_now.astimezone()

    deadline = time.time() + 30
    while time.time() < deadline:
        break
    utc_tuple = time.gmtime()
    wrong_epoch = time.mktime(utc_tuple)
    also_wrong = calendar.timegm(time.localtime())
    return locals()

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The notification Lambda's copy of the runtime scheduler's rules.

The ``schedule`` op checks a request again on the Lambda side with
``socialagent.scheduler.rules``, a copy of the rules in
``packages/socialagent-runtime/scheduler.py`` (the two layers never import each
other). Each rule here runs on one corpus against the runtime's, so the copies
cannot drift: a schedule the runtime accepts and the Lambda refuses, or the
reverse, fails here first.
"""

from __future__ import annotations

import importlib.util
import sys
import zoneinfo
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

from socialagent.constants import AGENT_TURN_OPERATIONS
from socialagent.scheduler import rules

_AGENT_PATH = str(Path(__file__).parent.parent / "packages" / "socialagent-runtime")
if _AGENT_PATH not in sys.path:
    sys.path.insert(0, _AGENT_PATH)

import scheduler as rt_sched  # noqa: E402

PREFIX = "dev-bot"
DIGITS = "525555550100"
OTHER = "15555550100"

CRONS = [
    "0 9 * * ? *",
    "0 9 ? * MON *",
    "*/15 * * * ? *",
    "*/14 * * * ? *",
    "*/1 * * * ? *",
    "*/1,*/15 * * * ? *",
    "0/5 * * * ? *",
    "0/15 * * * ? *",
    "0,30 * * * ? *",
    "0,14 * * * ? *",
    "*/59 * * * ? *",
    "5-10 * * * ? *",
    "10-20/15 * * * ? *",
    "0 9 * * ?",
    "0 9 * * ? * *",
    "0 9 * * ? *;",
    "x 9 * * ? *",
    "60 9 * * ? *",
    "  0 9 * * ? *  ",
]

AT_STAMPS = [
    "2026-12-01T09:00:00",
    "2026-12-01T09:00",
    "2026-12-01 09:00:00",
    "2026-12-01T09:00:00Z",
    "2026-12-01T09:00:00+00:00",
    "tomorrow",
    "",
]

TIMEZONES = [
    "UTC",
    "America/Mexico_City",
    "America/Argentina/Buenos_Aires",
    "Etc/GMT+6",
    "Mars/Olympus",
    "leapseconds",
    "../etc/passwd",
    "America/Mexico City",
    "A" * 51,
    "",
    None,
    5,
]

OPERATIONS = [
    "reminder",
    "invoke_agent",
    "send_text",
    "Reminder",
    "15551234567",
    "re-minder",
    "_reminder",
    "a" * 32,
    "a" * 33,
    "",
    None,
]

SCHEDULE_IDS = [
    f"{DIGITS}-reminder-abcd1234",
    f"Reminder-{DIGITS}",
    f"{PREFIX}-{DIGITS}-x",
    PREFIX,
    f"{PREFIX}ious-{DIGITS}",
    f"daily_checkin {DIGITS}",
    f"{DIGITS}.MixedCase",
    # Over EventBridge's 64 characters, so shortened (#248): both owner shapes,
    # a label of several fields, one already inside the prefix, and no owner.
    f"{DIGITS}-invoke_agent-" + "o" * 60,
    "reminder" * 8 + f"-{DIGITS}",
    "daily-checkin-" + "z" * 50 + f"-{DIGITS}",
    f"{PREFIX}-{DIGITS}-" + "x" * 70,
    "order-" + "z" * 70,
]

# At least the longest prefix a stack has: the longest environment and a
# project name of 35 characters, which infra-terraform/variables.tf never
# exceeds.
LONGEST_PREFIX = "prod-" + "p" * 35

OWNER_NAMES = [
    f"{PREFIX}-{DIGITS}-reminder-abcd1234",
    f"{PREFIX}-reminder-{DIGITS}",
    f"{PREFIX}-daily-checkin-{DIGITS}",
    f"{PREFIX}-order-{DIGITS}-followup",
    f"{PREFIX}-{DIGITS}-{OTHER}-x",
    f"{PREFIX}-reminder2-{DIGITS}",
    f"{PREFIX}-{DIGITS}",
    f"other-{DIGITS}-x",
    f"{PREFIX}ious-{DIGITS}-x",
    f"{DIGITS}-x",
    "",
]


class _Config:
    """The runtime config fields the runtime's rules read."""

    is_dev_mode = False
    scheduler_prefix = PREFIX
    has_scheduler_lambda = True


@pytest.fixture(autouse=True)
def runtime_config(monkeypatch):
    monkeypatch.setattr(rt_sched, "config", _Config())


def _outcome(fn, *args):
    """What a rule returns, or that it refused, so two rules compare whole."""
    try:
        return ("ok", fn(*args))
    except ValueError:
        return ("refused", None)


@pytest.mark.parametrize("inner", CRONS)
def test_cron_inner_agrees(inner):
    assert _outcome(rules.validate_cron_inner, inner) == _outcome(
        rt_sched._validate_cron_inner, inner
    )


@pytest.mark.parametrize("inner", CRONS)
def test_cron_expression_agrees(inner):
    runtime = _outcome(lambda c: rt_sched._resolve_expression(0, None, c)[0], inner)
    assert _outcome(rules.validate_expression, f"cron({inner})") == runtime


@pytest.mark.parametrize("minute", ["*/1,*/15", "0/5", "*/59", "*/15", "0,30", "7"])
def test_minute_field_agrees(minute):
    assert rules._minute_field_ok(minute) == rt_sched._minute_field_ok(minute)


@pytest.mark.parametrize("term", ["*", "0/5", "5-10", "10-20/3", "x", "1/0", "70"])
def test_minute_term_agrees(term):
    assert rules._minute_term_firings(term) == rt_sched._minute_term_firings(term)


def test_the_cron_floor_is_the_runtimes():
    assert rules.MIN_CRON_INTERVAL_MINUTES == rt_sched.MIN_CRON_INTERVAL_MINUTES


@pytest.mark.parametrize("stamp", AT_STAMPS)
def test_at_inner_agrees(stamp):
    assert _outcome(rules.validate_at_inner, stamp) == _outcome(
        rt_sched._validate_at_inner, stamp
    )


@pytest.mark.parametrize("stamp", AT_STAMPS)
def test_at_expression_is_refused_where_the_runtime_refuses(stamp):
    runtime = _outcome(rt_sched._validate_at_inner, stamp)
    expected = ("ok", f"at({runtime[1]})") if runtime[0] == "ok" else runtime
    assert _outcome(rules.validate_expression, f"at({stamp})") == expected


@pytest.mark.parametrize(
    "expression",
    [
        "rate(1 minute)",
        "rate(15 minutes)",
        "0 9 * * ? *",
        "2026-12-01T09:00:00",
        "cron(0 9 * * ? *",
        "at(2026-12-01T09:00:00",
        "cron(0 9 * * ? *) ",
        " cron(0 9 * * ? *)",
        "CRON(0 9 * * ? *)",
        "",
        None,
        ["cron(0 9 * * ? *)"],
    ],
)
def test_only_exact_cron_and_at_forms_pass(expression):
    with pytest.raises(ValueError):
        rules.validate_expression(expression)


@pytest.mark.parametrize("name", TIMEZONES)
def test_timezone_agrees(name):
    assert _outcome(rules.validate_timezone, name) == _outcome(
        rt_sched._validate_timezone, name
    )


@pytest.mark.parametrize("operation", OPERATIONS)
def test_operation_agrees(operation):
    assert _outcome(rules.validate_operation, operation) == _outcome(
        rt_sched._validate_operation, operation
    )


@pytest.mark.parametrize("schedule_id", SCHEDULE_IDS)
def test_schedule_name_is_the_runtimes(schedule_id):
    # The runtime's name keeps the id's case and adds no second prefix; the
    # handler-side eventbridge._schedule_name lowercases, and would name a
    # different schedule than the one the runtime counts and lists.
    assert rules.schedule_name(PREFIX, schedule_id) == rt_sched._schedule_name(
        schedule_id
    )


def test_schedule_name_without_a_prefix_is_the_runtimes(monkeypatch):
    monkeypatch.setattr(_Config, "scheduler_prefix", "")
    for schedule_id in SCHEDULE_IDS:
        assert rules.schedule_name("", schedule_id) == rt_sched._schedule_name(
            schedule_id
        )


@pytest.mark.parametrize("schedule_id", SCHEDULE_IDS)
def test_schedule_name_at_the_longest_prefix_is_the_runtimes(monkeypatch, schedule_id):
    monkeypatch.setattr(_Config, "scheduler_prefix", LONGEST_PREFIX)
    name = rules.schedule_name(LONGEST_PREFIX, schedule_id)
    assert name == rt_sched._schedule_name(schedule_id)
    assert len(name) <= 64


@pytest.mark.parametrize(
    "schedule_id",
    [f"{DIGITS}-reminder", "9" * 60 + "-reminder", "reminder-" + "9" * 60],
)
def test_a_name_that_cannot_keep_its_owner_is_refused_on_both_sides(
    monkeypatch, schedule_id
):
    # A prefix of 50 leaves no room for the owner's digits once cut to 64.
    prefix = "p" * 50
    monkeypatch.setattr(_Config, "scheduler_prefix", prefix)
    assert _outcome(rules.schedule_name, prefix, schedule_id) == ("refused", None)
    assert _outcome(rt_sched._schedule_name, schedule_id) == ("refused", None)


@pytest.mark.parametrize("name", OWNER_NAMES)
def test_owner_agrees(name):
    assert rules.schedule_owner(name, PREFIX) == rt_sched._schedule_owner(name, PREFIX)


@pytest.mark.parametrize("name", OWNER_NAMES)
@pytest.mark.parametrize("phone", [f"+{DIGITS}", f"+{OTHER}", "+5550100", "", "+"])
def test_owns_agrees(name, phone):
    assert rules.owns(name, phone, PREFIX) == rt_sched._owns_schedule(
        name, phone, PREFIX
    )


def test_owns_reads_the_legacy_mexican_mobile_prefix_as_the_same_phone():
    # WhatsApp can deliver +521… for the number the grant holds as +52…; the
    # name made from either must belong to both.
    legacy = "5215555550100"
    assert rules.owns(f"{PREFIX}-{legacy}-x", f"+{DIGITS}", PREFIX)
    assert rules.owns(f"{PREFIX}-{DIGITS}-x", f"+{legacy}", PREFIX)
    assert rules.owns(f"{PREFIX}-reminder-{legacy}", f"+{DIGITS}", PREFIX)
    assert not rules.owns(f"{PREFIX}-{legacy}-x", f"+{OTHER}", PREFIX)


# ── The notice an agent turn needs (Lambda only) ──────────────────────────────

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
MEXICO_CITY = "America/Mexico_City"  # UTC-6 all year
DHAKA = "Asia/Dhaka"  # UTC+6 all year
KIRITIMATI = "Pacific/Kiritimati"  # UTC+14 all year, the largest offset
NEW_YORK = "America/New_York"


def _stamp(instant: datetime, zone: str | None = None) -> str:
    """``at()`` for ``instant``, written as the wall clock in ``zone``."""
    if zone:
        instant = instant.astimezone(ZoneInfo(zone))
    return f"at({instant.strftime('%Y-%m-%dT%H:%M:%S')})"


def _notice(operation, expression, zone=None, now=NOW):
    return _outcome(lambda: rules.check_notice(operation, expression, zone, now=now))


def test_invoke_agent_is_the_agent_turn_operation():
    assert AGENT_TURN_OPERATIONS == frozenset({"invoke_agent"})


@pytest.mark.parametrize("operation", ["reminder", "visit_reminder", "send_text"])
def test_an_operation_that_starts_no_turn_keeps_any_delay(operation):
    soon = _stamp(NOW + timedelta(minutes=1))
    assert _notice(operation, soon) == ("ok", None)
    assert _notice(operation, soon, MEXICO_CITY) == ("ok", None)
    assert _notice(operation, "cron(0 9 * * ? *)") == ("ok", None)


@pytest.mark.parametrize("zone", [None, MEXICO_CITY])
def test_an_agent_turn_cron_starts_15_minutes_out(zone):
    assert _notice("invoke_agent", "cron(0 9 * * ? *)", zone) == (
        "ok",
        NOW + timedelta(minutes=15),
    )


@pytest.mark.parametrize(
    ("ahead", "outcome"),
    [
        (timedelta(minutes=15), "ok"),
        # The allowance: a request up to a minute in transit still passes.
        (timedelta(minutes=14), "ok"),
        (timedelta(minutes=13, seconds=59), "refused"),
        (timedelta(0), "refused"),
        (timedelta(days=-1), "refused"),
    ],
    ids=["15m", "14m", "13m59s", "now", "yesterday"],
)
def test_an_agent_turn_one_shot_in_utc_needs_the_notice(ahead, outcome):
    assert _notice("invoke_agent", _stamp(NOW + ahead))[0] == outcome


def test_a_one_shot_is_read_in_its_zone():
    # 06:20 local is 20 minutes away in Mexico City; read as UTC it would be
    # 5h40m in the past and refused.
    local_20 = _stamp(NOW + timedelta(minutes=20), MEXICO_CITY)
    assert _notice("invoke_agent", local_20, MEXICO_CITY) == ("ok", None)
    local_10 = _stamp(NOW + timedelta(minutes=10), MEXICO_CITY)
    assert _notice("invoke_agent", local_10, MEXICO_CITY)[0] == "refused"
    # East of UTC a zone reads a stamp sooner: 12:20 is 20 minutes away in
    # UTC and 5h40m in the past in Dhaka.
    utc_20 = _stamp(NOW + timedelta(minutes=20))
    assert _notice("invoke_agent", utc_20)[0] == "ok"
    assert _notice("invoke_agent", utc_20, DHAKA)[0] == "refused"


def test_a_naive_time_in_the_largest_offset_is_not_read_as_utc():
    """Read as UTC, a stamp 13h50m ahead would pass; in Kiritimati it is 10
    minutes in the past."""
    stamp = _stamp(NOW + timedelta(hours=13, minutes=50))
    assert _notice("invoke_agent", stamp)[0] == "ok"
    assert _notice("invoke_agent", stamp, KIRITIMATI)[0] == "refused"


def test_a_time_in_a_spring_forward_gap_takes_the_offset_before_it():
    # 02:30 on 2027-03-14 does not exist in New York; fold=0 reads it at
    # EST, 07:30Z, as java.time moves it to 03:30 EDT.
    gap = "at(2027-03-14T02:30:00)"
    at_0716 = datetime(2027, 3, 14, 7, 16, tzinfo=UTC)
    at_0717 = datetime(2027, 3, 14, 7, 17, tzinfo=UTC)
    assert _notice("invoke_agent", gap, NEW_YORK, at_0716) == ("ok", None)
    assert _notice("invoke_agent", gap, NEW_YORK, at_0717)[0] == "refused"


def test_a_repeated_local_time_is_its_first_occurrence():
    # 01:30 on 2026-11-01 happens twice in New York: 05:30Z (EDT), then 06:30Z
    # (EST). The first is 13 minutes after 05:17Z and is refused; the second,
    # 73 minutes away, would pass. Reading the earlier is never looser than
    # what EventBridge runs.
    fold = "at(2026-11-01T01:30:00)"
    at_0517 = datetime(2026, 11, 1, 5, 17, tzinfo=UTC)
    assert _notice("invoke_agent", fold, NEW_YORK, at_0517)[0] == "refused"


def test_a_zone_that_cannot_be_read_is_refused(monkeypatch):
    """Without the zone the time could be up to 14 hours sooner than a UTC
    reading, so an agent turn fails closed; other operations need no zone."""

    def unreadable(name):
        raise ZoneInfoNotFoundError(name)

    monkeypatch.setattr(rules, "ZoneInfo", unreadable)
    far = _stamp(NOW + timedelta(days=2), MEXICO_CITY)
    assert _notice("invoke_agent", far, MEXICO_CITY)[0] == "refused"
    assert _notice("reminder", far, MEXICO_CITY) == ("ok", None)
    # A UTC one-shot needs no zone file.
    assert _notice("invoke_agent", _stamp(NOW + timedelta(days=2))) == ("ok", None)


@pytest.mark.parametrize(
    ("stamp", "zone"),
    [("2026-02-30T09:00:00", None), ("9999-12-31T23:00:00", MEXICO_CITY)],
    ids=["no-such-date", "year-9999-west-of-utc"],
)
def test_a_time_with_no_instant_is_refused(stamp, zone):
    assert _notice("invoke_agent", f"at({stamp})", zone)[0] == "refused"


def test_zones_read_from_tzdata_without_system_zone_files():
    """A Lambda image may ship no zone files; the SDK depends on tzdata, which
    zoneinfo falls back to."""
    assert importlib.util.find_spec("tzdata") is not None
    local_20 = _stamp(NOW + timedelta(minutes=20), MEXICO_CITY)
    try:
        zoneinfo.reset_tzpath(to=[])
        ZoneInfo.clear_cache()
        assert _notice("invoke_agent", local_20, MEXICO_CITY) == ("ok", None)
        assert rules.validate_timezone(MEXICO_CITY) == MEXICO_CITY
    finally:
        zoneinfo.reset_tzpath()
        ZoneInfo.clear_cache()

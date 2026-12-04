# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
The agent runtime scheduler's rules, for the notification Lambda's ``schedule`` op.

The agent runtime asks the notification Lambda for a schedule instead of
creating one, and the Lambda checks the request again here before it creates
anything: the runtime's own checks run in a process a prompt reaches. This is a
copy of the rules in ``packages/socialagent-runtime/scheduler.py``, because the
two layers never import each other; ``tests/test_schedule_rules.py`` runs both
on one corpus so the copies cannot drift.

Three rules differ on purpose. :func:`validate_expression` takes only the exact
``cron(...)`` and ``at(...)`` forms the runtime sends, never ``rate(...)``.
:func:`owns` compares normalized phones, so a name made from ``+521…`` and a
grant for ``+52…`` agree. :func:`check_notice` has no runtime twin: the notice
an agent turn needs is the Lambda's alone, because it needs the operation and
the clock, and the runtime leaves the one-shot notice to the blueprint's
``schedule_task``.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from socialagent.constants import AGENT_TURN_OPERATIONS
from socialagent.utils.phone import normalize_phone

# EventBridge Scheduler cron has exactly 6 fields of digits, month and day
# names and the cron symbols; AWS evaluates the rest.
_CRON_FIELD = r"[0-9A-Za-z*?,/#\-LW]+"
_CRON_RE = re.compile(r"^" + r"\s+".join([_CRON_FIELD] * 6) + r"$")
# at(): naive ISO-8601 "YYYY-MM-DDTHH:MM:SS", read in UTC or the schedule's zone.
_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

# A recurring schedule fires no more often than once per this many minutes, so
# a schedule cannot fan out paid work or messages every minute.
MIN_CRON_INTERVAL_MINUTES = 15

# How much of an agent turn's notice a one-shot may lose on its way here. The
# blueprint's schedule_task measures its 15 minutes with its own clock before
# scheduler.schedule runs, _at_expression then drops the microseconds, and the
# request waits on the runtime's _CAP_LOCK behind the turn's parallel tool
# calls, on the runtime's count, on the invoke and a cold start, and on the KMS
# grant check. With the allowance a delay_minutes=15 that spent up to 59 s in
# transit still passes; EventBridge fires an at() within its minute either way.
NOTICE_ALLOWANCE = timedelta(seconds=60)


def _minute_term_firings(term: str) -> set[int] | None:
    """Minutes 0-59 that one comma-free minute term fires at, or None if invalid.

    Handles ``*``, a fixed minute, ``a-b`` ranges, and any of those with a
    ``/step`` suffix. A fixed minute with a step is EventBridge's start/step
    form: ``0/5`` fires at :00, :05, ... :55, not only at :00.
    """
    if "/" in term:
        base, _, step_text = term.rpartition("/")
        if not step_text.isdigit():
            return None
        step = int(step_text)
        if step < 1:
            return None
    else:
        base, step = term, 1

    if base == "*":
        low, high = 0, 59
    elif "-" in base:
        low_text, _, high_text = base.partition("-")
        if not (low_text.isdigit() and high_text.isdigit()):
            return None
        low, high = int(low_text), int(high_text)
        if not 0 <= low <= high <= 59:
            return None
    elif base.isdigit():
        low = int(base)
        high = 59 if "/" in term else low
        if not 0 <= low <= 59:
            return None
    else:
        return None

    return set(range(low, high + 1, step))


def _minute_field_ok(minute: str) -> bool:
    """True if the cron minute field fires no more often than every
    ``MIN_CRON_INTERVAL_MINUTES``.

    Decided by the minutes the field fires at, not its syntax, so a mixture
    such as ``*/1,*/15`` is caught; the wrap into the next hour counts, so
    ``*/59`` (``:00`` and ``:59``) is refused.
    """
    firings: set[int] = set()
    for term in minute.strip().split(","):
        term_firings = _minute_term_firings(term.strip())
        if term_firings is None:
            return False
        firings |= term_firings

    if not firings:
        return False
    if len(firings) == 1:
        return True

    values = sorted(firings)
    gaps = [b - a for a, b in zip(values, values[1:])]
    gaps.append((values[0] + 60) - values[-1])
    return min(gaps) >= MIN_CRON_INTERVAL_MINUTES


def validate_cron_inner(inner: str) -> str:
    """The text inside ``cron(...)`` when it has 6 fields and respects the
    minimum interval, else ``ValueError``."""
    inner = inner.strip()
    if not _CRON_RE.match(inner):
        raise ValueError(
            f"invalid cron expression: {inner!r} (expected 6 space-separated fields)"
        )
    minute = inner.split()[0]
    if not _minute_field_ok(minute):
        raise ValueError(
            f"recurring schedule too frequent: minute field {minute!r} fires more "
            f"often than every {MIN_CRON_INTERVAL_MINUTES} minutes"
        )
    return inner


def validate_at_inner(inner: str) -> str:
    """The text inside ``at(...)`` when it is a naive ISO-8601 time, else ``ValueError``."""
    if not _AT_RE.match(inner.strip()):
        raise ValueError(
            f"invalid at() timestamp: {inner!r} (expected YYYY-MM-DDTHH:MM:SS)"
        )
    return inner.strip()


def validate_expression(expression: object) -> str:
    """``expression`` when it is exactly ``cron(<inner>)`` or ``at(<inner>)``
    with a valid inner part, written back without the inner's outer spaces.

    Anything else, ``rate(...)`` included, is ``ValueError``: the runtime
    resolves every delay, time and cron to one of these two forms.
    """
    if isinstance(expression, str) and expression.endswith(")"):
        if expression.startswith("cron("):
            return f"cron({validate_cron_inner(expression[len('cron(') : -1])})"
        if expression.startswith("at("):
            return f"at({validate_at_inner(expression[len('at(') : -1])})"
    raise ValueError(
        f"invalid schedule expression: {expression!r} (expected cron(...) or at(...))"
    )


def check_notice(
    operation: str, expression: str, timezone: str | None, *, now: datetime
) -> datetime | None:
    """The ``StartDate`` a schedule of ``operation`` needs, or ``None``.

    A schedule of an operation in ``AGENT_TURN_OPERATIONS`` starts an agent
    turn, so it gets ``MIN_CRON_INTERVAL_MINUTES`` of notice from ``now``, as
    a cron gets that spacing. For a recurring one this returns the
    ``StartDate``, the instant before which it does not fire. A one-shot that
    gives enough notice, and any other operation, get ``None``. A one-shot due
    in under ``MIN_CRON_INTERVAL_MINUTES`` less ``NOTICE_ALLOWANCE``, or one
    whose time cannot be read, is ``ValueError``.

    ``expression`` is what :func:`validate_expression` returned, ``timezone``
    has passed :func:`validate_timezone` or is ``None``, and ``now`` is an aware
    UTC time. A naive ``at()`` is read as EventBridge reads it: in UTC without a
    zone (the runtime sends an aware ``at`` that way), otherwise in the zone
    with ``fold=0``, as the blueprint's ``_task_too_soon`` reads it. So a
    repeated local time is its first occurrence, which is stricter than the
    second EventBridge runs, and a time in a spring-forward gap takes the offset
    before the change, as java.time does. A zone that cannot be read is
    refused: read as UTC, a naive time in Pacific/Kiritimati would be 14 hours
    off.
    """
    if operation not in AGENT_TURN_OPERATIONS:
        return None
    notice = timedelta(minutes=MIN_CRON_INTERVAL_MINUTES)
    if expression.startswith("cron("):
        return now + notice
    stamp = expression[len("at(") : -1]
    try:
        naive = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S")
        zone = ZoneInfo(timezone) if timezone else UTC
        # Inside the try: year 9999 west of UTC has no UTC instant.
        fires = naive.replace(tzinfo=zone).astimezone(UTC)
    except (ValueError, ZoneInfoNotFoundError, OSError, OverflowError) as exc:
        raise ValueError(f"cannot tell when {expression!r} fires") from exc
    if fires - now < notice - NOTICE_ALLOWANCE:
        raise ValueError(
            f"an agent turn needs {MIN_CRON_INTERVAL_MINUTES} minutes' notice"
        )
    return None


# An IANA time zone name, as ScheduleExpressionTimezone takes it, checked for
# shape before zoneinfo reads it from disk.
_TIMEZONE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,2}$")
_TIMEZONE_MAX_LEN = 50  # EventBridge Scheduler's limit


def _have_tz_database() -> bool:
    try:
        ZoneInfo("UTC")
    except ZoneInfoNotFoundError:
        return False
    return True


def validate_timezone(name: object) -> str:
    """``name`` if it is an IANA time zone, else ``ValueError``.

    Without a tz database the shape check stands alone and EventBridge refuses
    an unknown zone.
    """
    expected = "expected an IANA time zone such as 'America/Mexico_City'"
    if (
        not isinstance(name, str)
        or len(name) > _TIMEZONE_MAX_LEN
        or not _TIMEZONE_RE.fullmatch(name)
    ):
        raise ValueError(f"invalid time zone: {name!r} ({expected})")
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if _have_tz_database():
            raise ValueError(f"unknown time zone: {name!r} ({expected})") from None
    except (ValueError, OSError):
        # A file under the tz database that is not a zone, e.g. "leapseconds".
        raise ValueError(f"unknown time zone: {name!r} ({expected})") from None
    return name


# The operation becomes part of an auto-generated name
# (``{digits}-{operation}-{hash}``), whose owner is read back out of it, so it
# must not carry digits or hyphens.
_OPERATION_RE = re.compile(r"^[a-z][a-z_]{0,31}$")


def validate_operation(operation: object) -> str:
    """``operation`` if it is a safe name part, else ``ValueError``."""
    if not isinstance(operation, str) or not _OPERATION_RE.fullmatch(operation):
        raise ValueError(
            f"invalid operation: {operation!r} (expected lowercase letters and "
            "underscores, starting with a letter, at most 32 characters)"
        )
    return operation


def schedule_name(prefix: str, schedule_id: str) -> str:
    """The EventBridge name the runtime gives ``schedule_id``.

    Case is kept and an id already inside ``{prefix}-`` gets no second prefix,
    as the runtime names it; ``eventbridge._schedule_name`` lowercases, and
    would name another schedule than the one the runtime lists and counts. A
    name over 64 characters is shortened as the runtime shortens it
    (:func:`fit_name`), or ``ValueError``.
    """
    safe_id = re.sub(r"[^a-zA-Z0-9-]", "-", schedule_id)
    # The hyphen boundary, so prefix "dev-bot" does not take "dev-botany" as
    # already prefixed and leave it outside the namespace the cap counts.
    if prefix and (safe_id == prefix or safe_id.startswith(f"{prefix}-")):
        return fit_name(safe_id, prefix)
    return fit_name(f"{prefix}-{safe_id}" if prefix else safe_id, prefix)


# EventBridge Scheduler's limit on a schedule name.
MAX_NAME = 64
_HASH_LEN = 7


def fit_name(name: str, prefix: str) -> str:
    """``name``, or a shortened name of at most 64 characters with the same owner.

    CreateSchedule rejects a longer name (#248). A long name keeps its owner's
    digits where :func:`schedule_owner` reads them, and gains a hash of the
    whole name, so two ids that share their start get two names and an id gets
    the same name every time, which the runtime's ``cancel`` relies on:

    - ``{prefix}-{label}-{digits}`` keeps its digits last after a shortened
      label and the hash, since every field before the digits must be letters
      for the owner to be read.
    - Any other name, ``{prefix}-{digits}-...`` included, keeps its start, cut
      on the right, and ends in the hash.

    The hash is spelt in letters (a-p for each hex digit): a hex hash can be
    all digits, and as the last field it would read as an owner's digits.

    Raises ``ValueError`` rather than return a name whose owner changed, so a
    shortened name can never be read as another user's.
    """
    if len(name) <= MAX_NAME:
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()
    letters = "".join(chr(ord("a") + int(c, 16)) for c in digest[:_HASH_LEN])
    owner = schedule_owner(name, prefix)
    head = f"{prefix}-" if prefix else ""
    rest = name[len(head) :]
    if owner and not rest.startswith(f"{owner}-"):
        room = MAX_NAME - len(head) - len(letters) - len(owner) - 2
        label = rest[: -(len(owner) + 1)][: max(room, 0)].strip("-")
        fitted = head + "-".join(f for f in (label, letters, owner) if f)
    else:
        fitted = name[: MAX_NAME - _HASH_LEN - 1].rstrip("-") + "-" + letters
    if len(fitted) > MAX_NAME or schedule_owner(fitted, prefix) != owner:
        raise ValueError(
            f"schedule name is longer than {MAX_NAME} characters and cannot be "
            "shortened without changing who owns it"
        )
    return fitted


_DIGITS_FIELD_RE = re.compile(r"[0-9]+")
_LABEL_FIELD_RE = re.compile(r"[A-Za-z]+")


def schedule_owner(name: str, prefix: str) -> str:
    """The phone digits that own schedule ``name``, or "" if none do.

    After ``{prefix}-`` (a name outside it is owned by nobody), the owner is
    one field read by position: a leading ``{digits}-...``, or a trailing
    ``{label}-{digits}`` whose label is letters only. A digits field anywhere
    else never makes a name someone's.
    """
    if prefix:
        if not name.startswith(f"{prefix}-"):
            return ""
        name = name[len(prefix) + 1 :]
    fields = name.split("-")
    if _DIGITS_FIELD_RE.fullmatch(fields[0]):
        return fields[0]
    if (
        len(fields) >= 2
        and _DIGITS_FIELD_RE.fullmatch(fields[-1])
        and all(_LABEL_FIELD_RE.fullmatch(f) for f in fields[:-1])
    ):
        return fields[-1]
    return ""


def owns(name: str, phone: str, prefix: str) -> bool:
    """True if schedule ``name`` belongs to ``phone``.

    The owner field and the phone are compared whole after normalizing both,
    so ``+521…`` and ``+52…`` are one user and ``5550100`` never matches
    inside ``525555550100``. No owner, or a phone with no digits, owns nothing.
    """
    owner = schedule_owner(name, prefix)
    if not owner or not isinstance(phone, str):
        return False
    wanted = normalize_phone(phone)
    return len(wanted) > 1 and normalize_phone("+" + owner) == wanted

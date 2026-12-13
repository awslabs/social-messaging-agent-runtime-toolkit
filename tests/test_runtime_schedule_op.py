# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""``socialagent_runtime.scheduler.schedule`` asks the notification Lambda.

The runtime keeps its own checks and its per-user cap, then sends the
``schedule`` op with the turn's grant instead of writing to EventBridge
Scheduler, so its role needs no schedule writes. The Lambda builds the
schedule and answers; each answer maps to what ``schedule()`` returns or
raises. Uses the ``socialagent_runtime`` package tests/conftest.py loads.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from socialagent_runtime import notify, scheduler

GRANT = "v2.eyJleHAiOjF9.Y2lwaGVydGV4dA"
PHONE = "+525555550100"
DIGITS = "525555550100"
ARN = "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-notification:runtime"


class _ProdConfig:
    """Deployed-mode config stub (the real one is a frozen singleton)."""

    is_dev_mode = False
    scheduler_prefix = "dev-acme"
    scheduler_lambda_arn = "arn:aws:lambda:us-east-1:123456789012:function:scheduler"
    has_scheduler_lambda = True
    scheduler_role_arn = ""
    region = "us-east-1"


class _ReadOnlyScheduler:
    """The reads the runtime cap makes; a write would raise AttributeError."""

    def __init__(self, names: list[str] | None = None) -> None:
        self.names = names or []

    def list_schedules(self, **_: object) -> dict:
        return {"Schedules": [{"Name": n} for n in self.names]}

    def get_schedule(self, Name: str) -> dict:  # noqa: N803
        if Name not in self.names:
            raise KeyError(Name)
        return {"Name": Name}


def _answer(body: dict | bytes, function_error: str | None = None) -> dict:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    resp = {"StatusCode": 200, "Payload": MagicMock(read=lambda: raw)}
    if function_error:
        resp["FunctionError"] = function_error
    return resp


@pytest.fixture
def lam(monkeypatch):
    """Deployed mode, a read-only scheduler and a recorded Lambda client.

    By default the Lambda answers 200 with the requested schedule id.
    """
    client = MagicMock()

    def invoke(**kwargs):
        request = json.loads(kwargs["Payload"])
        return _answer(
            {"statusCode": 200, "schedule_id": request["data"]["schedule_id"]}
        )

    client.invoke.side_effect = invoke
    monkeypatch.setattr(notify, "_lambda_client", lambda: client)
    monkeypatch.setattr(scheduler, "config", _ProdConfig())
    monkeypatch.setattr(scheduler, "_scheduler_client", lambda: _ReadOnlyScheduler())
    object.__setattr__(notify.config, "notification_lambda_arn", ARN)
    notify.record_turn({"socialagent": {"grant": GRANT}})
    yield client
    notify.record_turn({})
    object.__setattr__(notify.config, "notification_lambda_arn", "__socialagent_dev__")


def _sent(client) -> list[dict]:
    return [json.loads(c.kwargs["Payload"]) for c in client.invoke.call_args_list]


def _run(**kwargs) -> str:
    kwargs.setdefault("data", {"message": "Tomar pastilla"})
    return asyncio.run(scheduler.schedule("reminder", PHONE, **kwargs))


# ── The request ───────────────────────────────────────────────────────────────


def test_a_delay_sends_the_expression_and_auto_id(lam, monkeypatch):
    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 10, 10, 0, 5, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(scheduler, "datetime", _Clock)
    sid = _run(delay_minutes=30)

    (request,) = _sent(lam)
    expected_id = scheduler._auto_schedule_id(
        PHONE, "reminder", {"message": "Tomar pastilla"}, "at(2026-10-10T10:30)"
    )
    assert sid == expected_id
    assert request == {
        "operation": "schedule",
        "data": {
            "phone": PHONE,
            "operation": "reminder",
            "data": {"message": "Tomar pastilla"},
            "schedule_id": expected_id,
            "expression": "at(2026-10-10T10:30:05)",
        },
        "grant": GRANT,
    }
    assert lam.invoke.call_args.kwargs["InvocationType"] == "RequestResponse"
    assert lam.invoke.call_args.kwargs["FunctionName"] == ARN


def test_an_aware_at_is_sent_in_utc_without_a_timezone(lam):
    _run(at=datetime(2026, 10, 10, 14, 0, tzinfo=UTC), timezone="America/Mexico_City")

    (request,) = _sent(lam)
    assert request["data"]["expression"] == "at(2026-10-10T14:00:00)"
    assert "timezone" not in request["data"]
    assert request["grant"] == GRANT


def test_a_cron_with_a_timezone_sends_both(lam):
    sid = _run(cron="0 9 * * ? *", timezone="America/Mexico_City")

    (request,) = _sent(lam)
    assert request["data"]["expression"] == "cron(0 9 * * ? *)"
    assert request["data"]["timezone"] == "America/Mexico_City"
    assert sid == scheduler._auto_schedule_id(
        PHONE,
        "reminder",
        {"message": "Tomar pastilla"},
        "cron(0 9 * * ? *) America/Mexico_City",
    )
    assert request["data"]["schedule_id"] == sid


def test_an_owned_explicit_id_is_passed_through(lam):
    sid = _run(schedule_id=f"reminder-{DIGITS}", cron="0 9 * * ? *")

    assert sid == f"reminder-{DIGITS}"
    assert _sent(lam)[0]["data"]["schedule_id"] == f"reminder-{DIGITS}"


def test_an_unowned_explicit_id_is_refused_before_any_lambda_call(lam):
    with pytest.raises(ValueError, match="does not belong"):
        _run(schedule_id="order-525555550100-followup", cron="0 9 * * ? *")
    lam.invoke.assert_not_called()


def test_at_the_runtime_cap_nothing_is_sent(lam, monkeypatch):
    names = [f"dev-acme-{DIGITS}-reminder-{i:08x}" for i in range(10)]
    monkeypatch.setattr(scheduler, "_MAX_SCHEDULES", 10)
    monkeypatch.setattr(
        scheduler, "_scheduler_client", lambda: _ReadOnlyScheduler(names)
    )
    with pytest.raises(scheduler.ScheduleLimitExceeded):
        _run(cron="0 9 * * ? *")
    lam.invoke.assert_not_called()


def test_the_runtime_has_no_eventbridge_writer():
    assert not hasattr(scheduler, "_create_schedule")


# ── The answer ────────────────────────────────────────────────────────────────


def test_200_returns_the_lambdas_schedule_id(lam):
    lam.invoke.side_effect = None
    lam.invoke.return_value = _answer(
        {"statusCode": 200, "schedule_id": f"reminder-{DIGITS}"}
    )
    assert _run(cron="0 9 * * ? *") == f"reminder-{DIGITS}"


def test_limit_raises_the_cap_error_with_the_lambdas_max(lam):
    lam.invoke.side_effect = None
    lam.invoke.return_value = _answer({"statusCode": 400, "error": "limit", "max": 7})
    with pytest.raises(scheduler.ScheduleLimitExceeded, match=r"\b7\b"):
        _run(cron="0 9 * * ? *")


def test_not_schedulable_says_the_stack_needs_a_redeploy(lam):
    lam.invoke.side_effect = None
    lam.invoke.return_value = _answer({"statusCode": 400, "error": "not_schedulable"})
    with pytest.raises(scheduler.SchedulerUnavailableError) as raised:
        _run(cron="0 9 * * ? *")
    assert "redeploy" in str(raised.value)
    assert "features.scheduler_lambda" not in str(raised.value)


@pytest.mark.parametrize(
    ("answer", "function_error", "reason"),
    [
        pytest.param({"statusCode": 400, "error": "owner"}, None, "owner", id="owner"),
        pytest.param(
            {"statusCode": 400, "error": "bad_request"}, None, "bad_request", id="bad"
        ),
        pytest.param({"statusCode": 400, "error": "busy"}, None, "busy", id="busy"),
        pytest.param(
            {"statusCode": 400, "error": "too_soon"}, None, "too_soon", id="too-soon"
        ),
        pytest.param(
            {"statusCode": 400, "error": "cap_unavailable"},
            None,
            "cap_unavailable",
            id="cap-unavailable",
        ),
        pytest.param(
            {"statusCode": 400, "body": "unknown operation: schedule"},
            None,
            "unknown operation",
            id="unknown-op",
        ),
        pytest.param({"statusCode": 403}, None, "403", id="refused"),
        pytest.param(
            {"errorMessage": "boom"}, "Unhandled", "Unhandled", id="function-error"
        ),
        pytest.param(b"not json", None, "unreadable", id="unparseable"),
    ],
)
def test_every_other_answer_raises_schedule_refused(
    lam, answer, function_error, reason
):
    lam.invoke.side_effect = None
    lam.invoke.return_value = _answer(answer, function_error)
    with pytest.raises(scheduler.ScheduleRefused) as raised:
        _run(cron="0 9 * * ? *")
    assert isinstance(raised.value, ValueError)
    assert reason in str(raised.value)
    assert GRANT not in str(raised.value)


def test_schedule_refused_is_a_value_error_of_the_scheduler_module():
    import socialagent_runtime.scheduler as module

    assert module.ScheduleRefused is scheduler.ScheduleRefused
    assert issubclass(scheduler.ScheduleRefused, ValueError)


# ── Dev mode and parallel calls ───────────────────────────────────────────────


def test_dev_mode_calls_no_lambda(monkeypatch, capsys):
    client = MagicMock()
    monkeypatch.setattr(notify, "_lambda_client", lambda: client)
    sid = asyncio.run(
        scheduler.schedule("reminder", PHONE, data={"message": "x"}, cron="0 9 * * ? *")
    )
    assert f"id={sid} (recurring)" in capsys.readouterr().out
    client.invoke.assert_not_called()
    asyncio.run(scheduler.cancel(sid, PHONE))


async def test_one_turns_parallel_calls_send_one_op_at_a_time(lam):
    active = 0
    peak = 0
    guard = threading.Lock()

    def invoke(**kwargs):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with guard:
            active -= 1
        request = json.loads(kwargs["Payload"])
        return _answer(
            {"statusCode": 200, "schedule_id": request["data"]["schedule_id"]}
        )

    lam.invoke.side_effect = invoke
    results = await asyncio.gather(
        *(
            scheduler.schedule(
                "reminder", PHONE, data={"message": f"m{i}"}, cron=f"{i} 9 * * ? *"
            )
            for i in range(3)
        ),
        return_exceptions=True,
    )

    assert all(isinstance(r, str) for r in results), results
    assert len(_sent(lam)) == 3
    assert peak == 1

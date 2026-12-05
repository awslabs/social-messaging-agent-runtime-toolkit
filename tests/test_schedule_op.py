# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The notification Lambda's ``schedule`` op, through the ``runtime`` alias.

The agent runtime asks the op for a schedule instead of creating one. The op
checks the request again on the Lambda side (the runtime's checks run where a
prompt reaches), builds the whole schedule itself, with the phone from the
grant and its own target and role, and holds the per-user cap across Lambdas
with a lease in the state table. Every outcome is a 200 invocation with a
status in its body, so the runtime's RequestResponse call never meets a
FunctionError.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from socialagent.config import (
    DEFAULT_MAX_SCHEDULES_PER_USER,
    ScheduleOpConfig,
    SocialAgentConfig,
)
from socialagent.grants import mint_grant
from socialagent.handlers import notification
from socialagent.handlers.notification import make_notification_handler
from socialagent.scheduler import rules
from socialagent.state.table import SocialAgentState
from socialagent.utils.phone import mask_phone
from tests.test_recipient_grant import KEY_ARN, FakeKms

_AGENT_PATH = str(Path(__file__).parent.parent / "packages" / "socialagent-runtime")
if _AGENT_PATH not in sys.path:
    sys.path.insert(0, _AGENT_PATH)

import scheduler as rt_sched  # noqa: E402

PHONE = "+525555550100"
DIGITS = "525555550100"
LEGACY_DIGITS = "5215555550100"
OTHER_DIGITS = "15555550100"
PREFIX = "dev-bot"
TABLE = "dev-bot-state"
FUNCTION = "arn:aws:lambda:us-east-1:123456789012:function:dev-bot-notification"
SCHEDULER_LAMBDA = "arn:aws:lambda:us-east-1:123456789012:function:dev-bot-scheduler"
ROLE = "arn:aws:iam::123456789012:role/dev-bot-scheduler"
SCHEDULE_ID = f"{DIGITS}-reminder-abcd1234"
AT = "at(2026-12-01T09:00:00)"
LOGGER = "socialagent.handlers.notification"
LOCK_PK = "_schedlock#" + hashlib.sha256(PHONE.encode()).hexdigest()[:32]


class FakeContext:
    def __init__(self, arn: str):
        self.invoked_function_arn = arn

    def get_remaining_time_in_millis(self) -> int:
        return 60_000


ALIAS = FakeContext(FUNCTION + ":runtime")


def _client_error(code: str, op: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}}, op)


class ConflictException(ClientError):
    def __init__(self):
        super().__init__({"Error": {"Code": "ConflictException"}}, "CreateSchedule")


class ResourceNotFoundException(ClientError):
    def __init__(self):
        super().__init__(
            {"Error": {"Code": "ResourceNotFoundException"}}, "GetSchedule"
        )


class FakeScheduler:
    """EventBridge Scheduler, kept in a dict; every call is recorded."""

    exceptions = SimpleNamespace(
        ConflictException=ConflictException,
        ResourceNotFoundException=ResourceNotFoundException,
    )

    def __init__(self):
        self.schedules: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.list_error: Exception | None = None
        self.create_error: Exception | None = None
        self.regions: list[str] = []

    def list_schedules(self, **kwargs):
        self.calls.append(("list_schedules", kwargs))
        if self.list_error:
            raise self.list_error
        names = sorted(self.schedules)
        names = [n for n in names if n.startswith(kwargs.get("NamePrefix", ""))]
        # Two pages, so the count follows NextToken.
        if "NextToken" not in kwargs:
            return {
                "Schedules": [{"Name": n} for n in names[:3]],
                "NextToken": "page-2",
            }
        return {"Schedules": [{"Name": n} for n in names[3:]]}

    def get_schedule(self, Name):
        self.calls.append(("get_schedule", {"Name": Name}))
        if Name not in self.schedules:
            raise ResourceNotFoundException()
        return self.schedules[Name]

    def create_schedule(self, **kwargs):
        self.calls.append(("create_schedule", kwargs))
        if self.create_error:
            raise self.create_error
        if kwargs["Name"] in self.schedules:
            raise ConflictException()
        self.schedules[kwargs["Name"]] = kwargs

    def update_schedule(self, **kwargs):
        self.calls.append(("update_schedule", kwargs))
        self.schedules[kwargs["Name"]] = kwargs

    def written(self) -> list[dict]:
        return [
            kw for op, kw in self.calls if op in ("create_schedule", "update_schedule")
        ]


@pytest.fixture
def aws(monkeypatch):
    """moto for DynamoDB, a fake KMS behind the grant key and a fake Scheduler."""
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("RECIPIENT_GRANT_KEY_ARN", KEY_ARN)
    monkeypatch.setattr(notification, "_GRANT_RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr(notification, "_LEASE_RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr(notification, "_warned_no_lease_table", False)
    kms, scheduler = FakeKms(), FakeScheduler()
    with mock_aws():
        real_client = boto3.client
        real_client("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )

        def fake_client(service, *args, **kwargs):
            if service == "kms":
                return kms
            if service == "scheduler":
                scheduler.regions.append(kwargs.get("region_name"))
                return scheduler
            return real_client(service, *args, **kwargs)

        monkeypatch.setattr(boto3, "client", fake_client)
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        yield SimpleNamespace(kms=kms, scheduler=scheduler, table=table)


def _state(table_name: str = TABLE) -> SocialAgentState:
    return SocialAgentState(
        SocialAgentConfig(
            agent_runtime_arn="arn:aws:bedrock-agentcore:::runtime/x",
            memory_id="mem-x",
            provider="eum_social",
            phone_number_id="ph-id",
            region="us-east-1",
            _state_table_name=table_name,
        )
    )


def _op_config(**overrides) -> ScheduleOpConfig:
    values = {
        "scheduler_lambda_arn": SCHEDULER_LAMBDA,
        "scheduler_role_arn": ROLE,
        "scheduler_prefix": PREFIX,
        "max_schedules_per_user": 10,
    }
    return ScheduleOpConfig(**{**values, **overrides})


def _handler(state=None, **config):
    return make_notification_handler(
        AsyncMock(),
        AsyncMock(),
        state=_state() if state is None else state,
        schedule_config=_op_config(**config),
    )


def _grant(aws, phone: str = PHONE, source: str = "conversation") -> str:
    return mint_grant(phone, source=source, key_arn=KEY_ARN, kms_client=aws.kms)


def _request(aws, grant_phone: str = PHONE, **data) -> dict:
    body = {
        "phone": grant_phone,
        "operation": "reminder",
        "data": {"message": "hola"},
        "schedule_id": SCHEDULE_ID,
        "expression": AT,
        **data,
    }
    return {"operation": "schedule", "grant": _grant(aws, grant_phone), "data": body}


def _at_in(minutes: float, zone: str | None = None) -> str:
    """``at()`` for ``minutes`` from now, as the wall clock in ``zone``.

    Without a zone it is UTC, as the runtime writes a delay.
    """
    fires = datetime.now(UTC) + timedelta(minutes=minutes)
    if zone:
        fires = fires.astimezone(ZoneInfo(zone))
    return f"at({fires.strftime('%Y-%m-%dT%H:%M:%S')})"


TASK_ID = f"{DIGITS}-invoke_agent-abcd1234"


def _task(aws, expression: str, **data) -> dict:
    """A request for an agent turn (personal-assistant's ``invoke_agent``)."""
    return _request(
        aws,
        operation="invoke_agent",
        data={"prompt": "Write a quote"},
        schedule_id=TASK_ID,
        expression=expression,
        **data,
    )


def _fill(aws, count: int, digits: str = DIGITS) -> list[str]:
    names = [f"{PREFIX}-{digits}-reminder-{i:08x}" for i in range(count)]
    for name in names:
        aws.scheduler.schedules[name] = {"Name": name}
    return names


# ── Refusals ──────────────────────────────────────────────────────────────────


def test_a_scheduled_tasks_grant_is_refused(aws):
    event = _request(aws)
    event["grant"] = _grant(aws, source="scheduled")
    assert _handler()(event, ALIAS) == {"statusCode": 403, "body": "refused"}
    assert aws.scheduler.calls == []


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"operation": "Reminder"}, "operation"),
        ({"operation": "15551234567"}, "operation"),
        ({"operation": None}, "operation"),
        ({"expression": "rate(1 minute)"}, "expression"),
        ({"expression": "cron(*/5 * * * ? *)"}, "expression"),
        ({"expression": "cron(*/1,*/15 * * * ? *)"}, "expression"),
        ({"expression": "at(tomorrow)"}, "expression"),
        ({"expression": None}, "expression"),
        ({"timezone": "Mars/Olympus"}, "timezone"),
        ({"timezone": 5}, "timezone"),
        ({"schedule_id": f"{OTHER_DIGITS}-reminder-abcd1234"}, "owner"),
        ({"schedule_id": f"order-{DIGITS}-followup"}, "owner"),
        ({"schedule_id": f"reminder-{OTHER_DIGITS}"}, "owner"),
        ({"schedule_id": ""}, "bad_request"),
        ({"schedule_id": None}, "bad_request"),
        ({"data": ["hola"]}, "bad_request"),
        ({"data": "hola"}, "bad_request"),
        ({"operation": "invoke_agent", "expression": _at_in(1)}, "too_soon"),
    ],
)
def test_a_request_the_rules_refuse_is_400(aws, change, reason):
    result = _handler()(_request(aws, **change), ALIAS)
    assert result == {"statusCode": 400, "error": reason}
    assert aws.scheduler.written() == []


def test_an_agent_turn_due_too_soon_is_refused_and_takes_no_lease(aws, caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        result = _handler()(_task(aws, _at_in(5)), ALIAS)
    assert result == {"statusCode": 400, "error": "too_soon"}
    assert aws.scheduler.written() == []
    assert not [i for i in aws.table.scan()["Items"] if i["pk"].startswith("_sched")]
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "invoke_agent" in warning.getMessage()
    assert "15 minutes" in warning.getMessage()
    assert mask_phone(PHONE) in warning.getMessage()
    assert DIGITS not in caplog.text


def test_an_agent_turn_with_the_notice_is_created_without_a_start_date(aws):
    assert _handler()(_task(aws, _at_in(15)), ALIAS)["statusCode"] == 200
    (written,) = aws.scheduler.written()
    assert "StartDate" not in written
    assert written["ActionAfterCompletion"] == "DELETE"


def test_an_agent_turn_due_too_soon_in_its_zone_is_refused(aws):
    # Read as UTC, a minute from now in Kiritimati (UTC+14) is 14 hours away.
    zone = "Pacific/Kiritimati"
    result = _handler()(_task(aws, _at_in(1, zone), timezone=zone), ALIAS)
    assert result == {"statusCode": 400, "error": "too_soon"}
    assert aws.scheduler.written() == []
    assert not [i for i in aws.table.scan()["Items"] if i["pk"].startswith("_sched")]


def test_an_agent_turn_with_the_notice_in_its_zone_is_created(aws):
    # Read as UTC, 20 minutes from now in Mexico City (UTC-6) is in the past.
    zone = "America/Mexico_City"
    result = _handler()(_task(aws, _at_in(20, zone), timezone=zone), ALIAS)
    assert result["statusCode"] == 200
    (written,) = aws.scheduler.written()
    assert "StartDate" not in written
    assert written["ScheduleExpressionTimezone"] == zone


def test_an_agent_turn_cron_starts_15_minutes_after_it_is_created(aws):
    before = datetime.now(UTC)
    result = _handler()(_task(aws, "cron(0 9 * * ? *)"), ALIAS)
    after = datetime.now(UTC)
    assert result["statusCode"] == 200
    (written,) = aws.scheduler.written()
    notice = timedelta(minutes=15)
    assert before + notice <= written["StartDate"] <= after + notice
    assert written["ActionAfterCompletion"] == "NONE"


@pytest.mark.parametrize(
    "expression", [_at_in(1), "cron(0 9 * * ? *)"], ids=["at-1m", "cron"]
)
def test_a_reminder_keeps_any_delay_and_gets_no_start_date(aws, expression):
    result = _handler()(_request(aws, expression=expression), ALIAS)
    assert result["statusCode"] == 200
    (written,) = aws.scheduler.written()
    assert "StartDate" not in written


def test_an_existing_task_cannot_be_moved_sooner(aws):
    name = rules.schedule_name(PREFIX, TASK_ID)
    stored = {"Name": name, "ScheduleExpression": _at_in(60)}
    aws.scheduler.schedules[name] = dict(stored)
    result = _handler()(_task(aws, _at_in(1)), ALIAS)
    assert result == {"statusCode": 400, "error": "too_soon"}
    assert aws.scheduler.schedules[name] == stored
    assert aws.scheduler.written() == []


def test_an_existing_agent_turn_cron_is_updated_with_a_start_date(aws):
    handler = _handler()
    assert handler(_task(aws, "cron(0 9 * * ? *)"), ALIAS)["statusCode"] == 200
    assert handler(_task(aws, "cron(30 9 * * ? *)"), ALIAS)["statusCode"] == 200
    ops = [op for op, _ in aws.scheduler.calls if op.endswith("_schedule")]
    assert ops[-2:] == ["create_schedule", "update_schedule"]
    updated = aws.scheduler.written()[-1]
    assert updated["ScheduleExpression"] == "cron(30 9 * * ? *)"
    assert updated["StartDate"] > datetime.now(UTC) + timedelta(minutes=14)


def test_a_scheduled_tasks_grant_is_refused_before_the_notice(aws):
    event = _task(aws, _at_in(1))
    event["grant"] = _grant(aws, source="scheduled")
    assert _handler()(event, ALIAS) == {"statusCode": 403, "body": "refused"}
    assert aws.scheduler.calls == []


def test_send_typing_without_a_scheduler_lambda_is_not_schedulable(aws):
    handler = _handler(scheduler_lambda_arn="")
    result = handler(_request(aws, operation="send_typing"), ALIAS)
    assert result == {"statusCode": 400, "error": "not_schedulable"}
    result = handler(_request(aws, operation="reminder"), ALIAS)
    assert result == {"statusCode": 400, "error": "not_schedulable"}
    assert aws.scheduler.calls == []


# ── The schedule it builds ────────────────────────────────────────────────────


class _RuntimeConfig:
    is_dev_mode = False
    scheduler_prefix = PREFIX
    scheduler_lambda_arn = SCHEDULER_LAMBDA
    has_scheduler_lambda = True
    scheduler_role_arn = ROLE
    region = "us-east-1"


def _runtime_request(monkeypatch, config=None, **kwargs) -> dict:
    """The ``schedule`` op request the runtime's scheduler.schedule sends."""
    monkeypatch.setattr(rt_sched, "config", config or _RuntimeConfig())
    monkeypatch.setattr(rt_sched, "_count_user_schedules", lambda phone: 0)
    captured: dict = {}

    def capture(payload, invocation_type):
        captured.update(payload)
        answer = {"statusCode": 200, "schedule_id": payload["data"]["schedule_id"]}
        return {"Payload": SimpleNamespace(read=lambda: json.dumps(answer).encode())}

    monkeypatch.setattr(rt_sched._notify, "_invoke_notification", capture)
    asyncio.run(rt_sched.schedule(**kwargs))
    return captured


@pytest.mark.parametrize(
    ("timing", "expression", "timezone"),
    [
        ({"at": datetime(2026, 12, 1, 9, 0, 0)}, AT, None),
        (
            {"cron": "cron(0 9 * * ? *)", "timezone": "America/Mexico_City"},
            "cron(0 9 * * ? *)",
            "America/Mexico_City",
        ),
    ],
    ids=["at", "cron-with-timezone"],
)
def test_the_schedule_is_the_one_the_runtime_builds(
    aws, monkeypatch, timing, expression, timezone
):
    """The runtime's request, run here, writes the schedule the runtime wrote
    when it called EventBridge itself."""
    runtime = _runtime_request(
        monkeypatch,
        operation="reminder",
        phone=PHONE,
        data={"message": "hola"},
        schedule_id=SCHEDULE_ID,
        **timing,
    )
    assert runtime["operation"] == "schedule"
    request = {**runtime, "grant": _grant(aws)}
    result = _handler()(request, ALIAS)
    assert result == {"statusCode": 200, "schedule_id": SCHEDULE_ID}
    (written,) = aws.scheduler.written()
    assert written["Name"] == rt_sched._schedule_name(SCHEDULE_ID)
    assert written["ScheduleExpression"] == expression
    assert written["Target"]["Arn"] == SCHEDULER_LAMBDA
    assert written["Target"]["RoleArn"] == ROLE
    assert json.loads(written["Target"]["Input"]) == {
        "source": "socialagent",
        "operation": "reminder",
        "data": {"message": "hola", "phone": PHONE},
        "schedule_id": SCHEDULE_ID,
        "scheduled_time": "<aws.scheduler.scheduled-time>",
    }
    assert written.get("ScheduleExpressionTimezone") == timezone
    recurring = "cron" in timing
    assert written["ActionAfterCompletion"] == ("NONE" if recurring else "DELETE")


# At least the longest prefix a stack has (see test_schedule_rules.py).
LONGEST_PREFIX = "prod-" + "p" * 35


@pytest.mark.parametrize(
    "schedule_id",
    [f"{DIGITS}-invoke_agent-" + "o" * 60, "reminder" * 8 + f"-{DIGITS}"],
    ids=["digits-first", "label-then-digits"],
)
def test_a_long_name_is_created_shortened_as_the_runtime_names_it(
    aws, monkeypatch, schedule_id
):
    """The runtime's own request, run here (#248): a name over 64 characters is
    the runtime's shortened name, or the runtime could never list, count or
    cancel the schedule it asked for."""

    class LongPrefix(_RuntimeConfig):
        scheduler_prefix = LONGEST_PREFIX

    runtime = _runtime_request(
        monkeypatch,
        operation="reminder",
        phone=PHONE,
        data={"message": "hola"},
        schedule_id=schedule_id,
        at=datetime(2026, 12, 1, 9, 0, 0),
        config=LongPrefix(),
    )
    request = {**runtime, "grant": _grant(aws)}
    result = _handler(scheduler_prefix=LONGEST_PREFIX)(request, ALIAS)
    assert result == {"statusCode": 200, "schedule_id": schedule_id}
    (written,) = aws.scheduler.written()
    assert written["Name"] == rt_sched._schedule_name(schedule_id)
    assert len(written["Name"]) <= 64
    assert rules.owns(written["Name"], PHONE, LONGEST_PREFIX)


def test_a_name_too_long_to_keep_its_owner_is_refused(aws):
    """Cut to 64 after a 50-character prefix, the owner's digits would go."""
    result = _handler(scheduler_prefix="p" * 50)(
        _request(aws, schedule_id=f"{DIGITS}-reminder"), ALIAS
    )
    assert result == {"statusCode": 400, "error": "owner"}
    assert aws.scheduler.written() == []


def test_the_phone_comes_from_the_grant_and_data_cannot_set_the_id(aws):
    request = _request(
        aws,
        data={"message": "hola", "phone": f"+{OTHER_DIGITS}", "schedule_id": "x-1"},
    )
    assert _handler()(request, ALIAS)["statusCode"] == 200
    (written,) = aws.scheduler.written()
    payload = json.loads(written["Target"]["Input"])
    assert payload["data"] == {"message": "hola", "phone": PHONE}
    assert payload["schedule_id"] == SCHEDULE_ID
    assert payload["source"] == "socialagent"
    assert payload["scheduled_time"] == "<aws.scheduler.scheduled-time>"


def test_the_timezone_reaches_eventbridge(aws):
    request = _request(
        aws, expression="cron(0 9 * * ? *)", timezone="America/Mexico_City"
    )
    assert _handler()(request, ALIAS)["statusCode"] == 200
    (written,) = aws.scheduler.written()
    assert written["ScheduleExpressionTimezone"] == "America/Mexico_City"
    assert written["ActionAfterCompletion"] == "NONE"


def test_the_target_is_the_scheduler_lambda(aws):
    _handler()(_request(aws), ALIAS)
    (written,) = aws.scheduler.written()
    assert written["Target"]["Arn"] == SCHEDULER_LAMBDA
    assert written["Target"]["RoleArn"] == ROLE


def test_without_a_scheduler_lambda_the_target_is_this_function_unqualified(aws):
    arn = "arn:aws-cn:lambda:cn-north-1:123456789012:function:dev-bot-notification"
    handler = _handler(scheduler_lambda_arn="")
    result = handler(
        _request(aws, operation="send_text", data={"text": "hola"}),
        FakeContext(arn + ":runtime"),
    )
    assert result["statusCode"] == 200
    (written,) = aws.scheduler.written()
    assert written["Target"]["Arn"] == arn
    assert set(aws.scheduler.regions) == {"cn-north-1"}


# ── The per-user cap ──────────────────────────────────────────────────────────


def test_a_new_schedule_at_the_cap_is_refused(aws):
    _fill(aws, 10)
    _fill(aws, 4, OTHER_DIGITS)
    assert _handler()(_request(aws), ALIAS) == {
        "statusCode": 400,
        "error": "limit",
        "max": 10,
    }
    assert aws.scheduler.written() == []


def test_the_limit_answer_names_the_configured_cap(aws):
    _fill(aws, 7)
    result = _handler(max_schedules_per_user=7)(_request(aws), ALIAS)
    assert result == {"statusCode": 400, "error": "limit", "max": 7}


def test_below_the_cap_a_new_schedule_is_created(aws):
    _fill(aws, 9)
    _fill(aws, 4, OTHER_DIGITS)
    assert _handler()(_request(aws), ALIAS)["statusCode"] == 200
    assert len(aws.scheduler.written()) == 1


def test_an_existing_schedule_at_the_cap_is_updated(aws):
    names = _fill(aws, 10)
    existing = names[3][len(PREFIX) + 1 :]
    result = _handler()(_request(aws, schedule_id=existing), ALIAS)
    assert result == {"statusCode": 200, "schedule_id": existing}
    assert [op for op, _ in aws.scheduler.calls if op.endswith("_schedule")] == [
        "get_schedule",
        "create_schedule",
        "update_schedule",
    ]


def test_a_failed_count_refuses_the_schedule(aws):
    aws.scheduler.list_error = _client_error("ThrottlingException", "ListSchedules")
    result = _handler()(_request(aws), ALIAS)
    assert result == {"statusCode": 400, "error": "cap_unavailable"}
    assert aws.scheduler.written() == []


def test_a_legacy_mexican_mobile_user_schedules_and_counts(aws):
    _fill(aws, 5)
    _fill(aws, 4, LEGACY_DIGITS)
    request = _request(
        aws,
        grant_phone=f"+{LEGACY_DIGITS}",
        schedule_id=f"{LEGACY_DIGITS}-reminder-abcd1234",
    )
    assert _handler()(request, ALIAS)["statusCode"] == 200
    (written,) = aws.scheduler.written()
    assert json.loads(written["Target"]["Input"])["data"]["phone"] == PHONE
    # Now 10 of theirs, in both forms: the next new one is over the cap.
    request = _request(aws, grant_phone=f"+{LEGACY_DIGITS}")
    assert _handler()(request, ALIAS) == {
        "statusCode": 400,
        "error": "limit",
        "max": 10,
    }


# ── The lease ─────────────────────────────────────────────────────────────────


def _counting_leases(monkeypatch, state: SocialAgentState) -> list:
    calls: list = []
    lease = state.lease

    async def counted(*args):
        calls.append(args)
        return await lease(*args)

    monkeypatch.setattr(state, "lease", counted)
    return calls


def test_a_lease_held_by_another_call_is_busy(aws, monkeypatch):
    aws.table.put_item(
        Item={
            "pk": LOCK_PK,
            "sk": "lease#cap",
            "holder": "another-call",
            "expires": int(time.time()) + 300,
            "ttl": int(time.time()) + 300,
        }
    )
    state = _state()
    calls = _counting_leases(monkeypatch, state)
    result = _handler(state)(_request(aws), ALIAS)
    assert result == {"statusCode": 400, "error": "busy"}
    assert len(calls) == 3
    assert all(c[0] == LOCK_PK for c in calls)
    assert aws.scheduler.calls == []


def test_the_lease_is_released_after_the_schedule(aws):
    assert _handler()(_request(aws), ALIAS)["statusCode"] == 200
    assert aws.table.scan()["Items"] == []


def test_the_lease_is_released_when_eventbridge_fails(aws, caplog):
    aws.scheduler.create_error = _client_error("ValidationException", "Create")
    with caplog.at_level(logging.ERROR, logger=LOGGER):
        result = _handler()(_request(aws), ALIAS)
    assert result == {"statusCode": 400, "error": "scheduler"}
    assert aws.table.scan()["Items"] == []
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1
    assert DIGITS not in caplog.text


def test_without_a_table_it_warns_once_and_takes_no_lease(aws, monkeypatch, caplog):
    state = _state("")
    calls = _counting_leases(monkeypatch, state)
    handler = _handler(state)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert handler(_request(aws), ALIAS)["statusCode"] == 200
        assert handler(_request(aws), ALIAS)["statusCode"] == 200
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert len(calls) <= 2  # asked, and the answer was "no table"
    assert aws.table.scan()["Items"] == []


# ── Its settings ──────────────────────────────────────────────────────────────


def test_the_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("SCHEDULER_LAMBDA_ARN", SCHEDULER_LAMBDA)
    monkeypatch.setenv("SCHEDULER_ROLE_ARN", ROLE)
    monkeypatch.setenv("SCHEDULER_PREFIX", PREFIX)
    monkeypatch.delenv("SOCIALAGENT_MAX_SCHEDULES_PER_USER", raising=False)
    assert ScheduleOpConfig.from_env() == _op_config()
    monkeypatch.setenv("SOCIALAGENT_MAX_SCHEDULES_PER_USER", "3")
    assert ScheduleOpConfig.from_env().max_schedules_per_user == 3
    monkeypatch.setenv("SCHEDULER_LAMBDA_ARN", "")
    assert ScheduleOpConfig.from_env().scheduler_lambda_arn == ""


def test_an_empty_cap_is_the_default(monkeypatch):
    """Terraform passes no cap unless agent.environment sets one, and an empty
    value must not stop the Lambda at cold start."""
    monkeypatch.setenv("SOCIALAGENT_MAX_SCHEDULES_PER_USER", "")
    assert (
        ScheduleOpConfig.from_env().max_schedules_per_user
        == DEFAULT_MAX_SCHEDULES_PER_USER
    )

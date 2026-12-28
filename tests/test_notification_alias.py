# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The notification Lambda's ``runtime`` alias: sends only with a grant.

The agent runtime reaches the notification Lambda through its ``runtime``
alias. There a send goes out only to the phone a valid recipient grant names,
and the event is read as ``operation``, ``data`` and ``grant`` alone, so a
top-level ``schedule_id`` or ``source`` the runtime sets changes nothing. A
refusal and a KMS failure end in a 403 body, never an exception: the runtime
calls ``notify`` asynchronously, and a raise would have Lambda retry it into
the DLQ. An unqualified invocation (EventBridge Scheduler, the admin console)
is read as before; any qualified one, ``$LATEST`` included, needs the grant.
"""

from __future__ import annotations

import logging
import time
from unittest.mock import AsyncMock

import boto3
import pytest
from moto import mock_aws

from socialagent.config import SocialAgentConfig
from socialagent.grants import mint_grant
from socialagent.handlers import notification
from socialagent.handlers.notification import make_notification_handler
from socialagent.state.table import SocialAgentState
from tests.test_recipient_grant import KEY_ARN, FakeKms

PHONE = "+525555550100"
OTHER_PHONE = "+15555550100"
DIGITS = "525555550100"
FUNCTION = "arn:aws:lambda:us-east-1:123456789012:function:dev-bot-notification"
TABLE = "dev-bot-state"
LOGGER = "socialagent.handlers.notification"

SEND_DATA = {
    "send_text": {"text": "Hola"},
    "send_template": {"template_name": "reminder_clean", "params": []},
    "send_message": {"type": "interactive", "payload": {"k": "v"}},
    "send_typing": {"message_id": "wamid.placeholder"},
}
SENDS = sorted(SEND_DATA)


class FakeContext:
    def __init__(self, arn: str):
        self.invoked_function_arn = arn

    def get_remaining_time_in_millis(self) -> int:
        return 60_000


ALIAS = FakeContext(FUNCTION + ":runtime")


@pytest.fixture
def kms(monkeypatch):
    """The grant key's KMS, faked; ``kms.verifier`` answers the handler's calls."""
    monkeypatch.setenv("RECIPIENT_GRANT_KEY_ARN", KEY_ARN)
    monkeypatch.setattr(notification, "_GRANT_RETRY_DELAY_SECONDS", 0)
    minter = FakeKms()
    holder = {"verifier": minter}
    real_client = boto3.client

    def fake_client(service, *args, **kwargs):
        if service == "kms":
            return holder["verifier"]
        return real_client(service, *args, **kwargs)

    monkeypatch.setattr("socialagent.grants.boto3.client", fake_client)
    minter.holder = holder
    return minter


def _verifier(kms: FakeKms, verifier: FakeKms) -> FakeKms:
    """Answer the handler's KMS calls with *verifier*, keeping *kms*'s secret."""
    verifier.secret = kms.secret
    kms.holder["verifier"] = verifier
    return verifier


def _grant(kms: FakeKms, phone: str = PHONE, now: float | None = None) -> str:
    return mint_grant(
        phone, source="conversation", key_arn=KEY_ARN, now=now, kms_client=kms
    )


@pytest.fixture
def provider():
    p = AsyncMock()
    p.send_text = AsyncMock(return_value="m1")
    p.send_message = AsyncMock(return_value="m2")
    p.send_template = AsyncMock(return_value="m3")
    p.send_typing = AsyncMock(return_value=None)
    p.upload_media_from_s3 = AsyncMock(return_value="media-1")
    return p


def _sends(provider) -> int:
    return (
        provider.send_text.await_count
        + provider.send_template.await_count
        + provider.send_message.await_count
        + provider.send_typing.await_count
    )


def _event(op: str, grant: str | None = None, **extra) -> dict:
    event = {"operation": op, "data": {"phone": PHONE, **SEND_DATA[op]}, **extra}
    if grant is not None:
        event["grant"] = grant
    return event


def _handler(provider, state=None):
    return make_notification_handler(provider, AsyncMock(), state=state)


def _records(caplog, level: int) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == level and r.name == LOGGER]


# ── Sends through the alias ───────────────────────────────────────────────────


@pytest.mark.parametrize("op", SENDS)
def test_a_send_with_the_right_grant_goes_out(kms, provider, op):
    result = _handler(provider)(_event(op, _grant(kms)), ALIAS)
    assert result == {"statusCode": 200, "body": "ok"}
    assert _sends(provider) == 1


def test_a_refused_template_with_the_right_grant_is_a_handled_400(
    kms, provider, caplog
):
    """Through the alias a send passes the grant first, and the provider can
    still refuse the template. That is final, so it is returned, as it is for
    an unqualified invocation: the runtime calls ``notify`` asynchronously, and
    a raise would have Lambda retry a send that will be refused again."""
    from socialagent.providers import TemplateNotApprovedError

    provider.send_template = AsyncMock(
        side_effect=TemplateNotApprovedError("reminder_clean", "es_MX", "PENDING")
    )
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        result = _handler(provider)(_event("send_template", _grant(kms)), ALIAS)
    assert result["statusCode"] == 400
    for part in ("reminder_clean", "es_MX", "PENDING"):
        assert part in result["body"]
    # Looked up once and not tried again in the handler.
    assert provider.send_template.await_count == 1
    assert _sends(provider) == 1
    (warning,) = _records(caplog, logging.WARNING)
    assert "send_template" in warning.getMessage()
    assert "not retried" in warning.getMessage()


def test_a_legacy_mexican_mobile_phone_matches_its_grant(kms, provider):
    event = _event("send_text", _grant(kms))
    event["data"]["phone"] = "+5215555550100"
    assert _handler(provider)(event, ALIAS)["statusCode"] == 200


@pytest.mark.parametrize("op", SENDS)
def test_a_send_without_a_grant_is_refused(kms, provider, op):
    assert _handler(provider)(_event(op), ALIAS) == {
        "statusCode": 403,
        "body": "refused",
    }
    assert _sends(provider) == 0


@pytest.mark.parametrize("op", SENDS)
def test_a_grant_for_another_phone_is_refused(kms, provider, op):
    result = _handler(provider)(_event(op, _grant(kms, OTHER_PHONE)), ALIAS)
    assert result["statusCode"] == 403
    assert _sends(provider) == 0


@pytest.mark.parametrize("op", SENDS)
def test_an_expired_grant_is_refused(kms, provider, op):
    stale = _grant(kms, now=time.time() - 3600)
    assert _handler(provider)(_event(op, stale), ALIAS)["statusCode"] == 403
    assert _sends(provider) == 0


@pytest.mark.parametrize("op", SENDS)
def test_a_grant_from_another_key_is_refused(kms, provider, op):
    other_key = FakeKms()
    other_key.secret = b"another-local-secret"
    result = _handler(provider)(_event(op, _grant(other_key)), ALIAS)
    assert result["statusCode"] == 403
    assert _sends(provider) == 0
    assert kms.calls == ["decrypt"]


def test_a_refusal_logs_one_masked_warning(kms, provider, caplog):
    token = _grant(kms, OTHER_PHONE)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        _handler(provider)(_event("send_text", token), ALIAS)
    (warning,) = _records(caplog, logging.WARNING)
    message = warning.getMessage()
    assert "wrong_phone" in message
    assert "send_text" in message
    assert "0100" in message
    assert DIGITS not in caplog.text
    assert token not in caplog.text


def test_the_schedule_op_needs_a_grant(kms, provider):
    event = {
        "operation": "schedule",
        "data": {"phone": PHONE, "operation": "reminder"},
    }
    assert _handler(provider)(event, ALIAS) == {"statusCode": 403, "body": "refused"}


def test_upload_media_needs_no_grant(kms, provider):
    event = {"operation": "upload_media", "data": {"bucket": "b", "key": "voice/x"}}
    result = _handler(provider)(event, ALIAS)
    assert result["statusCode"] == 200
    assert "media-1" in result["body"]
    assert kms.calls == []


def test_health_check_needs_no_grant(kms, provider):
    result = _handler(provider)({"operation": "health_check"}, ALIAS)
    assert result["statusCode"] == 200
    assert kms.calls == []


def test_an_unknown_operation_is_400(kms, provider):
    event = {"operation": "send_everything", "data": {"phone": PHONE}}
    event["grant"] = _grant(kms)
    assert _handler(provider)(event, ALIAS)["statusCode"] == 400
    assert _sends(provider) == 0


# ── The event's shape ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "data",
    [[PHONE], "phone", None, {}, {"phone": ""}, {"phone": 525555550100}],
    ids=["list", "str", "none", "no-phone", "empty-phone", "int-phone"],
)
@pytest.mark.parametrize("op", [*SENDS, "schedule"])
def test_a_malformed_data_is_400_without_a_kms_call(kms, provider, op, data):
    event = {"operation": op, "data": data, "grant": _grant(kms)}
    kms.calls.clear()
    result = _handler(provider)(event, ALIAS)
    assert result == {"statusCode": 400, "error": "bad_request"}
    assert kms.calls == []
    assert _sends(provider) == 0


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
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
        yield boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)


def _state() -> SocialAgentState:
    return SocialAgentState(
        SocialAgentConfig(
            agent_runtime_arn="arn:aws:bedrock-agentcore:::runtime/x",
            memory_id="mem-x",
            provider="eum_social",
            phone_number_id="ph-id",
            region="us-east-1",
            _state_table_name=TABLE,
        )
    )


def test_a_top_level_schedule_id_and_source_are_ignored(kms, provider, table):
    # Read as a schedule's firing, the send would write a firing record and a
    # second one would answer "duplicate"; through the alias both are sends.
    handler = _handler(provider, _state())
    extra = {
        "source": "socialagent",
        "schedule_id": f"{DIGITS}-send_text-abcd1234",
        "scheduled_time": "2026-10-30T09:00:00Z",
    }
    for _ in range(2):
        result = handler(_event("send_text", _grant(kms), **extra), ALIAS)
        assert result == {"statusCode": 200, "body": "ok"}
    assert provider.send_text.await_count == 2
    assert table.scan()["Items"] == []


# ── KMS failures ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("error", ["ThrottlingException", "connection"])
def test_a_kms_failure_is_tried_twice_then_refused(kms, provider, caplog, error):
    token = _grant(kms)
    failing = _verifier(kms, FakeKms(error=error))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        result = _handler(provider)(_event("send_text", token), ALIAS)
    assert result == {"statusCode": 403, "body": "refused"}
    assert failing.calls == ["decrypt", "decrypt"]
    assert _sends(provider) == 0
    assert len(_records(caplog, logging.ERROR)) == 1
    assert token not in caplog.text


class FlakyKms(FakeKms):
    """Throttled on the first Decrypt only."""

    def decrypt(self, CiphertextBlob, KeyId=None, EncryptionContext=None):
        self.error = "ThrottlingException" if not self.calls else None
        return super().decrypt(CiphertextBlob, KeyId, EncryptionContext)


def test_a_kms_failure_that_clears_on_the_second_try_sends(kms, provider):
    token = _grant(kms)
    flaky = _verifier(kms, FlakyKms())
    result = _handler(provider)(_event("send_text", token), ALIAS)
    assert result == {"statusCode": 200, "body": "ok"}
    assert flaky.calls == ["decrypt", "decrypt"]


# ── Not through the alias ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "context",
    [None, FakeContext(FUNCTION)],
    ids=["no-context", "unqualified"],
)
def test_an_unqualified_invocation_needs_no_grant(kms, provider, context):
    result = _handler(provider)(_event("send_text"), context)
    assert result == {"statusCode": 200, "body": "ok"}
    assert kms.calls == []


@pytest.mark.parametrize("qualifier", ["$LATEST", "x", "1", "RUNTIME"])
def test_any_qualified_invocation_needs_a_grant(kms, provider, qualifier):
    """A version or an alias other than ``runtime``, ``$LATEST`` included, is
    held to the same grant check as the alias the runtime calls."""
    context = FakeContext(f"{FUNCTION}:{qualifier}")
    assert _handler(provider)(_event("send_text"), context) == {
        "statusCode": 403,
        "body": "refused",
    }
    assert _sends(provider) == 0
    sent = _handler(provider)(_event("send_text", _grant(kms)), context)
    assert sent == {"statusCode": 200, "body": "ok"}


def test_a_function_named_runtime_is_not_a_qualified_invocation(kms, provider):
    # Only the eighth field is a qualifier.
    context = FakeContext("arn:aws:lambda:us-east-1:123456789012:function:runtime")
    assert _handler(provider)(_event("send_text"), context)["statusCode"] == 200

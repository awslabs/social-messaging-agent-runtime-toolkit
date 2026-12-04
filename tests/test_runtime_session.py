# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The AgentCore Runtime session id holds no phone number (#216).

AgentCore records the ``runtimeSessionId`` on every span of a turn, in the
OpenTelemetry baggage of the agent's AWS calls and in the runtime's own log
lines, none of which the SDK masks. So the id is a keyed hash of the number in
letters only, and a Lambda that cannot read the key starts no turn rather than
fall back to an id that holds the number.

conftest.py gives every test a fixed key; the tests that read the key from
Secrets Manager set the cache back to None first.
"""

from __future__ import annotations

import hashlib
import hmac
import re

import pytest
from botocore.exceptions import ClientError

from socialagent import runtime_session
from socialagent.config import RuntimeSessionConfig
from socialagent.constants import DEV_MODE_VALUE, SCHEDULED_SESSION_PREFIX
from socialagent.runtime_session import RuntimeSessionKeyError, runtime_session_id
from socialagent.utils.phone import mask_phone

PHONE = "+525555550100"
OTHER_PHONE = "+525555550199"
# A generated schedule id holds the number, as scheduler.schedule makes them.
SCHEDULE_ID = "525555550100-invoke_agent-abcd1234"
SECRET_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-bot-runtime-session-key-AbCdEf"  # pragma: allowlist secret
KEY = "k" * 48  # pragma: allowlist secret
AGENTCORE_MIN, AGENTCORE_RETURNED_MAX = 33, 100
# Written out here, apart from the module, so a change there shows.
HEX_TO_LETTERS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")


class FakeSecretsManager:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.response: dict = {"SecretString": KEY}
        self.error: Exception | None = None

    def get_secret_value(self, **kwargs) -> dict:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch):
    """The key read from a fake Secrets Manager, with nothing cached yet."""
    monkeypatch.setattr(runtime_session, "_cached_key", None)
    monkeypatch.setenv("RUNTIME_SESSION_KEY_SECRET_ARN", SECRET_ARN)
    fake = FakeSecretsManager()
    clients = []

    def client(service, region_name=None, config=None):
        clients.append((service, region_name, config))
        return fake

    monkeypatch.setattr(runtime_session.boto3, "client", client)
    return fake, clients


def _client_error(code: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": f"{code} for {PHONE}"}}, "GetSecretValue"
    )


def test_one_number_gets_one_id_however_whatsapp_writes_it():
    assert runtime_session_id(PHONE) == runtime_session_id(PHONE)
    assert runtime_session_id("+5215555550100") == runtime_session_id(PHONE)
    assert runtime_session_id("525555550100") == runtime_session_id(PHONE)


@pytest.mark.parametrize(
    "build, pattern",
    [
        (lambda: runtime_session_id(PHONE), r"whatsapp-session-conversation-[a-p]{32}"),
        (
            lambda: runtime_session_id(PHONE, schedule_id=SCHEDULE_ID),
            r"scheduled-task-[a-p]{32}",
        ),
    ],
    ids=["conversation", "scheduled task"],
)
def test_the_id_is_a_prefix_and_letters_with_no_digit(build, pattern):
    session = build()
    assert re.fullmatch(pattern, session), session
    assert not re.search(r"\d", session), session
    assert AGENTCORE_MIN <= len(session) <= AGENTCORE_RETURNED_MAX


def test_a_task_id_has_the_prefix_the_grant_and_the_tools_read():
    task = runtime_session_id(PHONE, schedule_id=SCHEDULE_ID)
    assert task.startswith(SCHEDULED_SESSION_PREFIX)
    assert not runtime_session_id(PHONE).startswith(SCHEDULED_SESSION_PREFIX)


def test_two_numbers_get_two_ids_and_a_task_is_not_the_conversation():
    assert runtime_session_id(PHONE) != runtime_session_id(OTHER_PHONE)
    conversation = runtime_session_id(PHONE).rsplit("-", 1)[1]
    task = runtime_session_id(PHONE, schedule_id=SCHEDULE_ID).rsplit("-", 1)[1]
    assert conversation != task


def test_a_task_id_covers_the_number_and_the_schedule_id():
    assert runtime_session_id(PHONE, schedule_id="s-1") != runtime_session_id(
        PHONE, schedule_id="s-2"
    )
    assert runtime_session_id(PHONE, schedule_id="s-1") != runtime_session_id(
        OTHER_PHONE, schedule_id="s-1"
    )


def test_the_id_depends_on_the_key(monkeypatch):
    """Without the key, nobody can rebuild a user's id from their number."""
    before = runtime_session_id(PHONE)
    unkeyed = hashlib.sha256(b"conversation\n525555550100").hexdigest()[:32]
    letters = unkeyed.translate(HEX_TO_LETTERS)
    assert before != "whatsapp-session-conversation-" + letters
    monkeypatch.setattr(runtime_session, "_cached_key", b"another-key-" * 4)
    assert runtime_session_id(PHONE) != before


def test_the_format_does_not_change_by_accident():
    """A new format moves every user to a new runtime session, so it must be
    deliberate. These are HMAC-SHA256 under conftest's key, its first 32 hex
    digits written a to p, computed apart from the module."""
    assert (
        runtime_session_id("+15555550100")
        == "whatsapp-session-conversation-gmallmkljldbigndcaephepbenledffp"
    )
    assert (
        runtime_session_id(
            "+15555550100", schedule_id="15555550100-invoke_agent-abcd1234"
        )
        == "scheduled-task-jhekcohbfceniaibjjdhbaknljmbmemm"
    )


def test_the_key_is_read_once_from_the_secret_the_variable_names(secrets):
    fake, clients = secrets
    runtime_session_id(PHONE)
    runtime_session_id(OTHER_PHONE)
    runtime_session_id(PHONE, schedule_id=SCHEDULE_ID)

    assert fake.calls == [{"SecretId": SECRET_ARN}]
    ((service, region, config),) = clients
    assert (service, region) == ("secretsmanager", "us-east-1")
    # A slow Secrets Manager costs the turn seconds, not botocore's 60 s a try.
    assert (config.connect_timeout, config.read_timeout) == (2, 2)
    assert config.retries == {"max_attempts": 2, "mode": "standard"}


def test_the_key_is_the_secret_string_itself(secrets):
    """Terraform stores the bare random_password, not JSON around it."""
    mac = hmac.new(KEY.encode(), b"conversation\n525555550100", hashlib.sha256)
    letters = mac.hexdigest()[:32].translate(HEX_TO_LETTERS)
    assert runtime_session_id(PHONE) == "whatsapp-session-conversation-" + letters


def test_a_failed_read_is_not_kept(secrets):
    """The first turns after a deploy can be denied while IAM catches up; the
    next turn must read again, not fail for the life of the process."""
    fake, _ = secrets
    fake.error = _client_error("AccessDeniedException")
    with pytest.raises(RuntimeSessionKeyError):
        runtime_session_id(PHONE)

    fake.error = None
    assert runtime_session_id(PHONE).startswith("whatsapp-session-conversation-")
    assert len(fake.calls) == 2


@pytest.mark.parametrize(
    "failure",
    ["unset", "not_an_arn", "throttled", "no_connection", "binary_only", "short_key"],
)
def test_it_never_falls_back_to_an_id_with_the_number(secrets, monkeypatch, failure):
    """Every way the key cannot be had raises one error, whose text holds no
    digit of the number, no key, and no AWS error code: the webhook reads
    ``ThrottlingException`` and ``ValidationException`` in an error's text as
    AgentCore's."""
    fake, _ = secrets
    if failure == "unset":
        monkeypatch.delenv("RUNTIME_SESSION_KEY_SECRET_ARN")
    elif failure == "not_an_arn":
        monkeypatch.setenv("RUNTIME_SESSION_KEY_SECRET_ARN", "dev-bot-runtime-key")
    elif failure == "throttled":
        fake.error = _client_error("ThrottlingException")
    elif failure == "no_connection":
        fake.error = ConnectionError(f"no route to secretsmanager for {PHONE}")
    elif failure == "binary_only":
        fake.response = {"SecretBinary": KEY.encode()}
    else:
        fake.response = {"SecretString": "k" * 31}

    with pytest.raises(RuntimeSessionKeyError) as raised:
        runtime_session_id(PHONE)

    text = str(raised.value)
    assert not re.search(r"\d{4}", text), text
    assert "kkkk" not in text
    assert "ThrottlingException" not in text and "ValidationException" not in text
    assert runtime_session._cached_key is None


def test_socialagent_dev_needs_no_key(secrets, monkeypatch):
    """The dev REPL has no stack secret: a key made for the process names the
    session, so a dev turn that reaches a deployed runtime (``--cloud``) holds
    no number, and a later process names it anew, so a dev id is never one a
    deployed webhook or another developer could rebuild."""
    fake, clients = secrets
    monkeypatch.setenv("RUNTIME_SESSION_KEY_SECRET_ARN", DEV_MODE_VALUE)
    first = runtime_session_id(PHONE, schedule_id=SCHEDULE_ID)
    assert runtime_session_id(PHONE, schedule_id=SCHEDULE_ID) == first
    assert re.fullmatch(r"scheduled-task-[a-p]{32}", first), first
    assert fake.calls == [] and clients == []

    monkeypatch.setattr(runtime_session, "_cached_key", None)
    assert runtime_session_id(PHONE, schedule_id=SCHEDULE_ID) != first


@pytest.mark.parametrize("phone", ["+", "", None])
def test_a_phone_with_no_digits_has_no_id_and_reads_no_key(secrets, phone):
    fake, _ = secrets
    with pytest.raises(ValueError):
        runtime_session_id(phone)
    assert fake.calls == []


def test_mask_phone_leaves_the_id_whole():
    """An operator reads the id in the Lambda's log line next to the masked
    number, and copies it into stop-runtime-session."""
    for session in (
        runtime_session_id(PHONE),
        runtime_session_id(PHONE, schedule_id=SCHEDULE_ID),
    ):
        assert mask_phone(session) == session


def test_the_config_reads_the_variable_terraform_sets(monkeypatch):
    monkeypatch.setenv("RUNTIME_SESSION_KEY_SECRET_ARN", SECRET_ARN)
    assert RuntimeSessionConfig.from_env().key_secret_arn == SECRET_ARN
    monkeypatch.delenv("RUNTIME_SESSION_KEY_SECRET_ARN")
    assert RuntimeSessionConfig.from_env().key_secret_arn == ""

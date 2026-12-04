# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""invoke_runtime mints a recipient grant for the turn's phone.

Every agent turn a Lambda starts goes through invoke_runtime, so the grant is
minted in one place and a project-owned caller (personal-assistant's scheduled
task) needs no change. A grant that cannot be minted must not stop the turn or
look like a runtime failure: the turn runs without one and its direct sends are
refused later, at the notification Lambda.
"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

from socialagent.constants import SCHEDULED_SESSION_PREFIX
from socialagent.grants import verify_grant
from socialagent.handlers import runtime_call
from socialagent.runtime_session import runtime_session_id
from tests.test_recipient_grant import KEY_ARN, FakeKms

REPO_ROOT = Path(__file__).resolve().parents[1]
PHONE = "+525555550100"
RUNTIME_ARN = (
    "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/dev_acme_runtime-abc"
)


class FakeRuntimeClient:
    def __init__(self):
        self.calls = []

    def invoke_agent_runtime(self, **kwargs):
        self.calls.append(kwargs)
        return {"response": json.dumps({"result": "ok"}).encode()}


@pytest.fixture
def wired(monkeypatch):
    """invoke_runtime with a fake runtime client and a fake KMS behind the grant key."""
    monkeypatch.setenv("RECIPIENT_GRANT_KEY_ARN", KEY_ARN)
    runtime, kms = FakeRuntimeClient(), FakeKms()
    configs = []

    def fake_client(service, region_name=None, config=None):
        if service == "kms":
            return kms
        configs.append(config)
        return runtime

    monkeypatch.setattr(runtime_call.boto3, "client", fake_client)
    monkeypatch.setattr("socialagent.grants.boto3.client", fake_client)
    return runtime, kms, configs


def _payload():
    return {
        "phone": PHONE,
        "prompt": "hi",
        "socialagent": {"version": 1, "memory_id": "m"},
    }


def _sent(runtime):
    return json.loads(runtime.calls[-1]["payload"])


def test_invoke_runtime_sends_a_verifiable_grant(wired):
    runtime, kms, _ = wired
    runtime_call.invoke_runtime(
        RUNTIME_ARN,
        "whatsapp-session-conversation-525555550100",
        _payload(),
        "us-east-1",
    )
    grant = _sent(runtime)["socialagent"]["grant"]
    claims = verify_grant(grant, phone=PHONE, kms_client=kms)
    assert claims["src"] == "conversation"


def test_scheduled_session_gets_scheduled_source(wired):
    runtime, kms, _ = wired
    session = f"{SCHEDULED_SESSION_PREFIX}525555550100-scheduled-abc"
    runtime_call.invoke_runtime(RUNTIME_ARN, session, _payload(), "us-east-1")
    assert (
        verify_grant(
            _sent(runtime)["socialagent"]["grant"], phone=PHONE, kms_client=kms
        )["src"]
        == "scheduled"
    )


@pytest.mark.parametrize(
    "schedule_id, source", [(None, "conversation"), ("s-1", "scheduled")]
)
def test_the_hashed_session_ids_get_the_grant_source_of_their_kind(
    wired, schedule_id, source
):
    """runtime_session keeps the task prefix, so a task's grant is still
    ``scheduled`` and the schedule op still refuses it."""
    runtime, kms, _ = wired
    session = runtime_session_id(PHONE, schedule_id=schedule_id)
    runtime_call.invoke_runtime(RUNTIME_ARN, session, _payload(), "us-east-1")
    assert runtime.calls[-1]["runtimeSessionId"] == session
    grant = _sent(runtime)["socialagent"]["grant"]
    assert verify_grant(grant, phone=PHONE, kms_client=kms)["src"] == source


@pytest.fixture
def plain_records():
    """Records as the call site writes them, with no masking factory.

    Importing ``socialagent`` installed one for the whole run, and it would cut
    a number in the line whatever invoke_runtime passed.
    """
    installed = logging.getLogRecordFactory()
    logging.setLogRecordFactory(logging.LogRecord)
    yield
    logging.setLogRecordFactory(installed)


def test_each_try_logs_the_session_an_operator_stops(wired, caplog, plain_records):
    """The id holds no number, so the line names it whole beside the masked
    phone, and stop-runtime-session takes it from there."""
    session = runtime_session_id(PHONE)
    with caplog.at_level(logging.INFO, logger=runtime_call.__name__):
        runtime_call.invoke_runtime(RUNTIME_ARN, session, _payload(), "us-east-1")
    assert f"AgentCore session for +...0100: {session}" in caplog.messages
    assert "5550100" not in caplog.text


def test_a_session_id_that_holds_a_number_is_logged_cut(wired, caplog, plain_records):
    """An event handler names its turn's session itself, so the line masks the
    id as well: one built from the number logs only its last four digits, and
    AgentCore still gets it as passed."""
    runtime, _, _ = wired
    session = "order-followup-525555550100-session"
    with caplog.at_level(logging.INFO, logger=runtime_call.__name__):
        runtime_call.invoke_runtime(RUNTIME_ARN, session, _payload(), "us-east-1")
    assert (
        "AgentCore session for +...0100: order-followup-...0100-session"
        in caplog.messages
    )
    assert "5550100" not in caplog.text
    assert runtime.calls[-1]["runtimeSessionId"] == session


def test_grant_source_keyword(wired):
    runtime, kms, _ = wired
    runtime_call.invoke_runtime(
        RUNTIME_ARN, "my-own-job-1", _payload(), "us-east-1", grant_source="scheduled"
    )
    assert (
        verify_grant(
            _sent(runtime)["socialagent"]["grant"], phone=PHONE, kms_client=kms
        )["src"]
        == "scheduled"
    )


def test_caller_payload_is_not_mutated(wired):
    payload = _payload()
    before = json.dumps(payload, sort_keys=True)
    runtime_call.invoke_runtime(RUNTIME_ARN, "s", payload, "us-east-1")
    assert json.dumps(payload, sort_keys=True) == before


@pytest.mark.parametrize(
    "failure",
    ["no_key", "throttled", "no_connection", "read_timeout", "other"],
)
def test_mint_failure_logs_and_invokes_without_grant(
    wired, monkeypatch, caplog, failure
):
    runtime, kms, _ = wired
    if failure == "no_key":
        monkeypatch.setenv("RECIPIENT_GRANT_KEY_ARN", "")
    else:

        def broken(**_):
            if failure == "throttled":
                raise ClientError(
                    {"Error": {"Code": "ThrottlingException", "Message": "x"}},
                    "Encrypt",
                )
            if failure == "no_connection":
                raise EndpointConnectionError(
                    endpoint_url="https://kms.us-east-1.amazonaws.com"
                )
            if failure == "read_timeout":
                raise ReadTimeoutError(
                    endpoint_url="https://kms.us-east-1.amazonaws.com"
                )
            raise RuntimeError("unexpected")

        monkeypatch.setattr(kms, "encrypt", broken)
    with caplog.at_level(logging.ERROR, logger=runtime_call.__name__):
        result = runtime_call.invoke_runtime(RUNTIME_ARN, "s", _payload(), "us-east-1")
    assert result == {"result": "ok"}
    assert "grant" not in _sent(runtime)["socialagent"]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "5555550100" not in errors[0].getMessage()


def test_mint_time_comes_off_read_timeout(wired, monkeypatch):
    runtime, _, configs = wired
    clock = iter([100.0, 103.0])
    monkeypatch.setattr(runtime_call.time, "monotonic", lambda: next(clock))
    runtime_call.invoke_runtime(
        RUNTIME_ARN, "s", _payload(), "us-east-1", read_timeout=50.0
    )
    assert configs[-1].read_timeout == pytest.approx(47.0)


def _calls_invoke_runtime(path: Path) -> bool:
    tree = ast.parse(path.read_text())
    imported = any(
        isinstance(n, ast.ImportFrom)
        and n.module == "socialagent.handlers.runtime_call"
        and any(a.name == "invoke_runtime" for a in n.names)
        for n in ast.walk(tree)
    )
    called = any(
        isinstance(n, ast.Call) and getattr(n.func, "id", None) == "invoke_runtime"
        for n in ast.walk(tree)
    )
    return imported and called


@pytest.mark.parametrize(
    "path",
    [
        "src/socialagent/handlers/webhook.py",
        "blueprints/personal-assistant/handlers/scheduler.py",
    ],
)
def test_every_turn_starter_goes_through_invoke_runtime(path):
    """The webhook (direct and buffered turns) and personal-assistant's scheduled
    task start turns only through invoke_runtime, where the grant is minted; a
    direct bedrock-agentcore call there would skip it."""
    file = REPO_ROOT / path
    assert _calls_invoke_runtime(file), path
    assert "invoke_agent_runtime(" not in file.read_text(), path


@pytest.mark.parametrize(
    "path",
    [
        "src/socialagent/handlers/webhook.py",
        "blueprints/personal-assistant/handlers/scheduler.py",
    ],
)
def test_every_turn_starter_builds_its_session_with_runtime_session_id(path):
    """AgentCore records the runtime session id on every span (#216), so both
    turn starters name it with the one builder whose ids hold no number. The
    webhook's and the task's own tests check the id each one sends."""
    tree = ast.parse((REPO_ROOT / path).read_text())
    imported = any(
        isinstance(n, ast.ImportFrom)
        and n.module == "socialagent.runtime_session"
        and any(a.name == "runtime_session_id" for a in n.names)
        for n in ast.walk(tree)
    )
    called = any(
        isinstance(n, ast.Call) and getattr(n.func, "id", None) == "runtime_session_id"
        for n in ast.walk(tree)
    )
    assert imported and called, path

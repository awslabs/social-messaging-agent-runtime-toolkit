# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The webhook runs each turn in a runtime session whose id holds no number (#216).

AgentCore records the ``runtimeSessionId`` on every span of the turn and in the
baggage of the agent's AWS calls, so the webhook passes the keyed hash from
``socialagent.runtime_session``. The payload's AgentCore Memory session and
actor ids stay as they were: they key the conversation history and the admin
console. A webhook that cannot read the key answers with the generic error,
starts no turn, and logs that it could not read the key, not an AgentCore
failure.
"""

from __future__ import annotations

import json
import logging
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError

import socialagent.handlers.webhook as webhook
from socialagent import runtime_session
from socialagent.buffer import FlushDecision
from socialagent.config import SocialAgentConfig
from socialagent.constants import DEFAULT_ERRORS
from socialagent.runtime_session import runtime_session_id
from socialagent.types import MessageType
from socialagent.utils.phone import actor_id_for_phone, session_id_for_phone

PHONE = "+525555550100"
SECRET_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-bot-runtime-session-key-AbCdEf"  # pragma: allowlist secret


def _config(**kwargs) -> SocialAgentConfig:
    return SocialAgentConfig(
        agent_runtime_arn="arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/a",
        memory_id="mem-x",
        provider="eum_social",
        phone_number_id="ph-x",
        **kwargs,
    )


def _provider(sender: str = PHONE) -> MagicMock:
    p = MagicMock()
    p.parse_webhook = AsyncMock(
        return_value=MagicMock(
            id="wamid.1", sender=sender, type=MessageType.TEXT, text="Hola"
        )
    )
    p.send_typing = AsyncMock()
    p.send_text = AsyncMock()
    p.send_message = AsyncMock()
    return p


def _turn(provider: MagicMock, event: dict | None = None, **config) -> MagicMock:
    """Run the webhook on one message and return the patched runtime call."""
    with patch.object(webhook, "_invoke_runtime", return_value=("ok", [])) as invoke:
        webhook.make_webhook_handler(_config(**config), provider)(event or {"e": 1})
    return invoke


def test_the_runtime_gets_the_hashed_session_and_memory_keeps_its_ids():
    invoke = _turn(_provider())

    invoke.assert_called_once()
    session, payload = invoke.call_args.args[1], invoke.call_args.args[2]
    assert session == runtime_session_id(PHONE)
    assert not re.search(r"\d", session), session
    assert payload["socialagent"]["session_id"] == session_id_for_phone(PHONE)
    assert payload["socialagent"]["actor_id"] == actor_id_for_phone(PHONE)


def test_a_buffered_flush_and_an_immediate_message_share_one_runtime_session():
    """AgentCore runs one session's turns in order, so both paths for one user,
    however WhatsApp writes the number, must name the same session."""
    immediate = _turn(_provider(sender="+5215555550100"))

    decision = FlushDecision(
        True, "window_elapsed", [{"type": "text", "text": "hola", "message_id": "w1"}]
    )
    buffer = MagicMock()
    buffer.is_enabled = MagicMock(return_value=True)
    buffer.should_flush = AsyncMock(return_value=decision)
    buffer.clear = AsyncMock()
    buffer.clear_flushed = AsyncMock()
    flush_event = {
        "Records": [
            {"eventSource": "aws:sqs", "body": json.dumps({"phone": PHONE, "seq": 1})}
        ]
    }
    with patch.object(webhook, "MessageBuffer", return_value=buffer):
        flushed = _turn(
            _provider(),
            flush_event,
            message_buffering_enabled=True,
            _state_table_name="t",
        )

    assert immediate.call_args.args[1] == flushed.call_args.args[1]
    assert flushed.call_args.args[1] == runtime_session_id(PHONE)


@pytest.fixture
def unread_key(monkeypatch):
    """No key cached, so the webhook reads it from a fake Secrets Manager."""
    monkeypatch.setattr(runtime_session, "_cached_key", None)
    monkeypatch.setenv("RUNTIME_SESSION_KEY_SECRET_ARN", SECRET_ARN)
    secrets = MagicMock()

    def client(service, **_):
        assert service == "secretsmanager", service
        return secrets

    monkeypatch.setattr(runtime_session.boto3, "client", client)
    return secrets


def test_a_webhook_without_the_key_answers_with_the_generic_error(
    unread_key, monkeypatch
):
    monkeypatch.delenv("RUNTIME_SESSION_KEY_SECRET_ARN")
    provider = _provider()
    invoke = _turn(provider)

    invoke.assert_not_called()
    unread_key.get_secret_value.assert_not_called()
    provider.send_text.assert_awaited_once_with(PHONE, DEFAULT_ERRORS["generic"])


def test_an_unread_key_is_logged_as_the_key_not_as_agentcore(unread_key, caplog):
    """The turn never reached AgentCore, so the line must not send on-call
    there: it names the key, with the read's failure in its traceback."""
    unread_key.get_secret_value.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
        "GetSecretValue",
    )
    provider = _provider()
    with caplog.at_level(logging.INFO):
        invoke = _turn(provider)

    invoke.assert_not_called()
    provider.send_text.assert_awaited_once_with(PHONE, DEFAULT_ERRORS["generic"])
    provider.send_message.assert_not_awaited()
    [record] = [
        r for r in caplog.records if r.getMessage().startswith("Runtime session key")
    ]
    assert record.getMessage() == "Runtime session key unavailable for +...0100"
    assert record.levelno == logging.ERROR
    assert "RuntimeSessionKeyError" in (record.exc_text or "")
    assert "AccessDeniedException" in (record.exc_text or "")
    assert "AgentCore invocation failed" not in caplog.text


def test_a_throttled_key_read_is_not_read_as_agentcore_throttling(unread_key, caplog):
    """The webhook picks its reply to AgentCore's errors by their text, so a
    Secrets Manager ThrottlingException, the key's failure, must not send the
    "too many messages" reply, which tells the user AgentCore is busy."""
    unread_key.get_secret_value.side_effect = ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": f"slow down {PHONE}"}},
        "GetSecretValue",
    )
    provider = _provider()
    with caplog.at_level(logging.INFO):
        invoke = _turn(provider)

    invoke.assert_not_called()
    provider.send_text.assert_awaited_once_with(PHONE, DEFAULT_ERRORS["generic"])
    assert "AgentCore throttled" not in caplog.text
    assert "RuntimeSessionKeyError" in caplog.text
    assert "5555550100" not in caplog.text

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The webhook Lambda runs each inbound WhatsApp message id at most once.

SNS delivers at least once, and Lambda's async queue can hand one event to the
function twice. The handler claims the message id in the state table before it
rate-limits, types or ingests, so a repeated delivery is dropped and sends
nothing. The claim stays after a turn the user was told failed (the runtime may
still be running it) and is released only when an exception escapes the
handler, so the event can be redriven from the DLQ.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from socialagent.buffer import IngestResult
from socialagent.config import SocialAgentConfig
from socialagent.handlers.webhook import make_webhook_handler
from socialagent.state.table import SocialAgentState
from socialagent.types import InboundMessage, MessageType

TABLE = "dev-bot-state"
PHONE = "+525555550100"
DIGITS = "5555550100"
LOGGER = "socialagent.handlers.webhook"


def _config(table_name: str = TABLE, **kwargs) -> SocialAgentConfig:
    return SocialAgentConfig(
        agent_runtime_arn="arn:aws:bedrock-agentcore:::runtime/x",
        memory_id="mem-x",
        provider="eum_social",
        phone_number_id="ph-id",
        region="us-east-1",
        outbound_gap_seconds=0,
        _state_table_name=table_name,
        **kwargs,
    )


def _inbound(message_id: str = "wamid.AAA") -> InboundMessage:
    return InboundMessage(
        id=message_id,
        sender=PHONE,
        timestamp=datetime.now(timezone.utc),
        type=MessageType.TEXT,
        text="Hola",
    )


def _provider(*message_ids: str) -> MagicMock:
    """A provider whose successive deliveries parse to the given message ids."""
    p = MagicMock()
    p.parse_webhook = AsyncMock(side_effect=[_inbound(i) for i in message_ids])
    p.send_typing = AsyncMock()
    p.send_text = AsyncMock(return_value="m1")
    p.send_message = AsyncMock()
    p.send_template = AsyncMock()
    return p


@pytest.fixture
def table(monkeypatch):
    """A state table with the stack's key schema, in moto."""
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


def _claims(table) -> list[dict]:
    return [i for i in table.scan()["Items"] if i["sk"].startswith("claim#")]


def _runtime(reply: str = "Reply"):
    return patch(
        "socialagent.handlers.webhook._invoke_runtime",
        return_value=(reply, []),
    )


# ── a repeated delivery runs nothing ──────────────────────────────────────────


def test_the_same_message_id_runs_one_turn(table):
    p = _provider("wamid.AAA", "wamid.AAA")
    handler = make_webhook_handler(_config(), p)
    with _runtime() as runtime:
        first = handler({"e": 1})
        second = handler({"e": 1})
    assert first["body"] == "ok"
    assert second == {"statusCode": 200, "body": "duplicate"}
    assert runtime.call_count == 1
    assert p.send_text.await_count == 1


def test_a_repeated_delivery_sends_no_typing_indicator(table):
    p = _provider("wamid.AAA", "wamid.AAA")
    handler = make_webhook_handler(_config(), p)
    with _runtime():
        handler({"e": 1})
        handler({"e": 1})
    assert p.send_typing.call_count == 1


def test_a_repeated_delivery_is_logged_without_the_number(table, caplog):
    p = _provider("wamid.AAA", "wamid.AAA")
    handler = make_webhook_handler(_config(), p)
    with _runtime(), caplog.at_level(logging.INFO, logger=LOGGER):
        handler({"e": 1})
        caplog.clear()
        handler({"e": 1})
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "+...0100" in caplog.text
    assert DIGITS not in caplog.text


def test_different_message_ids_each_run(table):
    p = _provider("wamid.AAA", "wamid.BBB")
    handler = make_webhook_handler(_config(), p)
    with _runtime() as runtime:
        first = handler({"e": 1})
        second = handler({"e": 1})
    assert (first["body"], second["body"]) == ("ok", "ok")
    assert runtime.call_count == 2
    assert p.send_text.await_count == 2


def test_a_repeated_buffered_text_is_not_ingested_twice(table):
    buf = MagicMock()
    buf.is_enabled = MagicMock(return_value=True)
    buf.ingest_text = AsyncMock(return_value=IngestResult(seq=1, flush_now=False))
    p = _provider("wamid.AAA", "wamid.AAA")
    cfg = _config(message_buffering_enabled=True)
    with (
        patch("socialagent.handlers.webhook.MessageBuffer", return_value=buf),
        patch("socialagent.handlers.webhook.send_flush", new=AsyncMock()) as flush,
    ):
        handler = make_webhook_handler(cfg, p)
        first = handler({"e": 1})
        second = handler({"e": 1})
    assert first["body"] == "buffered"
    assert second["body"] == "duplicate"
    assert buf.ingest_text.await_count == 1
    assert flush.await_count == 1


# ── what the claim looks like ─────────────────────────────────────────────────


def test_the_claim_is_keyed_by_sender_and_kept_for_two_days(table):
    p = _provider("wamid.AAA")
    with _runtime():
        make_webhook_handler(_config(), p)({"e": 1})
    (item,) = _claims(table)
    assert item["pk"] == PHONE
    assert item["sk"].endswith("wamid.AAA")
    assert 47 * 3600 < int(item["ttl"]) - time.time() <= 48 * 3600


def test_the_claim_name_does_not_collide_with_the_agent_side_msg_claim(table):
    """docs/state.md has an agent claim ``msg-{id}`` in the same ``claim#`` items.

    If the webhook used that name, every agent that follows the docs would see
    its own claim already taken and drop each message.
    """
    p = _provider("wamid.AAA")
    with _runtime():
        make_webhook_handler(_config(), p)({"e": 1})
    (item,) = _claims(table)
    assert item["sk"] != "claim#msg-wamid.AAA"
    state = SocialAgentState(_config())
    assert asyncio_run(state.claim_once(PHONE, "msg-wamid.AAA")) is True


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


def test_a_message_without_an_id_runs_and_claims_nothing(table):
    p = _provider("", "")
    handler = make_webhook_handler(_config(), p)
    with _runtime() as runtime:
        handler({"e": 1})
        handler({"e": 1})
    assert runtime.call_count == 2
    assert _claims(table) == []


# ── failure: when the claim stays, when it goes ───────────────────────────────


def test_an_exception_that_escapes_releases_the_claim(table):
    p = _provider("wamid.AAA", "wamid.AAA", "wamid.AAA")
    calls = []

    async def after_invoke(_message, response):
        calls.append(response)
        if len(calls) == 1:
            raise RuntimeError("hook failed")
        return response

    handler = make_webhook_handler(_config(), p, after_invoke=after_invoke)
    with _runtime() as runtime:
        with pytest.raises(RuntimeError, match="hook failed"):
            handler({"e": 1})
        assert _claims(table) == []
        redelivered = handler({"e": 1})
        repeated = handler({"e": 1})
    assert redelivered["body"] == "ok"
    assert repeated["body"] == "duplicate"
    assert runtime.call_count == 2


def test_a_release_that_fails_does_not_hide_the_exception(table, caplog):
    p = _provider("wamid.AAA")

    async def after_invoke(_message, _response):
        raise RuntimeError("hook failed")

    handler = make_webhook_handler(_config(), p, after_invoke=after_invoke)
    boom = ClientError({"Error": {"Code": "AccessDenied"}}, "BatchWriteItem")
    with (
        _runtime(),
        patch.object(SocialAgentState, "release_claim", AsyncMock(side_effect=boom)),
        caplog.at_level(logging.WARNING, logger=LOGGER),
        pytest.raises(RuntimeError, match="hook failed"),
    ):
        handler({"e": 1})
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_a_runtime_failure_told_to_the_user_keeps_the_claim(table):
    """The user got the error text and the event returned 200, so nothing
    redrives it; the runtime may still be working on the turn, so a repeated
    delivery must not start it again."""
    p = _provider("wamid.AAA", "wamid.AAA")
    handler = make_webhook_handler(_config(), p)
    with patch(
        "socialagent.handlers.webhook._invoke_runtime",
        side_effect=RuntimeError("boom"),
    ) as runtime:
        first = handler({"e": 1})
        second = handler({"e": 1})
    assert first["body"] == "ok"
    assert second["body"] == "duplicate"
    assert runtime.call_count == 1
    assert len(_claims(table)) == 1
    assert p.send_text.await_count == 1


# ── no table, or a table that errors: run unprotected ─────────────────────────


def test_without_a_table_the_message_runs_and_one_warning_is_logged(caplog):
    p = _provider("wamid.AAA", "wamid.AAA")
    handler = make_webhook_handler(_config(""), p)
    with _runtime() as runtime, caplog.at_level(logging.WARNING, logger=LOGGER):
        first = handler({"e": 1})
        second = handler({"e": 1})
    assert (first["body"], second["body"]) == ("ok", "ok")
    assert runtime.call_count == 2
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "STATE_TABLE_NAME" in warnings[0].getMessage()


def test_a_dynamodb_error_runs_the_turn_and_logs_no_number(caplog):
    p = _provider("wamid.AAA")
    err = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": PHONE}},
        "PutItem",
    )
    with (
        _runtime() as runtime,
        patch.object(SocialAgentState, "claim_once", AsyncMock(side_effect=err)),
        caplog.at_level(logging.WARNING, logger=LOGGER),
    ):
        result = make_webhook_handler(_config(), p)({"e": 1})
    assert result["body"] == "ok"
    assert runtime.call_count == 1
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert DIGITS not in caplog.text


# ── SocialAgentState.release_claim ────────────────────────────────────────────


def test_release_claim_deletes_through_batch_writer():
    """The webhook role has dynamodb:BatchWriteItem but not DeleteItem, so the
    delete goes through batch_writer, as the buffer's cleanup does."""
    table = MagicMock()
    with patch("socialagent.state.table.boto3.resource") as resource:
        resource.return_value.Table.return_value = table
        state = SocialAgentState(_config("my-table"))
        asyncio_run(state.release_claim(PHONE, "inbound-x"))
    batch = table.batch_writer.return_value.__enter__.return_value
    batch.delete_item.assert_called_once_with(
        Key={"pk": PHONE, "sk": "claim#inbound-x"}
    )
    table.delete_item.assert_not_called()


def test_a_released_claim_can_be_taken_again(table):
    state = SocialAgentState(_config())
    assert asyncio_run(state.claim_once(PHONE, "inbound-x")) is True
    assert asyncio_run(state.claim_once(PHONE, "inbound-x")) is False
    asyncio_run(state.release_claim(PHONE, "inbound-x"))
    assert asyncio_run(state.claim_once(PHONE, "inbound-x")) is True


def test_release_claim_without_a_table_is_a_no_op():
    with patch("socialagent.state.table.boto3.resource") as resource:
        asyncio_run(SocialAgentState(_config("")).release_claim(PHONE, "inbound-x"))
    resource.assert_not_called()

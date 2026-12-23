# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for 24-hour customer-service window tracking and ``EventContext.in_window``."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

from socialagent.app import SocialAgentApp
from socialagent.config import SocialAgentConfig
from socialagent.constants import DEV_MODE_VALUE
from socialagent.handlers.event import EventContext, make_event_handler
from socialagent.handlers.webhook import make_webhook_handler
from socialagent.providers.eum_social import EUMSocialProvider
from socialagent.state.table import SocialAgentState
from socialagent.state.window import (
    WINDOW_SECONDS,
    WINDOW_SAFETY_MARGIN_SECONDS,
    inbound_window_key,
    is_in_window,
    record_inbound_window,
)
from socialagent.types import (
    InboundMessage,
    MessageType,
    ReactionContent,
    StatusUpdate,
)


def _config(
    *,
    state_table_name: str = "state-table",
    meta_phone_number_id: str = "",
    buffer_queue_url: str = "",
    message_buffering_enabled: bool = False,
) -> SocialAgentConfig:
    return SocialAgentConfig(
        agent_runtime_arn="arn:aws:bedrock-agentcore:us-east-1:123:runtime/x",
        memory_id="mem-x",
        provider="eum_social",
        phone_number_id="ph-x",
        region="us-east-1",
        _state_table_name=state_table_name,
        meta_phone_number_id=meta_phone_number_id,
        _buffer_queue_url=buffer_queue_url,
        message_buffering_enabled=message_buffering_enabled,
    )


def _sns_text_event(
    *,
    sender: str = "525555550100",
    ts: int | None = None,
    phone_id: str = "META_PH_1",
    msg_type: str = "text",
) -> dict:
    stamp = str(int(time.time()) if ts is None else ts)
    msg: dict = {
        "from": sender,
        "id": "wamid.1",
        "timestamp": stamp,
        "type": msg_type,
    }
    if msg_type == "text":
        msg["text"] = {"body": "hola"}
    elif msg_type == "reaction":
        msg["reaction"] = {"message_id": "wamid.0", "emoji": "👍"}
    inner = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"phone_number_id": phone_id},
                            "messages": [msg],
                        }
                    }
                ]
            }
        ]
    }
    return {
        "Records": [{"Sns": {"Message": json.dumps({"whatsAppWebhookEntry": inner})}}]
    }


def _create_state_table(name: str = "state-table") -> None:
    ddb = boto3.client("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=name,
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


# ── window.py unit & DynamoDB behavior ────────────────────────────────────────


def test_inbound_window_key_uses_reserved_prefix_and_normalizes_phone():
    key_short = inbound_window_key("+525555550100")
    key_legacy_mx = inbound_window_key("+5215555550100")
    assert key_short.startswith("_inbound#")
    assert not key_short.startswith("+")
    assert key_short == key_legacy_mx


@pytest.mark.asyncio
@pytest.mark.parametrize("table_name", ["", DEV_MODE_VALUE])
async def test_unconfigured_state_is_noop_and_returns_false(table_name: str):
    state = SocialAgentState(_config(state_table_name=table_name))
    await record_inbound_window(state, "+525555550100", time.time())
    assert await is_in_window(state, "+525555550100") is False


@pytest.mark.asyncio
async def test_none_state_and_blank_phone_return_false():
    await record_inbound_window(None, "+525555550100", time.time())
    assert await is_in_window(None, "+525555550100") is False
    state = SocialAgentState(_config())
    await record_inbound_window(state, "+525555550100", "not-a-timestamp")  # type: ignore[arg-type]
    assert await is_in_window(state, "") is False
    assert await is_in_window(state, "not-a-phone") is False
    assert await is_in_window(state, None) is False  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_invalid_now_returns_false():
    fake_state = AsyncMock()
    fake_state.get = AsyncMock(return_value={"timestamp": 1_800_000_000.0})
    assert await is_in_window(fake_state, "+525555550100", now=float("nan")) is False


@pytest.mark.asyncio
async def test_window_round_trip_boundary_and_ttl_in_dynamodb():
    with mock_aws():
        _create_state_table()
        state = SocialAgentState(_config())
        t0 = 1_800_000_000.0
        await record_inbound_window(
            state,
            "+5215555550100",
            t0,
            phone_number_id="META_PH_1",
        )

        # Stored outside the user's +52... partition so list_keys/delete_prefix skip it.
        table = boto3.resource("dynamodb", region_name="us-east-1").Table("state-table")
        assert (
            table.query(KeyConditionExpression=Key("pk").eq("+525555550100"))["Items"]
            == []
        )
        item = table.get_item(
            Key={"pk": inbound_window_key("+5215555550100"), "sk": "last"}
        )["Item"]
        assert int(item["ttl"]) >= int(time.time()) + 23 * 60 * 60
        assert all(
            digits not in str(v)
            for v in item.values()
            for digits in ("5215555550100", "525555550100", "5555550100")
        )

        cutoff = t0 + WINDOW_SECONDS - WINDOW_SAFETY_MARGIN_SECONDS
        assert (
            await is_in_window(
                state, "+525555550100", phone_number_id="META_PH_1", now=t0 + 60
            )
            is True
        )
        # Slight negative clock skew still treats a just-arrived message as active.
        assert (
            await is_in_window(
                state, "+525555550100", phone_number_id="META_PH_1", now=t0 - 2
            )
            is True
        )
        assert (
            await is_in_window(
                state, "+525555550100", phone_number_id="META_PH_1", now=cutoff - 1
            )
            is True
        )
        assert (
            await is_in_window(
                state, "+525555550100", phone_number_id="META_PH_1", now=cutoff
            )
            is False
        )


@pytest.mark.asyncio
async def test_phone_number_id_mismatch_returns_false():
    with mock_aws():
        _create_state_table()
        state = SocialAgentState(_config())
        now = 1_800_000_000.0
        await record_inbound_window(
            state, "+525555550100", now, phone_number_id="OLD_ID"
        )
        assert (
            await is_in_window(
                state, "+525555550100", phone_number_id="OLD_ID", now=now + 10
            )
            is True
        )
        assert (
            await is_in_window(
                state, "+525555550100", phone_number_id="NEW_ID", now=now + 10
            )
            is False
        )
        # When configured meta_phone_number_id is unset, stored id does not reject.
        assert (
            await is_in_window(state, "+525555550100", phone_number_id="", now=now + 10)
            is True
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_record",
    [
        "not-a-dict",
        {},
        {"timestamp": True},
        {"timestamp": "1800000000"},
        {"timestamp": float("nan")},
    ],
)
async def test_invalid_record_returns_false(bad_record):
    fake_state = AsyncMock()
    fake_state.get = AsyncMock(return_value=bad_record)
    assert await is_in_window(fake_state, "+525555550100") is False


@pytest.mark.asyncio
async def test_state_errors_are_swallowed_and_mask_phone(caplog):
    bad_state = AsyncMock()
    bad_state.put = AsyncMock(side_effect=RuntimeError("ddb down"))
    bad_state.get = AsyncMock(side_effect=RuntimeError("ddb down"))

    with caplog.at_level(logging.WARNING):
        await record_inbound_window(bad_state, "+525555550100", time.time())
        result = await is_in_window(bad_state, "+525555550100")

    assert result is False
    assert "+525555550100" not in caplog.text
    assert "+...0100" in caplog.text


# ── Webhook + EventContext integration ────────────────────────────────────────


def test_app_webhook_records_window_and_event_handler_reads_it():
    with mock_aws():
        _create_state_table()
        cfg = _config(meta_phone_number_id="META_PH_1")
        with (
            patch.object(EUMSocialProvider, "__init__", return_value=None),
            patch("socialagent.app.SocialAgentMemoryWriter"),
        ):
            app = SocialAgentApp(cfg)
            app.provider = EUMSocialProvider.__new__(EUMSocialProvider)
            app.provider._client = MagicMock()
            app.provider._phone_number_id = cfg.phone_number_id
            app.provider.send_typing = AsyncMock()
            app.provider.send_text = AsyncMock()

            observed: list[tuple[str, bool]] = []

            @app.on_event("check")
            async def on_check(data: dict, ctx: EventContext) -> None:
                observed.append(("event", await ctx.in_window(data["phone"])))

            @app.on_schedule("check_sched")
            async def on_check_sched(data: dict, ctx: EventContext) -> None:
                observed.append(("schedule", await ctx.in_window(data["phone"])))

            webhook = app.webhook_handler()
            event_handler = app.event_handler()
            scheduler_handler = app.scheduler_handler()

            with (
                patch(
                    "socialagent.providers.eum_social._verify_sns_signature",
                    return_value=True,
                ),
                patch(
                    "socialagent.handlers.webhook._invoke_runtime",
                    return_value=("ok", []),
                ),
            ):
                res = webhook(_sns_text_event(ts=int(time.time()) - 30))

        assert res == {"statusCode": 200, "body": "ok"}
        ev_res = event_handler(
            {"event_type": "check", "data": {"phone": "+5215555550100"}}
        )
        sched_res = scheduler_handler(
            {"operation": "check_sched", "data": {"phone": "+5215555550100"}}
        )
        assert ev_res["statusCode"] == 200
        assert sched_res["statusCode"] == 200
        assert observed == [("event", True), ("schedule", True)]


def test_webhook_null_phone_id_does_not_store_literal_none():
    from socialagent.handlers.webhook import _extract_meta_phone_id

    for raw_id, expected in (
        (None, ""),
        ("   ", ""),
        (True, ""),
        ("  META_9  ", "META_9"),
    ):
        body = {
            "whatsAppWebhookEntry": json.dumps(
                {
                    "entry": [
                        {
                            "changes": [
                                {"value": {"metadata": {"phone_number_id": raw_id}}}
                            ]
                        }
                    ]
                }
            )
        }
        assert _extract_meta_phone_id(body) == expected

    cfg = _config()
    state = AsyncMock()
    provider = MagicMock()
    provider.send_typing = AsyncMock()
    provider.send_text = AsyncMock()
    provider.parse_webhook = AsyncMock(
        return_value=InboundMessage(
            id="wamid.nullid",
            sender="+525555550100",
            timestamp=datetime.now(tz=UTC),
            type=MessageType.TEXT,
            text="hi",
        )
    )
    handler = make_webhook_handler(cfg, provider, state=state)
    with patch("socialagent.handlers.webhook._invoke_runtime", return_value=("ok", [])):
        res = handler(_sns_text_event(phone_id=None))  # type: ignore[arg-type]
    assert res == {"statusCode": 200, "body": "ok"}
    assert state.put.call_args.args[2]["phone_number_id"] == ""


def test_webhook_skips_reactions_and_uses_meta_timestamp():
    cfg = _config()
    state = AsyncMock()
    provider = MagicMock()
    provider.send_typing = AsyncMock()
    provider.send_text = AsyncMock()

    old_ts = datetime.now(tz=UTC) - timedelta(hours=23, minutes=58)
    for emoji, expected_body in (("👍", "ok"), ("", "reaction removed")):
        provider.parse_webhook = AsyncMock(
            return_value=InboundMessage(
                id="wamid.1",
                sender="+525555550100",
                timestamp=old_ts,
                type=MessageType.REACTION,
                reaction=ReactionContent(emoji=emoji, reacted_message_id="wamid.0"),
            )
        )
        handler = make_webhook_handler(cfg, provider, state=state)
        with patch(
            "socialagent.handlers.webhook._invoke_runtime", return_value=("ok", [])
        ):
            res = handler(_sns_text_event(msg_type="reaction"))
        assert res == {"statusCode": 200, "body": expected_body}
        state.put.assert_not_called()

    # Non-reaction uses Meta timestamp (23h58m old -> expired window on arrival).
    provider.parse_webhook = AsyncMock(
        return_value=InboundMessage(
            id="wamid.2",
            sender="+525555550100",
            timestamp=old_ts,
            type=MessageType.TEXT,
            text="late",
        )
    )
    with patch("socialagent.handlers.webhook._invoke_runtime", return_value=("ok", [])):
        handler(_sns_text_event(ts=int(old_ts.timestamp())))
    state.put.assert_called_once()
    stored_payload = state.put.call_args.args[2]
    assert stored_payload["timestamp"] == pytest.approx(old_ts.timestamp())


def test_webhook_records_before_rate_limit_but_skips_status_and_flush():
    cfg = _config(
        buffer_queue_url="https://sqs.us-east-1.amazonaws.com/123/q",
        message_buffering_enabled=True,
    )
    state = AsyncMock()
    provider = MagicMock()
    provider.send_typing = AsyncMock()
    provider.send_text = AsyncMock()

    now_dt = datetime.now(tz=UTC)
    provider.parse_webhook = AsyncMock(
        return_value=InboundMessage(
            id="wamid.rl",
            sender="+525555550100",
            timestamp=now_dt,
            type=MessageType.TEXT,
            text="hi",
        )
    )
    handler = make_webhook_handler(cfg, provider, state=state)

    with patch("socialagent.handlers.webhook.is_rate_limited", return_value=True):
        res = handler(_sns_text_event())
    assert res == {"statusCode": 200, "body": "rate limited"}
    assert state.put.call_count == 1

    # StatusUpdate must not record.
    state.put.reset_mock()
    provider.parse_webhook = AsyncMock(
        return_value=StatusUpdate(
            message_id="wamid.1",
            recipient="+525555550100",
            status="delivered",
            timestamp=now_dt,
        )
    )
    assert handler({"status": True}) == {"statusCode": 200, "body": "ok"}
    state.put.assert_not_called()

    # Buffered inbound text DOES record on arrival (before queueing flush).
    state.put.reset_mock()
    provider.parse_webhook = AsyncMock(
        return_value=InboundMessage(
            id="wamid.buf",
            sender="+525555550100",
            timestamp=now_dt,
            type=MessageType.TEXT,
            text="buffered msg",
        )
    )
    with (
        patch("socialagent.handlers.webhook.is_rate_limited", return_value=False),
        patch(
            "socialagent.handlers.webhook.MessageBuffer.ingest_text",
            AsyncMock(return_value=MagicMock(seq=1)),
        ),
        patch("socialagent.handlers.webhook.send_flush", AsyncMock()),
    ):
        assert handler(_sns_text_event()) == {"statusCode": 200, "body": "buffered"}
    assert state.put.call_count == 1

    # SQS buffer flush path must not record/extend window.
    state.put.reset_mock()
    with patch(
        "socialagent.handlers.webhook._handle_flush",
        AsyncMock(return_value={"statusCode": 200, "body": "ok"}),
    ):
        sqs_event = {
            "Records": [
                {
                    "eventSource": "aws:sqs",
                    "body": json.dumps({"phone": "+525555550100", "seq": 1}),
                }
            ]
        }
        assert handler(sqs_event) == {
            "statusCode": 200,
            "body": "ok",
        }
    state.put.assert_not_called()


def test_event_handler_in_window_checks_configured_meta_phone_id():
    state = AsyncMock()
    state.get = AsyncMock(
        return_value={"timestamp": time.time(), "phone_number_id": "OLD_META_ID"}
    )
    observed: list[bool] = []

    async def on_evt(data: dict, ctx: EventContext) -> None:
        observed.append(await ctx.in_window(data["phone"]))

    handler = make_event_handler(
        provider=MagicMock(),
        memory_writer=AsyncMock(),
        event_handlers={"evt": on_evt},
        state=state,
        config=_config(meta_phone_number_id="NEW_META_ID"),
    )
    res = handler({"event_type": "evt", "data": {"phone": "+525555550100"}})
    assert res["statusCode"] == 200
    assert observed == [False]


# ── socialagent dev local REPL integration ────────────────────────────────────


@pytest.mark.asyncio
async def test_dev_repl_records_and_reads_window_until_reset(monkeypatch, tmp_path):
    import socialagent_runtime.state as rt_state

    from socialagent.cli import dev as dev_mod

    state_file = tmp_path / "dev_state.json"
    monkeypatch.setattr(rt_state, "_DEV_STATE_PATH", state_file)
    monkeypatch.setenv("STATE_TABLE_NAME", DEV_MODE_VALUE)
    monkeypatch.setenv("NOTIFICATION_LAMBDA_ARN", DEV_MODE_VALUE)
    monkeypatch.setenv("SCHEDULER_ROLE_ARN", DEV_MODE_VALUE)
    monkeypatch.setenv("MEMORY_ID", DEV_MODE_VALUE)
    monkeypatch.setenv(
        "AGENT_RUNTIME_ARN", "arn:aws:bedrock-agentcore:us-east-1:000:runtime/dev"
    )
    monkeypatch.delenv("SOCIALAGENT_META_PHONE_NUMBER_ID", raising=False)

    dev_state = dev_mod._DevState(rt_state)
    ctx = dev_mod._dev_event_context(MagicMock(), AsyncMock(), None, dev_state)

    assert await ctx.in_window("+5215555550100") is False

    await dev_mod._record_dev_inbound("+5215555550100")
    assert await ctx.in_window("+525555550100") is True

    # Matches configured meta_phone_number_id when present, fails if it changes.
    monkeypatch.setenv("SOCIALAGENT_META_PHONE_NUMBER_ID", "DEV_META_1")
    await dev_mod._record_dev_inbound("+525555550100")
    ctx_same = dev_mod._dev_event_context(MagicMock(), AsyncMock(), None, dev_state)
    assert await ctx_same.in_window("+525555550100") is True

    monkeypatch.setenv("SOCIALAGENT_META_PHONE_NUMBER_ID", "DEV_META_2")
    ctx_other = dev_mod._dev_event_context(MagicMock(), AsyncMock(), None, dev_state)
    assert await ctx_other.in_window("+525555550100") is False

    # /reset unlinks _DEV_STATE_PATH, clearing the recorded window too.
    state_file.unlink(missing_ok=True)
    assert await ctx_same.in_window("+525555550100") is False

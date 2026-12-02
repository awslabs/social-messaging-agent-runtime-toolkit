# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The agent runtime carries the turn's recipient grant on its direct sends.

The runtime never reads the token: it records the one the payload brings and
attaches it to every call to the notification Lambda that names a recipient.
Uses the ``socialagent_runtime`` package tests/conftest.py loads, the one the
session helpers record into.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from unittest.mock import MagicMock

import pytest

import socialagent_runtime
from socialagent_runtime import notify

GRANT = "v2.eyJleHAiOjF9.Y2lwaGVydGV4dA"
PHONE = "+525555550100"
ARN = "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-notification:runtime"


def _payload(grant=GRANT):
    block = {"version": 1, "memory_id": "m", "session_id": "s", "actor_id": "a"}
    if grant is not None:
        block["grant"] = grant
    return {"phone": PHONE, "prompt": "hi", "socialagent": block}


@pytest.fixture
def lambda_calls(monkeypatch):
    client = MagicMock()
    client.invoke.return_value = {
        "Payload": MagicMock(
            read=lambda: json.dumps({"statusCode": 200, "media_id": "mid"}).encode()
        )
    }
    monkeypatch.setattr(notify, "_lambda_client", lambda: client)
    object.__setattr__(notify.config, "notification_lambda_arn", ARN)
    yield client
    object.__setattr__(notify.config, "notification_lambda_arn", "__socialagent_dev__")


def _sent(client):
    return [json.loads(c.kwargs["Payload"]) for c in client.invoke.call_args_list]


def _all_sends():
    async def run():
        await notify.send_template(PHONE, "t", [], immediate=True)
        await notify.send_message(
            PHONE, {"type": "text", "text": {"body": "x"}}, immediate=True
        )
        await notify.send_typing(PHONE, "wamid.1")
        await notify.send_text(PHONE, "x", immediate=True)

    asyncio.run(run())


def test_every_direct_send_carries_the_grant(lambda_calls):
    notify.record_turn(_payload())
    _all_sends()
    sent = _sent(lambda_calls)
    assert [p["operation"] for p in sent] == [
        "send_template",
        "send_message",
        "send_typing",
        "send_text",
    ]
    assert all(p["grant"] == GRANT for p in sent)


def test_upload_media_carries_no_grant(lambda_calls):
    notify.record_turn(_payload())
    asyncio.run(notify.upload_media("bucket", "voice/a.mp3"))
    assert "grant" not in _sent(lambda_calls)[0]


def test_a_turn_without_a_grant_clears_the_previous_one(lambda_calls):
    notify.record_turn(_payload())
    notify.record_turn(_payload(grant=None))
    _all_sends()
    assert all("grant" not in p for p in _sent(lambda_calls))


def test_validate_payload_records_the_turn(lambda_calls):
    socialagent_runtime._validate_payload(_payload())
    asyncio.run(notify.send_text(PHONE, "x", immediate=True))
    assert _sent(lambda_calls)[0]["grant"] == GRANT


def test_record_turn_is_public():
    assert socialagent_runtime.record_turn is notify.record_turn


def test_a_tool_in_a_thread_sees_the_turn_grant(lambda_calls):
    async def turn():
        notify.record_turn(_payload())
        await asyncio.to_thread(
            lambda: asyncio.run(notify.send_text(PHONE, "x", immediate=True))
        )

    asyncio.run(turn())
    assert _sent(lambda_calls)[0]["grant"] == GRANT


def test_dev_mode_makes_no_lambda_call(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(notify, "_lambda_client", lambda: client)
    object.__setattr__(notify.config, "notification_lambda_arn", "__socialagent_dev__")
    notify.record_turn(_payload())
    asyncio.run(notify.send_text(PHONE, "x", immediate=True))
    client.invoke.assert_not_called()


def _real_lambda_round(monkeypatch, caplog):
    import boto3
    from botocore.awsrequest import AWSResponse

    class _Raw:
        def stream(self, **_):
            yield b""

    def answer(request, **_):
        return AWSResponse(request.url, 202, {}, _Raw())

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    client = boto3.client("lambda", region_name="us-east-1")
    client.meta.events.register("before-send", answer)
    monkeypatch.setattr(notify, "_lambda_client", lambda: client)
    object.__setattr__(notify.config, "notification_lambda_arn", ARN)
    try:
        notify.record_turn(_payload())
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            logging.getLogger().setLevel(logging.DEBUG)
            asyncio.run(notify.send_text(PHONE, "x", immediate=True))
    finally:
        object.__setattr__(
            notify.config, "notification_lambda_arn", "__socialagent_dev__"
        )
    text = "\n".join(r.getMessage() for r in caplog.records)
    needles = [GRANT, base64.b64encode(GRANT.encode()).decode()]
    return [n for n in needles if n in text]


def test_runtime_pins_sdk_loggers(monkeypatch, caplog):
    socialagent_runtime.pin_sdk_loggers()
    assert _real_lambda_round(monkeypatch, caplog) == []


def test_runtime_log_search_can_fail(monkeypatch, caplog):
    """Positive control: with botocore at DEBUG the grant shows in the log."""
    for name in ("botocore", "urllib3"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)
    assert _real_lambda_round(monkeypatch, caplog) != []

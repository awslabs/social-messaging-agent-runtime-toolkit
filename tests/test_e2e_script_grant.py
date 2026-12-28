# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""scripts/e2e_test.py carries a recipient grant for its test phone.

The script invokes the runtime directly, as the webhook does, so it must mint
the grant the webhook would: without one the notification Lambda refuses the
agent's immediate sends, typing and schedules, and the e2e gate would not
exercise them. The key comes from the outputs ``socialagent config sync``
writes, or from ``RECIPIENT_GRANT_KEY_ARN``. Each invoke also names the stack's
memory id.
"""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest

from socialagent.grants import verify_grant
from tests.test_recipient_grant import FakeKms as SealingKms

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "e2e_test.py"
KEY = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
OTHER_KEY = KEY.replace("11111111", "99999999")


def _load():
    spec = importlib.util.spec_from_file_location("e2e_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeKms(SealingKms):
    """The grant tests' KMS fake, also keeping the key each Encrypt named."""

    def __init__(self):
        super().__init__()
        self.keys: list[str] = []

    def encrypt(self, KeyId, Plaintext, EncryptionContext=None):
        self.keys.append(KeyId)
        return super().encrypt(KeyId, Plaintext, EncryptionContext)


class FakeRuntime:
    def __init__(self):
        self.payloads: list[dict] = []

    def invoke_agent_runtime(self, agentRuntimeArn, runtimeSessionId, payload):
        self.payloads.append(json.loads(payload))
        return {"response": io.BytesIO(json.dumps({"result": "ok"}).encode())}


def _config(key: str | None) -> dict:
    outputs = {
        "runtime_arn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/r"
    }
    if key is not None:
        outputs["recipient_grant_key_arn"] = key
    return {"outputs": outputs}


def test_every_invoke_carries_a_grant_for_the_test_phone(monkeypatch):
    monkeypatch.delenv("RECIPIENT_GRANT_KEY_ARN", raising=False)
    e2e = _load()
    kms = FakeKms()
    mint = e2e.grant_minter(_config(KEY), kms_client=kms)
    runtime = FakeRuntime()

    assert e2e.invoke(runtime, "arn", "hi", "s1", "mem-abc123", mint=mint) == "ok"

    grant = runtime.payloads[0]["socialagent"]["grant"]
    claims = verify_grant(grant, phone=e2e.PHONE, key_arn=KEY, kms_client=kms)
    assert claims["src"] == "conversation"
    assert kms.keys == [KEY]


def test_the_environment_overrides_the_output(monkeypatch):
    monkeypatch.setenv("RECIPIENT_GRANT_KEY_ARN", OTHER_KEY)
    e2e = _load()
    kms = FakeKms()
    e2e.grant_minter(_config(KEY), kms_client=kms)()
    assert kms.keys == [OTHER_KEY]


@pytest.mark.parametrize("key", [None, ""])
def test_a_missing_key_stops_before_any_call(monkeypatch, capsys, key):
    monkeypatch.delenv("RECIPIENT_GRANT_KEY_ARN", raising=False)
    e2e = _load()
    kms = FakeKms()
    with pytest.raises(SystemExit) as exc:
        e2e.grant_minter(_config(key), kms_client=kms)
    assert exc.value.code == 1
    assert "recipient_grant_key_arn" in capsys.readouterr().out
    assert kms.keys == []


def test_every_invoke_names_the_stack_memory_id(monkeypatch):
    # The script sends the stack's memory id.
    e2e = _load()
    config = _config(KEY)
    config["outputs"]["memory_id"] = "mem-abc123"
    runtime = FakeRuntime()

    e2e.invoke(
        runtime, "arn", "hi", "s1", e2e.stack_memory_id(config), mint=lambda: "g"
    )

    assert runtime.payloads[0]["socialagent"]["memory_id"] == "mem-abc123"


@pytest.mark.parametrize("memory_id", [None, ""])
def test_a_missing_memory_id_stops_before_any_call(capsys, memory_id):
    e2e = _load()
    config = _config(KEY)
    if memory_id is not None:
        config["outputs"]["memory_id"] = memory_id
    with pytest.raises(SystemExit) as exc:
        e2e.stack_memory_id(config)
    assert exc.value.code == 1
    assert "outputs.memory_id" in capsys.readouterr().out

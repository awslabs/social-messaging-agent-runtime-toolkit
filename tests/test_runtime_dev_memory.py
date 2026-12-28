# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""``create_session_manager`` and ``create_memory_client`` choose their dev stubs
only in dev mode (``config.is_dev_mode``). Outside dev mode the dev memory id is
refused with a ValueError, before any stub or AgentCore Memory client is built.
"""

from __future__ import annotations

import tempfile
from unittest.mock import MagicMock

import pytest

import socialagent_runtime

DEV_MEMORY_ID = "__socialagent_dev__"


def _payload(memory_id: str) -> dict:
    return {
        "prompt": "hi",
        "phone": "+15555550100",
        "socialagent": {
            "version": 1,
            "memory_id": memory_id,
            "session_id": "whatsapp-session-conversation-15555550100",
            "actor_id": "15555550100",
            "region": "us-east-1",
        },
    }


class _Deployed:
    """Deployed-mode config stub (the real one is a frozen singleton)."""

    is_dev_mode = False


@pytest.fixture
def deployed(monkeypatch, tmp_path):
    # raising=False so the fixture also runs on a module without this import.
    monkeypatch.setattr(
        socialagent_runtime, "runtime_config", _Deployed(), raising=False
    )
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    memory_client = MagicMock()
    monkeypatch.setattr(socialagent_runtime, "MemoryClient", memory_client)
    return tmp_path, memory_client


def test_outside_dev_mode_the_session_manager_refuses_the_dev_memory_id(deployed):
    tmp_path, _ = deployed
    with pytest.raises(ValueError, match="only dev mode accepts"):
        socialagent_runtime.create_session_manager(_payload(DEV_MEMORY_ID))
    # No file session was set up under the temp dir.
    assert list(tmp_path.iterdir()) == []


def test_outside_dev_mode_the_memory_client_refuses_the_dev_memory_id(deployed):
    _, memory_client = deployed
    with pytest.raises(ValueError, match="only dev mode accepts"):
        socialagent_runtime.create_memory_client(_payload(DEV_MEMORY_ID))
    memory_client.assert_not_called()


def test_outside_dev_mode_a_stack_memory_id_gets_the_agentcore_client(deployed):
    _, memory_client = deployed
    client = socialagent_runtime.create_memory_client(_payload("mem-abc123"))
    assert isinstance(client, socialagent_runtime._MemClient)
    memory_client.assert_called_once()


def test_in_dev_mode_the_dev_memory_id_gets_the_dev_stubs(monkeypatch, tmp_path):
    # tests/conftest.py puts the runtime in dev mode, as `socialagent dev` does.
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    client = socialagent_runtime.create_memory_client(_payload(DEV_MEMORY_ID))
    assert isinstance(client, socialagent_runtime._DevMemClient)
    manager = socialagent_runtime.create_session_manager(_payload(DEV_MEMORY_ID))
    assert type(manager).__name__ == "ReplaySafeFileSessionManager"

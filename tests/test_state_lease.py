# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""SocialAgentState.lease and release: a short lock in the state table.

The notification Lambda's ``schedule`` op counts a user's schedules and
creates one under a lease, so two calls that run at once cannot both pass the
cap on the same count. A lease is one conditional put of a random holder
token: taken when absent or expired, refused while another holder has it, and
released only by the call that holds it, so a call that outlived its lease
cannot release the next holder's.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from socialagent.config import SocialAgentConfig
from socialagent.state import table as table_module
from socialagent.state.table import SocialAgentState

TABLE = "dev-bot-state"
PK = "_schedlock#0123456789abcdef0123456789abcdef"


def _config(table_name: str) -> SocialAgentConfig:
    return SocialAgentConfig(
        agent_runtime_arn="arn:aws:bedrock-agentcore:::runtime/x",
        memory_id="mem-x",
        provider="eum_social",
        phone_number_id="ph-id",
        region="us-east-1",
        _state_table_name=table_name,
    )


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


@pytest.fixture
def clock(monkeypatch):
    """The table module's clock, moved by hand."""
    now = {"t": 1_800_000_000.0}
    monkeypatch.setattr(table_module.time, "time", lambda: now["t"])
    return now


async def test_a_free_lease_is_taken(table, clock):
    state = SocialAgentState(_config(TABLE))
    token = await state.lease(PK, "cap", 30)
    assert isinstance(token, str) and token
    (item,) = table.scan()["Items"]
    assert item["pk"] == PK
    assert int(item["expires"]) == int(clock["t"]) + 30


async def test_a_held_lease_is_refused(table, clock):
    state = SocialAgentState(_config(TABLE))
    first = await state.lease(PK, "cap", 30)
    clock["t"] += 29
    assert await state.lease(PK, "cap", 30) is False
    (item,) = table.scan()["Items"]
    assert item["holder"] == first


async def test_an_expired_lease_is_taken(table, clock):
    state = SocialAgentState(_config(TABLE))
    first = await state.lease(PK, "cap", 30)
    clock["t"] += 31
    second = await state.lease(PK, "cap", 30)
    assert isinstance(second, str) and second != first


async def test_a_lease_is_released_only_by_its_holder(table, clock):
    state = SocialAgentState(_config(TABLE))
    first = await state.lease(PK, "cap", 30)
    clock["t"] += 31
    second = await state.lease(PK, "cap", 30)
    # The first holder outlived its lease: releasing must not free the second's.
    await state.release(PK, "cap", first)
    assert await state.lease(PK, "cap", 30) is False
    await state.release(PK, "cap", second)
    assert table.scan()["Items"] == []
    assert isinstance(await state.lease(PK, "cap", 30), str)


async def test_two_leases_do_not_share_a_name(table, clock):
    state = SocialAgentState(_config(TABLE))
    assert isinstance(await state.lease(PK, "cap", 30), str)
    assert isinstance(await state.lease(PK, "other", 30), str)


async def test_no_table_leases_nothing():
    state = SocialAgentState(_config(""))
    assert await state.lease(PK, "cap", 30) is None
    await state.release(PK, "cap", "token")

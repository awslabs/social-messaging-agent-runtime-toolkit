# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Neither State view lists internal records or counts their partitions as users."""

import json
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

# Route modules read shared.config at import time, which needs the env vars the
# autouse aws_env fixture provides, so import inside each test or fixture.

TABLE = "bot-dev-state"
PHONE = "+15555550100"
SCHEDULE_PK = "_schedule#3f2a9c1d"

# What the list routes return for the items in state_routes, sorted by key.
ENTRIES = [
    {"phone": PHONE, "key": "counter#visits", "value": 3, "ttl": 0},
    {"phone": PHONE, "key": "invalid#boolean", "value": "c", "ttl": None},
    {"phone": PHONE, "key": "invalid#null", "value": "b", "ttl": None},
    {"phone": PHONE, "key": "invalid#string", "value": "a", "ttl": None},
    {"phone": PHONE, "key": "missing#ttl", "value": "d", "ttl": None},
    {"phone": PHONE, "key": "number#fractional", "value": 4, "ttl": 2.5},
]


@pytest.fixture
def state_routes(monkeypatch):
    from routes import state

    registry = {"region": "us-east-1", "outputs": {"state_table_name": TABLE}}
    monkeypatch.setattr(state, "_get_registry", lambda sid: registry)
    monkeypatch.setattr(state, "_get_all_registries", lambda: {"bot-dev": registry})
    with mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        table.put_item(Item={"pk": PHONE, "sk": "counter#visits", "data": json.dumps(3), "ttl": 0})
        table.put_item(Item={"pk": PHONE, "sk": "invalid#boolean", "data": json.dumps("c"), "ttl": True})
        table.put_item(Item={"pk": PHONE, "sk": "invalid#null", "data": json.dumps("b"), "ttl": None})
        table.put_item(Item={"pk": PHONE, "sk": "invalid#string", "data": json.dumps("a"), "ttl": "never"})
        table.put_item(Item={"pk": PHONE, "sk": "missing#ttl", "data": json.dumps("d")})
        table.put_item(Item={"pk": PHONE, "sk": "number#fractional", "data": json.dumps(4), "ttl": Decimal("2.5")})
        table.put_item(Item={
            "pk": SCHEDULE_PK,
            "sk": "firing#2026-11-04T09:00:00Z",
            "data": json.dumps(True),
            "ttl": 1762419600,
        })
        for pk, sk in [
            ("_ratelimit#3f2a9c1d", "counter"),
            ("_schedlock#3f2a9c1d", "lease"),
            ("_inbound#3f2a9c1d", "last"),
            ("_other", "internal"),
            (f"buf#{PHONE}", "meta"),
            (f"buf#{PHONE}", "message#1"),
        ]:
            table.put_item(Item={"pk": pk, "sk": sk, "data": json.dumps(True), "ttl": 1762419600})
        yield state


def _body(resp) -> list:
    assert resp["statusCode"] == 200
    return json.loads(resp["body"])


def test_stack_state_normalizes_ttls_and_leaves_out_firing_records(state_routes):
    entries = _body(state_routes.handle_get_state({"id": "bot-dev"}, {}))
    assert sorted(entries, key=lambda entry: entry["key"]) == ENTRIES


def test_global_state_normalizes_ttls_and_leaves_out_firing_records(state_routes):
    entries = _body(state_routes.handle_list_all_state({}, {}))
    assert sorted(entries, key=lambda entry: entry["key"]) == [{**entry, "stack": "bot-dev"} for entry in ENTRIES]
    assert {entry["phone"] for entry in entries} == {PHONE}

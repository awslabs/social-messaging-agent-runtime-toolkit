# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /api/settings answers a stored Slack webhook URL with a fixed mask.

The page sends back what it was given and put_item replaces the whole item, so PUT with
the mask keeps the stored URL instead of storing the mask. That write is
conditional on the URL it read, so it never brings back a URL another admin
changed or cleared in between.
"""

import json
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

# Route modules read shared.config at import time, which needs the env vars the
# autouse aws_env fixture provides — so import inside each test.

STORED_URL = "https://example.invalid/hook/stored-url"
MASK = "********"


def _table(stored: dict | None = None) -> MagicMock:
    table = MagicMock()
    table.get_item.return_value = {"Item": stored} if stored is not None else {}
    return table


def _get(table: MagicMock) -> dict:
    from routes import settings

    original = settings.settings_table
    settings.settings_table = table
    try:
        return settings.handle_get_settings(None, None)
    finally:
        settings.settings_table = original


def _put(table: MagicMock, body: dict) -> dict:
    from routes import settings

    original = settings.settings_table
    settings.settings_table = table
    try:
        return settings.handle_update_settings(None, body)
    finally:
        settings.settings_table = original


def test_get_never_returns_the_stored_url():
    resp = _get(_table({"pk": "SETTINGS", "sk": "admin", "slackWebhookUrl": STORED_URL}))

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["slackWebhookUrl"] == MASK
    assert "stored-url" not in resp["body"]
    assert "example.invalid" not in resp["body"]


def test_get_returns_empty_when_none_is_set():
    resp = _get(_table({"pk": "SETTINGS", "sk": "admin"}))

    assert json.loads(resp["body"])["slackWebhookUrl"] == ""


def test_saving_the_mask_back_keeps_the_stored_url():
    table = _table({"pk": "SETTINGS", "sk": "admin", "slackWebhookUrl": STORED_URL})

    resp = _put(table, {"slackWebhookUrl": MASK, "notificationEmail": "ops@example.com"})

    assert resp["statusCode"] == 200
    item = table.put_item.call_args.kwargs["Item"]
    assert item == {
        "pk": "SETTINGS",
        "sk": "admin",
        "slackWebhookUrl": STORED_URL,
        "notificationEmail": "ops@example.com",
    }
    kwargs = table.put_item.call_args.kwargs
    assert kwargs["ConditionExpression"] == "slackWebhookUrl = :seen"
    assert kwargs["ExpressionAttributeValues"] == {":seen": STORED_URL}


def test_saving_the_mask_with_nothing_stored_stores_nothing():
    """Another admin cleared the URL between this page's GET and its PUT."""
    table = _table({"pk": "SETTINGS", "sk": "admin"})

    resp = _put(table, {"slackWebhookUrl": MASK, "degradationAlerts": False})

    assert resp["statusCode"] == 200
    item = table.put_item.call_args.kwargs["Item"]
    assert "slackWebhookUrl" not in item
    assert item["degradationAlerts"] is False
    assert table.put_item.call_args.kwargs["ConditionExpression"] == "attribute_not_exists(slackWebhookUrl)"


@pytest.mark.parametrize("stored", [{"slackWebhookUrl": STORED_URL}, {}])
def test_the_mask_is_refused_when_the_url_changed_since_the_read(stored):
    table = _table({"pk": "SETTINGS", "sk": "admin", **stored})
    table.put_item.side_effect = ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "The conditional request failed"}},
        "PutItem",
    )

    resp = _put(table, {"slackWebhookUrl": MASK})

    assert resp["statusCode"] == 409
    assert json.loads(resp["body"]) == {"error": "Settings changed, reload the page and save again"}


def test_the_mask_is_never_written_when_the_read_fails():
    """Storing the mask, or dropping the URL, would lose the stored one."""
    table = _table()
    table.get_item.side_effect = RuntimeError("throttled")

    resp = _put(table, {"slackWebhookUrl": MASK})

    assert resp["statusCode"] == 500
    assert json.loads(resp["body"])["error"].startswith("Could not save settings")
    table.put_item.assert_not_called()


@pytest.mark.parametrize("value", ["*******", "********x", "****", "https://example.invalid/hook********"])
def test_an_edited_mask_is_refused_not_stored(value):
    """A Slack webhook URL never contains ****, so this is the mask typed into."""
    table = _table({"pk": "SETTINGS", "sk": "admin", "slackWebhookUrl": STORED_URL})

    resp = _put(table, {"slackWebhookUrl": value})

    assert resp["statusCode"] == 400
    assert json.loads(resp["body"])["error"] == "Enter the whole Slack webhook URL, or clear it"
    table.put_item.assert_not_called()


@pytest.mark.parametrize("value", [7, True, ["https://example.invalid/hook"], {"url": "x"}])
def test_a_url_that_is_not_text_is_refused_not_stored(value):
    table = _table({"pk": "SETTINGS", "sk": "admin", "slackWebhookUrl": STORED_URL})

    resp = _put(table, {"slackWebhookUrl": value})

    assert resp["statusCode"] == 400
    assert json.loads(resp["body"])["error"] == "Enter the Slack webhook URL as text, or clear it"
    table.put_item.assert_not_called()


@pytest.mark.parametrize("value", ["", "https://example.invalid/hook/new", "***", None])
def test_any_other_value_is_saved_as_sent(value):
    """Clearing or replacing the URL needs no read and no condition."""
    table = _table({"pk": "SETTINGS", "sk": "admin", "slackWebhookUrl": STORED_URL})

    resp = _put(table, {"slackWebhookUrl": value})

    assert resp["statusCode"] == 200
    assert table.put_item.call_args.kwargs == {"Item": {"pk": "SETTINGS", "sk": "admin", "slackWebhookUrl": value}}
    table.get_item.assert_not_called()


@pytest.fixture
def ddb_table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        yield ddb.create_table(
            TableName="test-settings",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )


class _ChangedAfterRead:
    """The table, with another admin's save landing right after get_item."""

    def __init__(self, table, other_admins_item: dict):
        self._table = table
        self._other_admins_item = other_admins_item

    def get_item(self, **kwargs):
        resp = self._table.get_item(**kwargs)
        self._table.put_item(Item={"pk": "SETTINGS", "sk": "admin", **self._other_admins_item})
        return resp

    def put_item(self, **kwargs):
        return self._table.put_item(**kwargs)


def _stored(ddb_table) -> dict:
    return ddb_table.get_item(Key={"pk": "SETTINGS", "sk": "admin"}).get("Item", {})


def test_the_mask_keeps_the_url_in_dynamodb(ddb_table):
    ddb_table.put_item(Item={"pk": "SETTINGS", "sk": "admin", "slackWebhookUrl": STORED_URL})

    resp = _put(ddb_table, {"slackWebhookUrl": MASK, "notificationEmail": "ops@example.com"})

    assert resp["statusCode"] == 200
    assert _stored(ddb_table)["slackWebhookUrl"] == STORED_URL
    assert _stored(ddb_table)["notificationEmail"] == "ops@example.com"


def test_the_mask_saves_when_no_settings_were_ever_saved(ddb_table):
    resp = _put(ddb_table, {"slackWebhookUrl": MASK, "notificationEmail": "ops@example.com"})

    assert resp["statusCode"] == 200
    assert _stored(ddb_table) == {"pk": "SETTINGS", "sk": "admin", "notificationEmail": "ops@example.com"}


@pytest.mark.parametrize(
    "before, other_admins_item",
    [
        ({"slackWebhookUrl": STORED_URL}, {"slackWebhookUrl": "https://example.invalid/hook/other"}),
        ({"slackWebhookUrl": STORED_URL}, {}),
        (None, {"slackWebhookUrl": "https://example.invalid/hook/other"}),
    ],
    ids=["changed", "cleared", "set-on-a-new-item"],
)
def test_the_mask_does_not_undo_another_admins_save(ddb_table, before, other_admins_item):
    if before is not None:
        ddb_table.put_item(Item={"pk": "SETTINGS", "sk": "admin", **before})

    resp = _put(_ChangedAfterRead(ddb_table, other_admins_item), {"slackWebhookUrl": MASK})

    assert resp["statusCode"] == 409
    assert _stored(ddb_table) == {"pk": "SETTINGS", "sk": "admin", **other_admins_item}

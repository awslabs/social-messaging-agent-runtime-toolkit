# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Settings read/write failures must not look like defaults or bad input.

A failed GET used to answer 200 with default values, so the page looked
normal and saving that form replaced every stored setting with the defaults.
On save, a DynamoDB failure that was not the admin's fault (throttling, a
missing permission) answered 400, as if their input was wrong.
"""

import json
from unittest.mock import MagicMock

from botocore.exceptions import ClientError

# Route modules read shared.config at import time, which needs the env vars the
# autouse aws_env fixture provides — so import inside each test.


def _call(table: MagicMock, handler: str, body: dict | None = None) -> dict:
    from routes import settings

    original = settings.settings_table
    settings.settings_table = table
    try:
        return getattr(settings, handler)(None, body)
    finally:
        settings.settings_table = original


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "PutItem")


def test_a_failed_read_is_a_500_not_defaults():
    """Defaults on a failed read are a lie a later save makes permanent."""
    table = MagicMock()
    table.get_item.side_effect = _client_error("ProvisionedThroughputExceededException")

    resp = _call(table, "handle_get_settings")

    assert resp["statusCode"] == 500
    body = json.loads(resp["body"])
    assert body["error"].startswith("Could not load settings")
    assert "awsProfile" not in body


def test_no_saved_item_still_answers_defaults():
    """First run is not a failure: nothing stored yet means defaults."""
    table = MagicMock()
    table.get_item.return_value = {}

    resp = _call(table, "handle_get_settings")

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"]) == {
        "awsProfile": "default",
        "defaultRegion": "us-east-1",
        "slackWebhookUrl": "",
        "notificationEmail": "",
        "degradationAlerts": True,
        "deploymentFailureAlerts": True,
    }


def test_a_validation_error_on_save_is_a_400():
    """DynamoDB rejecting the item's shape is the caller's input."""
    table = MagicMock()
    table.put_item.side_effect = _client_error("ValidationException")

    resp = _call(table, "handle_update_settings", {"notificationEmail": "ops@example.com"})

    assert resp["statusCode"] == 400
    assert json.loads(resp["body"])["error"].startswith("Could not save settings")


def test_a_throttled_save_is_a_500_not_a_400():
    """Throttling is not the admin's input being wrong."""
    table = MagicMock()
    table.put_item.side_effect = _client_error("ProvisionedThroughputExceededException")

    resp = _call(table, "handle_update_settings", {"notificationEmail": "ops@example.com"})

    assert resp["statusCode"] == 500
    assert json.loads(resp["body"])["error"].startswith("Could not save settings")

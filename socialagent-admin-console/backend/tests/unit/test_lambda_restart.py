# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Restart Lambda writes back the function's whole environment.

UpdateFunctionConfiguration replaces the environment, so a variable the
console does not send back is removed from the function. The client is a real
botocore client under a Stubber, so botocore checks both the stubbed
GetFunctionConfiguration response and the UpdateFunctionConfiguration request
against the service model.

A name that is not one of the stack's own Lambdas is refused before any Lambda
call.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.stub import ANY, Stubber

# The stack's Terraform sets some variables to "" (a feature turned off), and
# handler code may read them with os.environ[], so "" must be sent back too.
VARIABLES = {
    "MEMORY_ID": "dev_bot_memory-abc123",
    "STATE_TABLE_NAME": "",
    "LOG_LEVEL": "INFO",
}

REGISTRY = {
    "region": "us-east-1",
    "outputs": {"webhook_lambda": "dev-bot-webhook"},
}


def _registry(monkeypatch, config):
    from routes import ops

    monkeypatch.setattr(ops, "_get_registry", lambda _id: config)


@pytest.mark.parametrize("suffix", ["webhook", "notification", "event"])
def test_restart_sends_back_every_variable_plus_the_restart_timestamp(
    monkeypatch, suffix
):
    from routes import ops

    fn_name = f"dev-bot-{suffix}"
    client = boto3.client("lambda", region_name="us-east-1")
    stubber = Stubber(client)
    stubber.add_response(
        "get_function_configuration",
        {"FunctionName": fn_name, "Environment": {"Variables": dict(VARIABLES)}},
        {"FunctionName": fn_name},
    )
    stubber.add_response(
        "update_function_configuration",
        {"FunctionName": fn_name},
        {
            "FunctionName": fn_name,
            "Environment": {"Variables": {**VARIABLES, "RESTART_TIMESTAMP": ANY}},
        },
    )
    monkeypatch.setattr(ops, "lambda_client", client)
    _registry(monkeypatch, REGISTRY)

    with stubber:
        resp = ops.handle_restart_lambda({"id": "bot-dev", "lambda_name": suffix}, {})

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["restarted"] == fn_name
    stubber.assert_no_pending_responses()


def test_without_a_webhook_output_the_prefix_is_the_stack_id(monkeypatch):
    from routes import ops

    client = MagicMock()
    client.get_function_configuration.return_value = {
        "Environment": {"Variables": {}}
    }
    monkeypatch.setattr(ops, "lambda_client", client)
    _registry(monkeypatch, {"region": "us-east-1", "outputs": {}})

    resp = ops.handle_restart_lambda({"id": "dev-bot", "lambda_name": "webhook"}, {})

    assert resp["statusCode"] == 200
    client.get_function_configuration.assert_called_once_with(
        FunctionName="dev-bot-webhook"
    )
    assert (
        client.update_function_configuration.call_args.kwargs["FunctionName"]
        == "dev-bot-webhook"
    )


def test_an_unknown_stack_is_404_and_calls_no_lambda(monkeypatch):
    from routes import ops

    client = MagicMock()
    monkeypatch.setattr(ops, "lambda_client", client)
    _registry(monkeypatch, None)

    resp = ops.handle_restart_lambda({"id": "nope", "lambda_name": "webhook"}, {})

    assert resp["statusCode"] == 404
    assert json.loads(resp["body"]) == {"error": "Stack not found"}
    assert client.method_calls == []


# Names that are not one of the stack's Lambda names.
REFUSED = [
    "",
    "Webhook",
    "WEBHOOK",
    " webhook",
    "webhook ",
    "webhook\n",
    "webhooks",
    "notifications",
    "x-webhook",
    "helper-webhook",
    "webhook-webhook",
    "webhoo",
    "scheduler",  # the registry entry has no features.scheduler
]


@pytest.mark.parametrize("name", REFUSED)
def test_a_name_outside_the_stack_lambdas_is_refused_before_any_call(
    monkeypatch, name
):
    from routes import ops

    client = MagicMock()
    monkeypatch.setattr(ops, "lambda_client", client)
    _registry(monkeypatch, REGISTRY)

    resp = ops.handle_restart_lambda({"id": "bot-dev", "lambda_name": name}, {})

    assert resp["statusCode"] == 400
    assert json.loads(resp["body"]) == {"error": "Invalid Lambda name"}
    assert client.method_calls == []


def test_an_unknown_stack_is_404_before_the_name_is_checked(monkeypatch):
    from routes import ops

    client = MagicMock()
    monkeypatch.setattr(ops, "lambda_client", client)
    _registry(monkeypatch, None)

    resp = ops.handle_restart_lambda({"id": "nope", "lambda_name": "x-webhook"}, {})

    assert resp["statusCode"] == 404
    assert json.loads(resp["body"]) == {"error": "Stack not found"}
    assert client.method_calls == []


@pytest.mark.parametrize(
    ("features", "status"),
    [({"scheduler": True}, 200), ({"scheduler": False}, 400), (None, 400)],
)
def test_the_scheduler_restarts_only_on_a_stack_that_has_it(
    monkeypatch, features, status
):
    from routes import ops

    client = MagicMock()
    client.get_function_configuration.return_value = {
        "Environment": {"Variables": {}}
    }
    monkeypatch.setattr(ops, "lambda_client", client)
    config = {**REGISTRY, "features": features} if features is not None else REGISTRY
    _registry(monkeypatch, config)

    resp = ops.handle_restart_lambda({"id": "bot-dev", "lambda_name": "scheduler"}, {})

    assert resp["statusCode"] == status
    if status == 200:
        client.get_function_configuration.assert_called_once_with(
            FunctionName="dev-bot-scheduler"
        )
    else:
        assert client.method_calls == []

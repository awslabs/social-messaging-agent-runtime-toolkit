# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Operations on a registered stack use the stack's Region."""

import io
import json
from unittest.mock import MagicMock

import pytest

REGION = "eu-west-1"
STACK_ID = "bot-dev"
WEBHOOK = "dev-bot-webhook"
NOTIFICATION = "arn:aws:lambda:eu-west-1:123456789012:function:dev-bot-notification"
STACK = {
    "region": REGION,
    "project": "bot",
    "environment": "dev",
    "outputs": {"webhook_lambda": WEBHOOK, "notification_lambda_arn": NOTIFICATION},
}


def test_stack_metrics_and_health_probe_use_the_registered_region(monkeypatch):
    from routes import stacks

    home_lambda = MagicMock()
    regional_lambda = MagicMock()
    regional_lambda.invoke.return_value = {"StatusCode": 200}
    regional_lambda.get_function.return_value = {"Configuration": {"LastModified": "recent"}}
    remote_cw = MagicMock()
    remote_cw.get_metric_data.return_value = {
        "MetricDataResults": [{"Values": [3]}, {"Values": []}, {"Values": []}]
    }
    monkeypatch.setattr(stacks, "_get_registry", lambda _: STACK)
    monkeypatch.setattr(stacks, "_lambda_suffixes", lambda _: ["webhook"])
    monkeypatch.setattr(stacks, "lambda_client", home_lambda)
    monkeypatch.setattr(stacks, "cw", MagicMock())
    monkeypatch.setattr(stacks, "settings_table", MagicMock())
    aws = MagicMock(side_effect=lambda service, region_name: {
        "lambda": regional_lambda, "cloudwatch": remote_cw, "logs": MagicMock()
    }[service])
    monkeypatch.setattr(stacks.boto3, "client", aws)

    response = stacks.handle_get_metrics({"id": STACK_ID}, {})

    assert response["statusCode"] == 200
    metric = json.loads(response["body"])["lambdas"][0]
    assert metric["status"] == "healthy"
    assert metric["invocations"] == 3
    assert metric["lastInvocation"] == "recent"
    aws.assert_any_call("lambda", region_name=REGION)
    aws.assert_any_call("cloudwatch", region_name=REGION)
    regional_lambda.invoke.assert_called_once()
    regional_lambda.get_function.assert_called_once_with(FunctionName=WEBHOOK)
    home_lambda.invoke.assert_not_called()


@pytest.mark.parametrize("nuclear", [False, True])
def test_stack_restart_calls_lambda_in_the_registered_region(monkeypatch, nuclear):
    from routes import ops

    regional_lambda = MagicMock()
    regional_lambda.get_function_configuration.return_value = {
        "Environment": {"Variables": {"KEEP": "yes"}}
    }
    monkeypatch.setattr(ops, "_get_registry", lambda _: STACK)
    monkeypatch.setattr(ops, "_lambda_suffixes", lambda _: ["webhook"])
    monkeypatch.setattr(ops, "handle_delete_all_conversations", lambda *_: {"body": "{}"})
    monkeypatch.setattr(ops, "lambda_client", MagicMock())
    aws = MagicMock(return_value=regional_lambda)
    monkeypatch.setattr(ops.boto3, "client", aws)
    params = {"id": STACK_ID, "lambda_name": "webhook"}

    response = (ops.handle_nuclear_reset if nuclear else ops.handle_restart_lambda)(params, {})

    assert response["statusCode"] == 200
    aws.assert_called_once_with("lambda", region_name=REGION)
    regional_lambda.get_function_configuration.assert_called_once_with(FunctionName=WEBHOOK)
    update = regional_lambda.update_function_configuration.call_args.kwargs
    assert update["FunctionName"] == WEBHOOK
    assert update["Environment"]["Variables"]["KEEP"] == "yes"
    assert "RESTART_TIMESTAMP" in update["Environment"]["Variables"]


def test_send_message_invokes_the_notification_lambda_in_its_region(monkeypatch):
    import boto3
    from routes import settings

    def notification(*args, **kwargs):
        return {"StatusCode": 200, "Payload": io.BytesIO(b'{"statusCode":200,"body":"ok"}')}

    regional_lambda = MagicMock()
    regional_lambda.invoke.side_effect = notification
    home_lambda = MagicMock()
    home_lambda.invoke.side_effect = notification
    monkeypatch.setattr(settings, "_get_registry", lambda _: STACK)
    monkeypatch.setattr(settings, "lambda_client", home_lambda)
    aws = MagicMock(return_value=regional_lambda)
    monkeypatch.setattr(boto3, "client", aws)

    response = settings.handle_send_message({"id": STACK_ID}, {"phone": "+15555550100", "text": "hello"})

    assert response["statusCode"] == 200
    aws.assert_called_once_with("lambda", region_name=REGION)
    assert regional_lambda.invoke.call_args.kwargs["FunctionName"] == NOTIFICATION
    home_lambda.invoke.assert_not_called()


def test_scoped_schedules_use_stack_region_and_leave_other_stacks_alone(monkeypatch):
    from routes import schedules

    targets = {
        "owned": NOTIFICATION + ":live",
        "other": "arn:aws:lambda:eu-west-1:123456789012:function:another-notification",
    }
    remote = MagicMock()
    remote.get_paginator.return_value.paginate.return_value = [
        {"Schedules": [{"Name": name} for name in targets]}
    ]
    remote.get_schedule.side_effect = lambda Name: {"Target": {"Arn": targets[Name]}}
    aws = MagicMock(return_value=remote)
    monkeypatch.setattr(schedules.boto3, "client", aws)
    monkeypatch.setattr(schedules, "_get_all_registries", lambda: {STACK_ID: STACK})
    monkeypatch.setattr(schedules, "_get_registry", lambda _: STACK, raising=False)

    listing = schedules.handle_list_schedules({"stack_id": STACK_ID}, {})
    assert listing["statusCode"] == 200
    assert [row["name"] for row in json.loads(listing["body"])] == ["owned"]
    aws.assert_called_once_with("scheduler", region_name=REGION)

    refused = schedules.handle_delete_schedule({"stack_id": STACK_ID, "schedule_name": "other"}, {})
    assert refused["statusCode"] == 404
    remote.delete_schedule.assert_not_called()

    deleted = schedules.handle_delete_schedule({"stack_id": STACK_ID, "schedule_name": "owned"}, {})
    assert deleted["statusCode"] == 200
    assert all(call.kwargs["region_name"] == REGION for call in aws.call_args_list)
    remote.delete_schedule.assert_called_once_with(Name="owned")

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Schedules routes: list, delete."""
from __future__ import annotations

import json

import boto3
from botocore.exceptions import ClientError

from shared.auth import require_group
from shared.aws import REGION
from shared.http import error_response as _error, json_response as _json
from shared.registry import get_all_registries as _get_all_registries
from shared.registry import get_registry as _get_registry
from shared.resolver import app, from_legacy

def _function_name(arn_or_name: str) -> str:
    """Return a Lambda's name, including for alias-qualified target ARNs."""
    return arn_or_name.rsplit(":function:", 1)[-1].split(":", 1)[0]


def _stack_functions(config: dict) -> set[str]:
    outputs = config.get("outputs", {})
    functions = {
        _function_name(outputs[key])
        for key in ("webhook_lambda", "notification_lambda_arn")
        if outputs.get(key)
    }
    project, env = config.get("project"), config.get("environment")
    if project and env:
        functions.add(f"{env}-{project}-scheduler")
    return functions


def handle_list_schedules(params, _body):
    """List EventBridge schedules, optionally restricted to one registered stack."""
    stack_id = params.get("stack_id")
    try:
        if stack_id is None:
            region = REGION
            registries = _get_all_registries()
        else:
            config = _get_registry(stack_id)
            if not config:
                return _json(404, {"error": "Stack not found"})
            region = config.get("region") or REGION
            registries = {stack_id: config}
        scheduler_client = boto3.client("scheduler", region_name=region)
        lambda_to_stack = {
            name: sid
            for sid, cfg in registries.items()
            if (cfg.get("region") or REGION) == region
            for name in _stack_functions(cfg)
        }

        schedules = []
        paginator = scheduler_client.get_paginator("list_schedules")
        for page in paginator.paginate(MaxResults=100):
            for s in page.get("Schedules", []):
                name = s.get("Name", "")
                # Get full details
                try:
                    detail = scheduler_client.get_schedule(Name=name)
                except Exception:
                    continue
                target = detail.get("Target", {})
                target_arn = target.get("Arn", "")
                matched_stack = lambda_to_stack.get(_function_name(target_arn), "")
                if stack_id is not None and matched_stack != stack_id:
                    continue
                input_raw = target.get("Input", "{}")
                try:
                    input_data = json.loads(input_raw)
                except (json.JSONDecodeError, TypeError):
                    input_data = {}
                expression = detail.get("ScheduleExpression", "")
                is_cron = expression.startswith("cron(")
                is_at = expression.startswith("at(")
                schedules.append({
                    "name": name,
                    "state": detail.get("State", "UNKNOWN"),
                    "expression": expression,
                    # EventBridge omits the zone for an expression read in UTC.
                    "timezone": detail.get("ScheduleExpressionTimezone") or "UTC",
                    "type": "recurring" if is_cron else "one-shot" if is_at else "rate",
                    "stack": matched_stack,
                    "targetArn": target_arn,
                    "operation": input_data.get("operation", input_data.get("source", "")),
                    "phone": input_data.get("phone", input_data.get("data", {}).get("phone", "")),
                    "payload": input_data,
                    "createdAt": str(detail.get("CreationDate", "")),
                    "lastModified": str(detail.get("LastModificationDate", "")),
                })
        return _json(200, schedules)
    except Exception:
        return _error(500, "List schedules failed")


def handle_delete_schedule(params, _body):
    """Delete an EventBridge Scheduler schedule.

    A one-shot schedule deletes itself once it fires, so one listed a moment
    ago can be gone by the time it is cancelled. That answers 404, which the
    console counts as not found, not as a failed delete.
    """
    name = params["schedule_name"]
    stack_id = params.get("stack_id")
    try:
        config = None
        region = REGION
        if stack_id is not None:
            config = _get_registry(stack_id)
            if not config:
                return _json(404, {"error": "Stack not found"})
            region = config.get("region") or REGION

        scheduler_client = boto3.client("scheduler", region_name=region)
        if config is not None:
            target = scheduler_client.get_schedule(Name=name).get("Target", {})
            if _function_name(target.get("Arn", "")) not in _stack_functions(config):
                return _json(404, {"error": "Schedule not found"})
        scheduler_client.delete_schedule(Name=name)
        return _json(200, {"deleted": name})
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return _json(404, {"error": "Schedule not found"})
        return _error(500, "Delete schedule failed")
    except Exception:
        return _error(500, "Delete schedule failed")



@app.get("/api/schedules")
@require_group("operator")
def list_schedules():
    query = app.current_event.query_string_parameters or {}
    return from_legacy(handle_list_schedules({"stack_id": query.get("stack")}, {}))


@app.delete("/api/schedules/<schedule_name>")
@require_group("admin")
def delete_schedule(schedule_name: str):
    query = app.current_event.query_string_parameters or {}
    return from_legacy(
        handle_delete_schedule({"schedule_name": schedule_name, "stack_id": query.get("stack")}, {})
    )

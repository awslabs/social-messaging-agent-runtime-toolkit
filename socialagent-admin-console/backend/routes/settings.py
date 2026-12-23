# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Settings routes: admin settings + send-message proxy."""
from __future__ import annotations

import json
import re

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared.auth import require_group
from shared.aws import lambda_client, settings_table
from shared.http import error_response as _error, json_response as _json, request_id
from shared.registry import get_registry as _get_registry, template_prefix_for, template_base_prefix_for
from shared.resolver import app, current_body, from_legacy

logger = Logger(service="admin-console-backend", child=True)

_ARN = re.compile(r"arn:aws[a-z-]*:[^\s\"',]+")
_ACCOUNT_ID = re.compile(r"\b\d{12}\b")

# GET answers with this fixed value in place of a stored Slack webhook URL, and
# the update reads it back as "keep the stored URL".
SLACK_WEBHOOK_MASK = "********"


def _reason_text(detail: dict, refused: bool = False) -> str:
    """Where the notification Lambda put the reason, as it wrote it.

    A returned refusal carries its reason in the payload rather than in an
    exception: a send names it under ``body``, and the handler's other
    returned 4xx, from ``_bad_request``, under ``error``. A raised handler's
    payload has neither, so its ``errorMessage`` is read.
    """
    if refused:
        return str(detail.get("body") or detail.get("error") or "")
    return str(detail.get("errorMessage") or "")


def _safe_reason(detail: dict, refused: bool = False) -> str:
    """The notification Lambda's error, with ARNs and account ids masked.

    Operators need the reason (a template Meta rejected, a phone outside the
    allowed list); they do not need the role or resource identifiers boto
    puts in the same string.
    """
    error_type = str(detail.get("errorType") or "Error")[:80]
    message = _reason_text(detail, refused)
    message = _ACCOUNT_ID.sub("<account>", _ARN.sub("<arn>", message))
    return f"{error_type}: {message[:300]}" if message else error_type


def handle_get_settings(_params, _body):
    try:
        resp = settings_table.get_item(Key={"pk": "SETTINGS", "sk": "admin"})
        item = resp.get("Item", {})
        return _json(200, {
            "awsProfile": item.get("awsProfile", "default"),
            "defaultRegion": item.get("defaultRegion", "us-east-1"),
            "slackWebhookUrl": SLACK_WEBHOOK_MASK if item.get("slackWebhookUrl") else "",
            "notificationEmail": item.get("notificationEmail", ""),
            "degradationAlerts": item.get("degradationAlerts", True),
            "deploymentFailureAlerts": item.get("deploymentFailureAlerts", True),
        })
    except Exception:
        # Not defaults: the page would look normal, and saving that form
        # replaces the stored item with defaults, losing every saved setting.
        # Defaults are only for "no item saved yet", the success path above.
        return _error(500, "Could not load settings")


def handle_send_message(params, body):
    """Send a WhatsApp message by invoking the notification Lambda."""
    config = _get_registry(params["id"])
    if not config:
        return _json(404, {"error": "Stack not found"})
    notification_arn = config.get("outputs", {}).get("notification_lambda_arn", "")
    if not notification_arn:
        return _json(400, {"error": "No notification Lambda configured"})
    phone = body.get("phone", "")
    message_type = body.get("type", "text")  # text or template
    if not phone:
        return _json(400, {"error": "phone is required"})
    # memory_text and log_to_memory have the notification Lambda write the reply
    # to the conversation's memory, so the agent sees what the operator said.
    # This send is out-of-band (no agent turn is running), like EventContext.
    try:
        if message_type == "template":
            template_name = body.get("templateName", "")
            # Strip the stack's template prefix if present (provider adds it back)
            prefix = template_prefix_for(config)
            if template_name.startswith(prefix):
                template_name = template_name[len(prefix):]
            # Also strip the base prefix (e.g. "socialagent_" from "socialagent_reminder")
            base_prefix = template_base_prefix_for(config)
            if template_name.startswith(base_prefix):
                template_name = template_name[len(base_prefix):]
            payload = {
                "source": "socialagent",
                "operation": "send_template",
                "data": {
                    "phone": phone,
                    "template_name": template_name,
                    "language": body.get("language", "en"),
                    "params": body.get("parameters", []),
                    "log_to_memory": True,
                },
            }
        else:
            text = body.get("text", "")
            payload = {
                "source": "socialagent",
                "operation": "send_text",
                "data": {"phone": phone, "text": text, "memory_text": text},
            }
        resp = lambda_client.invoke(FunctionName=notification_arn, InvocationType="RequestResponse", Payload=json.dumps(payload))
        resp_payload = json.loads(resp["Payload"].read())
        # A handler that raised is reported in FunctionError, not as a transport
        # error, so the invoke itself "succeeds". Check it so anything Meta rejects
        # (a parameter-count mismatch, free text outside the 24h window) is reported
        # as a failure rather than as a sent message.
        function_error = resp.get("FunctionError")
        status = resp.get("StatusCode", 200)
        # A template Meta has not approved is not raised but returned: the handler
        # answers a 400 whose body names the template, language and status, so
        # Lambda does not retry the refusal. The invoke is a 200 and there is no
        # FunctionError, so the handler's own statusCode is what says nothing was
        # sent; without it the console would report a refused template as sent.
        handler_status = resp_payload.get("statusCode") if isinstance(resp_payload, dict) else None
        handler_refused = isinstance(handler_status, int) and not 200 <= handler_status < 300
        if function_error or not 200 <= int(status) < 300 or handler_refused:
            # A raised handler's payload is its exception: message, type and
            # stack trace, with ARNs and file paths. Log it; the browser gets
            # where to look. The notification Lambda logs the same error, so it
            # also shows in the stack's Errors tab.
            rid = request_id()
            detail = resp_payload if isinstance(resp_payload, dict) else {}
            returned = handler_refused and not function_error
            logger.error("send_message_failed", extra={
                "request_id": rid,
                "function_error": function_error,
                "invoke_status": status,
                "handler_status": handler_status,
                "error_type": detail.get("errorType"),
                "error_message": _reason_text(detail, returned) or None,
            })
            if returned:
                # A returned refusal has no exception to unpack; its reason is
                # already written for the operator.
                reason = _safe_reason(detail, refused=True)
            else:
                reason = _safe_reason(detail)
            return _json(502, {
                "sent": False,
                "phone": phone,
                "error": f"Send failed: {reason}",
                "requestId": rid,
            })
        return _json(200, {"sent": True, "phone": phone, "response": resp_payload})
    except Exception:
        return _error(500, "Send message failed")


def handle_update_settings(_params, body):
    # Keys last, so a body carrying pk/sk cannot redirect the write to another
    # item, such as the health-probe counter that routes/stacks.py subtracts from
    # Lambda invocations.
    item = {**(body or {}), "pk": "SETTINGS", "sk": "admin"}
    slack_webhook_url = item.get("slackWebhookUrl")
    if slack_webhook_url is not None and not isinstance(slack_webhook_url, str):
        return _json(400, {"error": "Enter the Slack webhook URL as text, or clear it"})
    # The page sends back the mask GET gave it, and put_item replaces the whole
    # item, so the mask means "keep the stored URL". A failed read writes
    # nothing rather than store the mask or drop the URL, and the write is
    # conditional so a URL another admin changed or cleared since the read is
    # not brought back.
    condition = {}
    if slack_webhook_url == SLACK_WEBHOOK_MASK:
        try:
            stored = settings_table.get_item(Key={"pk": "SETTINGS", "sk": "admin"}).get("Item", {})
        except Exception:
            return _error(500, "Could not save settings")
        if "slackWebhookUrl" in stored:
            item["slackWebhookUrl"] = stored["slackWebhookUrl"]
            condition = {
                "ConditionExpression": "slackWebhookUrl = :seen",
                "ExpressionAttributeValues": {":seen": stored["slackWebhookUrl"]},
            }
        else:
            del item["slackWebhookUrl"]
            condition = {"ConditionExpression": "attribute_not_exists(slackWebhookUrl)"}
    elif slack_webhook_url and "****" in slack_webhook_url:
        # A Slack webhook URL never contains ****: this is the mask typed into.
        return _json(400, {"error": "Enter the whole Slack webhook URL, or clear it"})
    try:
        settings_table.put_item(Item=item, **condition)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code == "ConditionalCheckFailedException":
            return _json(409, {"error": "Settings changed, reload the page and save again"})
        if code == "ValidationException":
            return _error(400, "Could not save settings")
        # Throttling, a missing permission, ...: not the admin's input.
        return _error(500, "Could not save settings")
    except Exception:
        # DynamoDB rejects floats, among others. Unhandled, API Gateway would
        # return a bodyless 502.
        return _error(400, "Could not save settings")
    return _json(200, {"status": "saved"})



@app.get("/api/settings")
@require_group("operator")
def get_settings():
    return from_legacy(handle_get_settings({}, {}))


@app.put("/api/settings")
@require_group("admin")
def update_settings():
    return from_legacy(handle_update_settings({}, current_body()))


@app.put("/api/stacks/<id>/send-message")
@require_group("operator")
def send_message(id: str):
    return from_legacy(handle_send_message({"id": id}, current_body()))

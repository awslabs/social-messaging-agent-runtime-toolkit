# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Static checks for the event API's integration with its SNS topic."""

import re
from pathlib import Path

EVENT_API_TF = (
    Path(__file__).resolve().parents[1]
    / "infra-terraform"
    / "modules"
    / "event-api"
    / "main.tf"
)


def _resource(tf: str, kind: str, name: str) -> str:
    match = re.search(rf'resource "{kind}" "{name}" \{{(.*?)\n\}}', tf, re.DOTALL)
    assert match, f"{kind}.{name} not found"
    return match.group(1)


def test_integration_takes_only_json_bodies():
    """Only application/json has a template, and any other Content-Type gets a 415."""
    integration = _resource(
        EVENT_API_TF.read_text(), "aws_api_gateway_integration", "sns"
    )
    assert re.search(r'^\s*passthrough_behavior\s*=\s*"NEVER"', integration, re.M)
    templates = re.search(r"request_templates\s*=\s*\{(.*?)\}", integration)
    assert templates, "request_templates not found"
    assert re.findall(r'"([\w./+-]+)"\s*=', templates.group(1)) == ["application/json"]


def test_deployment_snapshots_the_passthrough_setting():
    """A change to passthrough_behavior must reach the stage on the next apply.

    The redeployment trigger hashes either the whole integration or a list of
    its attributes; a list must name passthrough_behavior.
    """
    deployment = _resource(
        EVENT_API_TF.read_text(), "aws_api_gateway_deployment", "events"
    )
    trigger = re.search(
        r"redeployment\s*=\s*sha1\(jsonencode\(\[(.*?)\]\)\)", deployment, re.DOTALL
    )
    assert trigger, "redeployment trigger not found"
    inputs = {value.strip() for value in trigger.group(1).split(",") if value.strip()}
    named = {
        value for value in inputs if value.startswith("aws_api_gateway_integration.sns")
    }
    assert named, "the trigger does not cover aws_api_gateway_integration.sns"
    assert named & {
        "aws_api_gateway_integration.sns",
        "aws_api_gateway_integration.sns.passthrough_behavior",
    }, "the trigger lists the integration's attributes without passthrough_behavior"


def test_an_existing_stack_keeps_its_passthrough_setting():
    """Changing passthrough_behavior replaces the integration, and on a deployed
    stack the replacement inherits the deployment's create_before_destroy: its
    destroy deletes the integration the create just wrote. So the setting
    applies to new stacks only, and an upgrade plans no change to it."""
    integration = _resource(
        EVENT_API_TF.read_text(), "aws_api_gateway_integration", "sns"
    )
    lifecycle = re.search(r"lifecycle\s*\{(.*?)\}", integration, re.DOTALL)
    assert lifecycle, "the integration has no lifecycle block"
    ignored = re.search(r"ignore_changes\s*=\s*\[(.*?)\]", lifecycle.group(1))
    assert ignored and "passthrough_behavior" in ignored.group(1), (
        "an upgrade would replace the live integration"
    )

#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
E2E smoke tests against a deployed SMART stack.

Reads connection info from socialagent.<env>.yaml and invokes the AgentCore Runtime
directly. Tests the full agent loop: prompt -> LLM -> tools -> response.

The credentials need bedrock-agentcore:InvokeAgentRuntime on the stack's runtime,
scheduler:ListSchedules, which the scheduling check uses to read back the reminder the
turn created, and kms:Encrypt on the grant key below.

Each invoke carries a recipient grant for the test phone, as the webhook's do,
so the agent's immediate sends, typing and schedules go out. The script mints it
with the stack's key: outputs.recipient_grant_key_arn (written by
`socialagent config sync` and `deploy`), or RECIPIENT_GRANT_KEY_ARN to override.
The key policy lets a role encrypt with it only when the role is in the stack's
recipient_grant_test_minter_arns (set under `terraform:` on a test stack); for
an assumed role that is the role ARN, not the session ARN. Its one Allow, to the
account root, defers to IAM, so the role, which must be in the stack's account,
also needs kms:Encrypt on the key in its IAM policy. That policy can require the
encryption context socialagent:purpose=recipient-grant, which every mint sends.

Each invoke names the stack's memory id, outputs.memory_id, as the webhook's do.
The test conversations are kept in the stack's AgentCore Memory under the test
phone.

Usage:
    cd projects/<your-bot>
    AWS_PROFILE=<profile> python ../../scripts/e2e_test.py
    AWS_PROFILE=<profile> python ../../scripts/e2e_test.py --env prod
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

import boto3
import yaml

from socialagent.config import GrantConfig
from socialagent.grants import mint_grant

PHONE = "+5215500000000"
DIGITS = "5215500000000"
PASS = "\033[32mPASS\033[0m"
FAIL = "\033[31mFAIL\033[0m"
SKIP = "\033[33mSKIP\033[0m"


def load_config(env: str) -> dict:
    path = Path.cwd() / f"socialagent.{env}.yaml"
    if not path.exists():
        print(f"{FAIL} Config not found: {path}")
        print(f"  Run: socialagent config init --env {env} && socialagent config sync --env {env}")
        sys.exit(1)
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def grant_minter(config: dict, kms_client=None) -> Callable[[], str]:
    """A function that mints a fresh grant for PHONE; exits first without a key."""
    outputs = config.get("outputs") or {}
    key_arn = GrantConfig.from_env().key_arn or outputs.get("recipient_grant_key_arn", "")
    if not key_arn:
        print(f"{FAIL} No recipient grant key: outputs.recipient_grant_key_arn is empty")
        print("  Run: socialagent config sync --env <env>, or set RECIPIENT_GRANT_KEY_ARN")
        print("  The role this script runs as must be in terraform.recipient_grant_test_minter_arns")
        sys.exit(1)
    # Minted per invoke: a grant lasts 15 minutes and a run can take longer.
    return lambda: mint_grant(PHONE, source="conversation", key_arn=key_arn, kms_client=kms_client)


def stack_memory_id(config: dict) -> str:
    """The stack's memory id; exits first without one.

    The turns use the stack's AgentCore Memory, as the webhook's do.
    """
    memory_id = (config.get("outputs") or {}).get("memory_id", "")
    if not memory_id:
        print(f"{FAIL} No memory id: outputs.memory_id is empty")
        print("  Run: socialagent config sync --env <env>")
        sys.exit(1)
    return memory_id


def invoke(client, runtime_arn: str, prompt: str, session_id: str, memory_id: str, *, mint: Callable[[], str]) -> str:
    ts = int(time.time())
    payload = {
        "prompt": prompt,
        "phone": PHONE,
        "socialagent": {
            "version": 1,
            "memory_id": memory_id,
            "session_id": f"whatsapp-session-conversation-e2e-{session_id}",
            "actor_id": DIGITS,
            "message_id": f"e2e-{ts}",
            "message_type": "text",
            "region": "us-east-1",
            "grant": mint(),
        },
    }
    # runtimeSessionId must be >= 33 chars
    runtime_session = f"e2e-smoke-test-session-{session_id}-{ts}"
    resp = client.invoke_agent_runtime(
        agentRuntimeArn=runtime_arn,
        runtimeSessionId=runtime_session,
        payload=json.dumps(payload),
    )
    body = resp["response"]
    raw = body.read() if hasattr(body, "read") else body
    result = json.loads(raw)
    return result.get("result", str(result))


def test_greeting(client, arn, memory_id, mint) -> bool:
    text = invoke(client, arn, "Hi, what can you do?", f"greeting-{int(time.time())}", memory_id, mint=mint)
    ok = len(text) > 20
    print(f"  {PASS if ok else FAIL} Greeting response ({len(text)} chars)")
    if not ok:
        print(f"    Response: {text[:200]}")
    return ok


def test_whatsapp_formatting(client, arn, memory_id, mint) -> bool:
    text = invoke(client, arn, "List 3 things you can help with", f"fmt-{int(time.time())}", memory_id, mint=mint)
    has_bold = "*" in text
    has_emoji = any(ord(c) > 0x1F600 for c in text)
    ok = has_bold or has_emoji
    print(f"  {PASS if ok else FAIL} WhatsApp formatting (bold={has_bold}, emoji={has_emoji})")
    if not ok:
        print(f"    Response: {text[:200]}")
    return ok


def test_remember_recall(client, arn, memory_id, mint) -> bool:
    session = f"state-{int(time.time())}"

    # Remember
    text = invoke(client, arn, "Remember that my favorite color is blue", session, memory_id, mint=mint)
    stored = any(w in text.lower() for w in ["stored", "remember", "noted", "got it", "blue", "save"])
    print(f"  {PASS if stored else FAIL} Remember tool (response mentions storage)")

    if not stored:
        print(f"    Response: {text[:200]}")
        return False

    # Recall
    time.sleep(2)
    text = invoke(client, arn, "What is my favorite color?", session, memory_id, mint=mint)
    recalled = "blue" in text.lower()
    print(f"  {PASS if recalled else FAIL} Recall tool (response contains 'blue')")
    if not recalled:
        print(f"    Response: {text[:200]}")
    return stored and recalled


def schedule_prefix(env: str, project: str) -> str:
    """The name prefix of the test phone's schedules on the stack.

    The stack names a schedule {env}-{project}-{schedule id}. This covers the ids the
    runtime generates, {digits}-{operation}-{hash}, which every personal-assistant tool
    uses; an id the runtime also counts as the phone's, a trailing <label>-{digits}, does
    not start with the digits and is not listed (docs/events-scheduling.md).
    """
    return f"{env}-{project}-{DIGITS}-"


def schedule_names(scheduler, prefix: str) -> set[str]:
    names: set[str] = set()
    for page in scheduler.get_paginator("list_schedules").paginate(NamePrefix=prefix):
        names.update(s["Name"] for s in page["Schedules"])
    return names


def test_scheduling(client, arn, memory_id, mint, scheduler, prefix: str) -> bool:
    # The reply's wording follows the blueprint's language, so the check is the schedule the
    # turn created for the test phone, read back from EventBridge Scheduler.
    before = schedule_names(scheduler, prefix)
    text = invoke(client, arn, "Remind me in 5 minutes to drink water", f"sched-{int(time.time())}", memory_id, mint=mint)
    created = sorted(schedule_names(scheduler, prefix) - before)
    ok = bool(created)
    print(f"  {PASS if ok else FAIL} Schedule reminder ({', '.join(created) or 'no new schedule'})")
    if not ok:
        print(f"    Response: {text[:200]}")
    return ok


def main():
    parser = argparse.ArgumentParser(description="SMART E2E smoke tests")
    parser.add_argument("--env", default="dev", help="Environment (reads socialagent.<env>.yaml)")
    args = parser.parse_args()

    config = load_config(args.env)
    arn = config["outputs"]["runtime_arn"]
    memory_id = stack_memory_id(config)
    project = config.get("project", "?")
    env = config.get("environment", args.env)

    print(f"\nSMART E2E Tests — {project}-{env}")
    print(f"Runtime: {arn}")
    print(f"Memory:  {memory_id}\n")

    # Before any call, so a missing key stops the run with nothing invoked.
    mint = grant_minter(config)
    region = config.get("region", "us-east-1")
    client = boto3.client("bedrock-agentcore", region_name=region)
    scheduler = boto3.client("scheduler", region_name=region)
    prefix = schedule_prefix(env, project)

    tests = [
        ("Agent responds to greeting", lambda: test_greeting(client, arn, memory_id, mint)),
        ("WhatsApp formatting", lambda: test_whatsapp_formatting(client, arn, memory_id, mint)),
        ("Remember + Recall", lambda: test_remember_recall(client, arn, memory_id, mint)),
        ("Scheduling", lambda: test_scheduling(client, arn, memory_id, mint, scheduler, prefix)),
    ]

    results = []
    for name, fn in tests:
        print(f"\n[{name}]")
        try:
            results.append(fn())
        except Exception as e:
            print(f"  {FAIL} Exception: {e}")
            results.append(False)

    passed = sum(results)
    total = len(results)
    print(f"\n{'=' * 40}")
    print(f"Results: {passed}/{total} passed")

    if passed == total:
        print(f"\n{PASS} All tests passed!")
    else:
        print(f"\n{FAIL} {total - passed} test(s) failed")
        sys.exit(1)


if __name__ == "__main__":
    main()

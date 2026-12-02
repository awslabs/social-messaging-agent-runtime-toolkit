#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
List a stack's EventBridge schedules with their owner, read-only.

A firing carries the Input its creator wrote, not the schedule's name, so no
Lambda can tell at fire time whether the phone a schedule sends to is the
owner its name encodes. This reads the real names and flags what to look at
by hand when upgrading:

- ``ownerless``: no owner in the name, so no user's list, cancel or cap sees it.
- ``mismatch``: the Input's ``data.phone`` is not the owner.

It calls only ListSchedules and GetSchedule, and phones print masked.

Usage:
    AWS_PROFILE=<profile> python scripts/audit_schedules.py --prefix <env>-<project> --region us-east-1
"""

from __future__ import annotations

import argparse
import json
import sys

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from socialagent.scheduler.rules import owns, schedule_owner
from socialagent.utils.phone import mask_phone


def _names(client, prefix: str) -> list[str]:
    names: list[str] = []
    list_kwargs: dict = {"NamePrefix": prefix, "MaxResults": 100}
    while True:
        resp = client.list_schedules(**list_kwargs)
        names.extend(s["Name"] for s in resp.get("Schedules", []))
        if not resp.get("NextToken"):
            return names
        list_kwargs["NextToken"] = resp["NextToken"]


def _input_phone(client, name: str) -> str | None:
    """The phone a schedule's Input sends to, "" when it names none, None unreadable."""
    try:
        detail = client.get_schedule(Name=name)
        payload = json.loads(detail.get("Target", {}).get("Input") or "{}")
    except (ClientError, BotoCoreError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data")
    phone = data.get("phone") if isinstance(data, dict) else None
    # schedule_message() payloads carry the phone at the top level.
    phone = phone or payload.get("phone")
    return phone if isinstance(phone, str) else ""


def audit(client, prefix: str) -> list[dict]:
    """One row per schedule under ``prefix``: name, owner, masked phone, flags."""
    rows = []
    for name in _names(client, prefix):
        owner = schedule_owner(name, prefix)
        phone = _input_phone(client, name)
        flags = []
        if phone is None:
            flags.append("unreadable")
        elif not owner:
            flags.append("ownerless")
        elif not owns(name, phone, prefix):
            flags.append("mismatch")
        rows.append(
            {
                "name": name,
                "owner": owner,
                "phone": mask_phone(phone) if phone else "",
                "flags": flags,
            }
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0].strip())
    parser.add_argument(
        "--prefix", required=True, help="the stack's SCHEDULER_PREFIX, e.g. dev-bot"
    )
    parser.add_argument("--region", default="us-east-1")
    args = parser.parse_args(argv)

    client = boto3.client("scheduler", region_name=args.region)
    rows = audit(client, args.prefix)
    for row in rows:
        print(
            f"{row['name']}\towner={row['owner'] or '-'}\t"
            f"phone={row['phone'] or '-'}\t{','.join(row['flags']) or 'ok'}"
        )
    flagged = sum(1 for row in rows if row["flags"])
    print(f"{len(rows)} schedule(s), {flagged} flagged")
    return 0


if __name__ == "__main__":
    sys.exit(main())

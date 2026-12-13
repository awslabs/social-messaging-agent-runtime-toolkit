# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""scripts/audit_schedules.py: a read-only list of the stack's schedules.

A firing carries the Input its creator wrote, not the schedule's name, so the
Lambdas cannot tell at fire time whether a schedule's phone is the owner its
name encodes. The audit reads the real names and flags the schedules to look
at by hand when upgrading: ``ownerless`` (no owner in the name) and
``mismatch`` (``data.phone`` is not the owner). It only reads.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit_schedules.py"
PREFIX = "dev-bot"
DIGITS = "525555550100"
OTHER = "15555550100"


def _load():
    spec = importlib.util.spec_from_file_location("audit_schedules", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StubScheduler:
    """Answers ListSchedules and GetSchedule; any other call is recorded."""

    def __init__(self, schedules: dict[str, dict]):
        self.schedules = schedules
        self.other_calls: list[str] = []

    def list_schedules(self, **kwargs):
        names = sorted(n for n in self.schedules if n.startswith(kwargs["NamePrefix"]))
        if "NextToken" not in kwargs:
            return {"Schedules": [{"Name": n} for n in names[:1]], "NextToken": "2"}
        return {"Schedules": [{"Name": n} for n in names[1:]]}

    def get_schedule(self, Name):
        return {"Name": Name, "Target": {"Input": json.dumps(self.schedules[Name])}}

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.other_calls.append(name)

        return record


def _input(phone: str) -> dict:
    return {"source": "socialagent", "operation": "reminder", "data": {"phone": phone}}


@pytest.fixture
def client():
    return StubScheduler(
        {
            f"{PREFIX}-{DIGITS}-reminder-abcd1234": _input(f"+{DIGITS}"),
            f"{PREFIX}-reminder-5215555550100": _input(f"+{DIGITS}"),
            f"{PREFIX}-{DIGITS}-reminder-ffff0000": _input(f"+{OTHER}"),
            f"{PREFIX}-order-{DIGITS}-followup": _input(f"+{DIGITS}"),
            f"{PREFIX}-{DIGITS}-checkin-00000000": {"source": "socialagent"},
        }
    )


def test_it_flags_ownerless_and_mismatched_schedules(client):
    rows = {row["name"]: row for row in _load().audit(client, PREFIX)}
    assert len(rows) == 5
    assert rows[f"{PREFIX}-{DIGITS}-reminder-abcd1234"]["flags"] == []
    assert rows[f"{PREFIX}-reminder-5215555550100"]["flags"] == []
    assert rows[f"{PREFIX}-{DIGITS}-reminder-ffff0000"]["flags"] == ["mismatch"]
    assert rows[f"{PREFIX}-order-{DIGITS}-followup"]["flags"] == ["ownerless"]
    assert rows[f"{PREFIX}-{DIGITS}-checkin-00000000"]["flags"] == ["mismatch"]
    assert rows[f"{PREFIX}-{DIGITS}-reminder-abcd1234"]["owner"] == DIGITS


def test_it_prints_masked_phones_and_writes_nothing(client, capsys, monkeypatch):
    module = _load()
    monkeypatch.setattr(module.boto3, "client", lambda *a, **k: client)
    assert module.main(["--prefix", PREFIX, "--region", "us-east-1"]) == 0
    out = capsys.readouterr().out
    assert "mismatch" in out and "ownerless" in out
    assert f"+{OTHER}" not in out
    assert "+...0100" in out
    assert client.other_calls == []

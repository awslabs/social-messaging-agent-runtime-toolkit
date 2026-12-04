# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every blueprint loads the runtime's configuration at start, and its tests
get the dev sentinels (ADR-0013's import contract).

``socialagent_runtime.config`` loads on first use, so an agent that never
imports it at module level would start without ``NOTIFICATION_LAMBDA_ARN`` and
fail every message instead of refusing to start.
"""

from __future__ import annotations

import ast
import os
import runpy
from pathlib import Path

import pytest

from socialagent.cli.dev import _DEV_ENV
from socialagent.constants import DEV_MODE_VALUE

BLUEPRINTS = Path(__file__).resolve().parent.parent / "blueprints"
NAMES = sorted(p.name for p in BLUEPRINTS.iterdir() if (p / "agent.py").is_file())
RUNTIME_SENTINELS = (
    "NOTIFICATION_LAMBDA_ARN",
    "STATE_TABLE_NAME",
    "SCHEDULER_ROLE_ARN",
    "MEMORY_ID",
)


def _imports_config_at_module_level(tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, ast.Import) and any(
            alias.name == "socialagent_runtime.config" for alias in node.names
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "socialagent_runtime.config"
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "socialagent_runtime"
            and any(alias.name == "config" for alias in node.names)
        ):
            return True
    return False


def test_every_blueprint_is_checked():
    assert {"minimal", "personal-assistant", "appointment-scheduler"} <= set(NAMES)


@pytest.mark.parametrize("name", NAMES)
def test_agent_imports_the_runtime_config_at_module_level(name):
    tree = ast.parse((BLUEPRINTS / name / "agent.py").read_text(encoding="utf-8"))
    assert _imports_config_at_module_level(tree), (
        f"blueprints/{name}/agent.py must import socialagent_runtime.config at module "
        "level, so a missing NOTIFICATION_LAMBDA_ARN stops the agent at start"
    )


@pytest.mark.parametrize("name", NAMES)
def test_tests_conftest_sets_the_dev_sentinels(name, monkeypatch):
    for var in RUNTIME_SENTINELS:
        monkeypatch.delenv(var, raising=False)
    runpy.run_path(str(BLUEPRINTS / name / "tests" / "conftest.py"))
    for var in RUNTIME_SENTINELS:
        assert os.environ[var] == DEV_MODE_VALUE == _DEV_ENV[var]


@pytest.mark.parametrize("name", NAMES)
def test_tests_conftest_keeps_a_value_already_set(name, monkeypatch):
    monkeypatch.setenv(
        "NOTIFICATION_LAMBDA_ARN", "arn:aws:lambda:us-east-1:000000000000:function:x"
    )
    runpy.run_path(str(BLUEPRINTS / name / "tests" / "conftest.py"))
    assert os.environ["NOTIFICATION_LAMBDA_ARN"].startswith("arn:aws:lambda:")

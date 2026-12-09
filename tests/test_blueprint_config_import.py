# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every blueprint loads the runtime's configuration at start, and its tests
get the dev sentinels (ADR-0013's import contract).

``socialagent_runtime.config`` loads on first use, so an agent that never
imports it at module level would start without ``NOTIFICATION_LAMBDA_ARN`` and
fail every message instead of refusing to start.
"""

from __future__ import annotations

import argparse
import ast
import os
import runpy
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from socialagent.cli.dev import _DEV_ENV
from socialagent.cli.init import cmd_init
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


def _runs_the_server_only_as_a_script(tree: ast.Module) -> bool:
    """``app.run()`` sits under ``if __name__ == "__main__":`` and nowhere else
    at module level, so importing ``agent.py`` does not start the server."""
    for node in tree.body:
        if isinstance(node, ast.Expr) and ast.unparse(node) == "app.run()":
            return False
    return any(
        isinstance(node, ast.If)
        and ast.unparse(node.test) == "__name__ == '__main__'"
        and any(ast.unparse(stmt) == "app.run()" for stmt in node.body)
        for node in tree.body
    )


@pytest.mark.parametrize("name", NAMES)
def test_agent_starts_the_server_only_when_run_as_a_script(name):
    tree = ast.parse((BLUEPRINTS / name / "agent.py").read_text(encoding="utf-8"))
    assert _runs_the_server_only_as_a_script(tree), (
        f"blueprints/{name}/agent.py must call app.run() only under "
        "`if __name__ == '__main__':`, so a project's tests can import it"
    )


@pytest.mark.parametrize("name", NAMES)
def test_tests_conftest_sets_the_dev_sentinels(name):
    with mock.patch.dict(os.environ):
        for var in RUNTIME_SENTINELS:
            os.environ.pop(var, None)
        runpy.run_path(str(BLUEPRINTS / name / "tests" / "conftest.py"))
        for var in RUNTIME_SENTINELS:
            assert os.environ[var] == DEV_MODE_VALUE == _DEV_ENV[var]


@pytest.mark.parametrize("name", NAMES)
def test_tests_conftest_keeps_a_value_already_set(name):
    arn = "arn:aws:lambda:us-east-1:000000000000:function:x"
    with mock.patch.dict(os.environ, {"NOTIFICATION_LAMBDA_ARN": arn}):
        runpy.run_path(str(BLUEPRINTS / name / "tests" / "conftest.py"))
        assert os.environ["NOTIFICATION_LAMBDA_ARN"] == arn


_PROJECT_TEST = """
import os

import agent
import socialagent_runtime
from socialagent_runtime.config import config


def test_the_project_imports_from_its_own_tests():
    assert agent.app is not None
    assert socialagent_runtime.messages is not None
    assert config is not None
    assert os.environ["NOTIFICATION_LAMBDA_ARN"] == "__socialagent_dev__"
"""


@pytest.mark.parametrize("name", NAMES)
def test_plain_pytest_runs_in_a_scaffolded_project(name, tmp_path, monkeypatch):
    """A plain ``pytest`` from the project root imports ``agent.py``,
    ``socialagent_runtime`` and the configuration with no settings, which the
    blueprint's ``pytest.ini`` (``pythonpath = .``) and ``tests/conftest.py``
    make possible. ``-P`` keeps the working directory off ``sys.path``, as the
    ``pytest`` command does, unlike ``python -m pytest``."""
    monkeypatch.chdir(tmp_path)
    cmd_init(argparse.Namespace(name="bot", blueprint=name, list_blueprints=False))
    project = tmp_path / "bot"
    (project / "tests" / "test_imports.py").write_text(_PROJECT_TEST, encoding="utf-8")
    # No AWS environment: personal-assistant's agent.py builds a BedrockModel at
    # import, which resolves the developer's credentials (and fails on an
    # expired credential_process session) though it makes no request.
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in RUNTIME_SENTINELS and k != "PYTHONPATH" and not k.startswith("AWS_")
    }
    env["AWS_CONFIG_FILE"] = os.devnull
    env["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
    env["AWS_EC2_METADATA_DISABLED"] = "true"
    result = subprocess.run(
        [sys.executable, "-P", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]

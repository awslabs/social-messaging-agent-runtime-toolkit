# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The merge gate checks every pull request from the API and runs none of its code.

GATED_PATHS is read from .github/workflows/merge-gate.yml, so the tests check
the pattern CI runs. They catch mistakes in the workflow; what stops a pull
request from changing it is that .github/ is itself a gated path."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "merge-gate.yml"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"

# The files each Dependabot ecosystem in .github/dependabot.yml edits, relative
# to the update's directory.
ECOSYSTEM_FILES = {
    "uv": ["pyproject.toml", "uv.lock"],
    "pip": ["requirements.txt"],
    "npm": ["package.json", "package-lock.json"],
    "terraform": [".terraform.lock.hcl", "versions.tf"],
    "github-actions": [".github/workflows/ci.yml"],
}


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _gated(path: str) -> bool:
    return re.search(_workflow()["env"]["GATED_PATHS"], path) is not None


@pytest.mark.parametrize(
    "path",
    [
        "src/socialagent/app.py",
        "packages/socialagent-runtime/notify.py",
        "blueprints/minimal/agent.py",
        "recipes/voice-reply/tool.py",
        "scripts/check_license_headers.sh",
        "infra-terraform/modules/iam/main.tf",
        "socialagent-admin-console/backend/handler.py",
        "socialagent-admin-console/infra-terraform/main.tf",
        "socialagent-admin-console/package.json",
        "socialagent-admin-console/package-lock.json",
        "pyproject.toml",
        "uv.lock",
        ".ash.yaml",
        "Makefile",
        ".github/CODEOWNERS",
        ".github/workflows/merge-gate.yml",
        "docs/threat-model.md",
        "docs/threat-model.json",
        # A file that replaces a gated directory.
        "src",
    ],
)
def test_gated_paths(path):
    assert _gated(path)


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "CHANGELOG.md",
        "docs/architecture.md",
        "docs/adr/README.md",
        "docs/threat-model.md.bak",
        "tests/conftest.py",
        "socialagent-admin-console/src/App.tsx",
        "socialagent-admin-console/Makefile",
        "blueprints-old/agent.py",
        "srcx/a.py",
    ],
)
def test_ungated_paths(path):
    assert not _gated(path)


def test_every_dependabot_update_is_gated():
    updates = yaml.safe_load(DEPENDABOT.read_text())["updates"]
    for update in updates:
        files = ECOSYSTEM_FILES[update["package-ecosystem"]]
        for directory in update.get("directories", [update.get("directory")]):
            for name in files:
                path = f"{directory.strip('/')}/{name}".lstrip("/")
                assert _gated(path), path


def test_runs_on_every_pull_request():
    workflow = _workflow()
    # PyYAML reads the bare key `on` as True.
    trigger = workflow[True]
    assert list(trigger) == ["pull_request_target"]
    assert trigger["pull_request_target"] == {
        "types": ["opened", "synchronize", "reopened"]
    }


def test_runs_no_pull_request_code():
    workflow = _workflow()
    assert workflow["permissions"] == {}
    assert "checkout" not in WORKFLOW.read_text()
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            assert "uses" not in step
            assert "${{" not in step.get("run", "")


def test_result_reports_unless_cancelled():
    jobs = _workflow()["jobs"]
    result = jobs["result"]
    assert result["if"] == "${{ !cancelled() }}"
    assert set(result["needs"]) == set(jobs) - {"result"}


def test_status_is_set_first_and_last():
    jobs = _workflow()["jobs"]
    first = jobs["paths"]["steps"][0]["run"].split("gh api", 2)[1]
    assert first.startswith(' -X POST "repos/$REPO/statuses/$HEAD_SHA"')
    assert "context=merge-gate" in first and "state=pending" in first
    assert "context=merge-gate" in jobs["result"]["steps"][-1]["run"]
    # Only the two jobs that set the status may write, and only statuses.
    for key, job in jobs.items():
        writes = {
            scope for scope, level in job["permissions"].items() if level != "read"
        }
        assert writes == ({"statuses"} if key in {"paths", "result"} else set()), key


def test_sign_off_comes_from_the_environment():
    assert _workflow()["jobs"]["approval"]["environment"] == "merge-gate"

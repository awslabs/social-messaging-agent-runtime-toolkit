# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The merge gate checks every pull request from the API and runs none of its code.

GATED_PATHS is read from .github/workflows/merge-gate.yml, so the tests check
the pattern CI runs. They catch mistakes in the workflow; what stops a pull
request from changing it is that .github/ is itself a gated path."""

import json
import re
import shutil
import subprocess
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


def _step() -> dict:
    return _workflow()["jobs"]["approval"]["steps"][0]


def test_sign_off_reads_the_commits():
    assert _workflow()["jobs"]["approval"]["permissions"] == {
        "actions": "read",
        "contents": "read",
        "pull-requests": "read",
    }
    step = _step()
    # Whitespace-insensitive, so the query can be reindented.
    query = " ".join(step["env"]["QUERY"].split())
    for selection in (
        "pullRequest(number: $number) { headRefOid",
        "commits(first: 100, after: $endCursor) { totalCount"
        " pageInfo { hasNextPage endCursor }",
        "committer { email user { login } }",
        "authors(first: 25) { totalCount nodes { email user { login } } }",
    ):
        assert selection in query, selection
    for name in ("INCOMPLETE", "NOT_ELIGIBLE", "REFUSALS", "UNLINKED"):
        assert f'"${name}"' in step["run"], name
    assert (
        '--arg author "$PR_AUTHOR" --arg actor "$ACTOR" '
        '--arg triggering "$TRIGGERING_ACTOR"' in step["run"]
    )


# A full SHA, as the approval comment must name it.
HEAD = "ab12" * 10


def _commit(committer: dict, *authors: dict, total: int | None = None) -> dict:
    return {
        "commit": {
            "committer": committer,
            "authors": {
                "totalCount": len(authors) if total is None else total,
                "nodes": list(authors),
            },
        }
    }


def _person(email: str, login: str | None) -> dict:
    return {"email": email, "user": None if login is None else {"login": login}}


# The commits of a pull request: a contributor's commit co-authored by
# maintainer-b and rebased by maintainer-d; the merge commit maintainer-c made
# with "Update branch", which GitHub commits; and a commit whose committer has
# an email linked to no account.
NODES = [
    _commit(
        _person("d@example.com", "Maintainer-D"),
        _person("c@example.com", "Contributor"),
        _person("b@example.com", "Maintainer-B"),
        _person("x@example.com", None),
        _person("49699333+dependabot[bot]@users.noreply.github.com", None),
    ),
    _commit(
        _person("noreply@github.com", None), _person("m@example.com", "maintainer-c")
    ),
    _commit(_person("e@corp.example", None), _person("c@example.com", "Contributor")),
]


def _page(nodes: list, total: int | None = 3, head: str = HEAD) -> dict:
    return {"headRefOid": head, "commits": {"totalCount": total, "nodes": nodes}}


def _jq(*args: str, data: str) -> str:
    return subprocess.run(
        ["jq", *args], input=data, capture_output=True, text=True, check=True
    ).stdout.strip()


def _pages(*pages: dict) -> str:
    return "\n".join(json.dumps(page) for page in pages)


needs_jq = pytest.mark.skipif(
    shutil.which("jq") is None, reason="needs jq, as the runner has"
)

COMMIT_GAP = "Could not list every commit"
AUTHOR_GAP = "Could not list every author"


@needs_jq
@pytest.mark.parametrize(
    ("pages", "reason"),
    [
        ([_page(NODES)], ""),
        ([_page(NODES[:2]), _page(NODES[2:])], ""),
        ([], "Could not read the pull request's commits"),
        ([_page(NODES[:2]), _page(NODES[2:], head="cd34" * 10)], "newer head commit"),
        ([_page(NODES, total=4)], COMMIT_GAP),
        ([_page(NODES, total=250)], COMMIT_GAP),
        ([_page(NODES, total=None)], COMMIT_GAP),
        (
            [
                _page(
                    [
                        *NODES[:2],
                        {
                            **NODES[2],
                            "commit": {
                                **NODES[2]["commit"],
                                "authors": {"totalCount": 26, "nodes": []},
                            },
                        },
                    ]
                )
            ],
            AUTHOR_GAP,
        ),
        (
            [
                _page(
                    [
                        *NODES[:2],
                        {
                            **NODES[2],
                            "commit": {**NODES[2]["commit"], "authors": {"nodes": []}},
                        },
                    ]
                )
            ],
            AUTHOR_GAP,
        ),
    ],
)
def test_incomplete_commit_lists_fail(pages, reason):
    out = _jq(
        "-rs", "--arg", "sha", HEAD, _step()["env"]["INCOMPLETE"], data=_pages(*pages)
    )
    assert (out == "") if reason == "" else (reason in out)


@needs_jq
@pytest.mark.parametrize(
    ("approvals", "refused"),
    [
        ([("maintainer-a", "approved", f"Signed off {HEAD}")], ""),
        ([("maintainer-a", "approved", f"Signed off {HEAD.upper()}")], ""),
        ([("maintainer-b", "approved", HEAD)], "maintainer-b"),
        ([("Maintainer-C", "approved", HEAD)], "Maintainer-C"),
        ([("maintainer-d", "approved", HEAD)], "maintainer-d"),
        ([("contributor", "approved", HEAD)], "contributor"),
        ([("opener", "approved", HEAD)], "opener"),
        ([("pusher", "approved", HEAD)], "pusher"),
        ([("rerunner", "approved", HEAD)], "rerunner"),
        ([("maintainer-a", "approved", "LGTM")], "maintainer-a"),
        ([("maintainer-a", "approved", None)], "maintainer-a"),
        (
            [("maintainer-a", "approved", HEAD), ("maintainer-b", "rejected", "no")],
            "",
        ),
    ],
)
def test_sign_off_filters(tmp_path, approvals, refused):
    env = _step()["env"]
    not_eligible = _jq(
        "-s",
        "--arg",
        "author",
        "Opener",
        "--arg",
        "actor",
        "pusher",
        "--arg",
        "triggering",
        "rerunner",
        env["NOT_ELIGIBLE"],
        data=_pages(_page(NODES)),
    )
    assert json.loads(not_eligible) == [
        "contributor",
        "maintainer-b",
        "maintainer-c",
        "maintainer-d",
        "opener",
        "pusher",
        "rerunner",
    ]
    own = tmp_path / "not-eligible.json"
    own.write_text(not_eligible)
    entries = [
        {"state": state, "comment": comment, "user": {"login": login}}
        for login, state, comment in approvals
    ]
    out = _jq(
        "-r",
        "--slurpfile",
        "own",
        str(own),
        "--arg",
        "sha",
        HEAD,
        env["REFUSALS"],
        data=json.dumps(entries),
    )
    assert out == refused


@needs_jq
def test_unlinked_emails_are_listed():
    out = _jq("-rs", _step()["env"]["UNLINKED"], data=_pages(_page(NODES)))
    assert out.splitlines() == ["e@corp.example", "x@example.com"]

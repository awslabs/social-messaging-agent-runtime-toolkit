# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The merge gate checks every pull request from the API and runs none of its code.

UNGATED_PATHS, the jq filters and the shell of the steps that set the status are
read from .github/workflows/merge-gate.yml, and the shell runs against a stand-in
for gh, so the tests check what CI runs. They catch mistakes in the workflow;
what stops a pull request from changing it is that .github/ is itself gated."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "merge-gate.yml"
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
CODEOWNERS = ROOT / ".github" / "CODEOWNERS"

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


def _ungated_paths() -> str:
    return _workflow()["env"]["UNGATED_PATHS"]


def _gated(path: str) -> bool:
    return re.search(_ungated_paths(), path) is None


GATED = [
    "src/socialagent/app.py",
    "packages/socialagent-runtime/notify.py",
    "blueprints/minimal/agent.py",
    "blueprints/minimal/README.md",
    "recipes/voice-reply/tool.py",
    "recipes/voice-reply/skill.md",
    "scripts/check_license_headers.sh",
    "infra-terraform/modules/iam/main.tf",
    "socialagent-admin-console/backend/handler.py",
    "socialagent-admin-console/infra-terraform/main.tf",
    "socialagent-admin-console/package.json",
    "socialagent-admin-console/package-lock.json",
    # The console's frontend, its build and its tests' setup.
    "socialagent-admin-console/src/App.tsx",
    "socialagent-admin-console/index.html",
    "socialagent-admin-console/vite.config.ts",
    "socialagent-admin-console/test/app.test.tsx",
    "socialagent-admin-console/Makefile",
    "socialagent-admin-console/AGENTS.md",
    "pyproject.toml",
    "uv.lock",
    ".ash.yaml",
    ".gitignore",
    "Makefile",
    ".github/CODEOWNERS",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/workflows/merge-gate.yml",
    # Read by AI coding assistants, the release workflow, PyPI or the wheel.
    "AGENTS.md",
    "CLAUDE.md",
    "VERSION",
    "PYPI.md",
    "NOTICE",
    "LICENSE",
    # The security policy, the threat model and the data flows.
    "SECURITY.md",
    "docs/threat-model.md",
    "docs/threat-model.json",
    "docs/data-flows.md",
    # The same file on a case-insensitive checkout.
    "docs/Threat-Model.md",
    "docs/DATA-FLOWS.md",
    "docs/threat-model.md.bak",
    "docs/assets/architecture.png",
    "docs/architecture.MD",
    # A new top-level file or directory, Markdown included.
    "newdir/a.py",
    "newdir/README.md",
    "blueprints-old/agent.py",
    "srcx/a.py",
    "README.txt",
    "Tests/conftest.py",
    # A file that replaces a directory.
    "src",
    "tests",
    "docs",
    # Next to a listed path but not on it.
    "tests-old/x.py",
    "testsx.py",
    "docs-old/x.md",
    "docsx.md",
    "socialagent-admin-console/docs/x.ts",
    "socialagent-admin-console/docs/diagram.png",
    "socialagent-admin-console/backend/README.md",
    # Instruction files that coding assistants follow, in any directory.
    "docs/AGENTS.md",
    "docs/adr/CLAUDE.md",
    "docs/agent.md",
    "tests/GEMINI.md",
    "tests/AGENTS.MD",
    "socialagent-admin-console/docs/AGENTS.md",
    # A name that is empty or starts with a dot, as a tool's directory or .. does.
    "docs/.cursor/rules/x.md",
    "tests/.claude/settings.json",
    "tests/../src/socialagent/app.py",
    "tests//conftest.py",
    "tests/x/",
    # A character other than an ASCII letter, a digit, . _ - or /: a Windows
    # short name, an NTFS stream, a full-width t, a long s that folds to s.
    "docs/threat~1.md",
    "docs/threat-model.md:x.md",
    "docs/ｔhreat-model.md",
    "docs/data-flowſ.md",
    "docs/a b.md",
    # A newline, which $ alone matches before.
    "README.md\n",
    "tests/conftest.py\n",
    "src/evil.py\nREADME.md",
    "README.md\nsrc/evil.py",
]

UNGATED = [
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "ROADMAP.md",
    "CONTRIBUTORS.md",
    "CODE_OF_CONDUCT.md",
    "docs/architecture.md",
    "docs/agent-integration.md",
    "docs/adr/README.md",
    "docs/adr/0013-runtime-supplied-by-deploy.md",
    "tests/conftest.py",
    "tests/fixtures/restored_history_tool_heavy.json",
    "socialagent-admin-console/README.md",
    "socialagent-admin-console/docs/architecture.md",
]


@pytest.mark.parametrize("path", GATED)
def test_gated_paths(path):
    assert _gated(path)


@pytest.mark.parametrize("path", UNGATED)
def test_ungated_paths(path):
    assert not _gated(path)


def test_every_security_path_is_gated():
    """The paths CODEOWNERS routes to the security owner need a sign-off."""
    lines = CODEOWNERS.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("# Security:"))
    rules = [line.split()[0] for line in lines[start:] if line.startswith("/")]
    assert "/docs/data-flows.md" in rules
    for rule in rules:
        path = rule.lstrip("/") + ("a" if rule.endswith("/") else "")
        assert _gated(path), rule


def test_every_dependabot_update_is_gated():
    updates = yaml.safe_load(DEPENDABOT.read_text())["updates"]
    for update in updates:
        files = ECOSYSTEM_FILES[update["package-ecosystem"]]
        for directory in update.get("directories", [update.get("directory")]):
            for name in files:
                path = f"{directory.strip('/')}/{name}".lstrip("/")
                assert _gated(path), path


def test_only_markdown_and_tests_are_ungated():
    """Of the tracked files, only Markdown and tests may merge without a sign-off."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    ungated = re.compile(_ungated_paths())
    passed = [path for path in tracked if path and ungated.search(path)]
    assert passed
    for path in passed:
        assert path.startswith("tests/") or path.endswith(".md"), path


def _paths_step() -> dict:
    return _workflow()["jobs"]["paths"]["steps"][0]


def test_paths_step_applies_the_filter():
    run = _paths_step()["run"]
    # Each line lists the new name and, for a rename or copy, the old one.
    assert "[.filename, (.previous_filename // empty)] | tojson" in run
    assert '--arg re "$UNGATED_PATHS" "$GATED_FILTER"' in run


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


def _gated_by_jq(*files: list[str]) -> bool:
    """Runs the paths step's filter on files.jsonl lines, as the step does."""
    out = _jq(
        "-s",
        "--arg",
        "re",
        _ungated_paths(),
        _paths_step()["env"]["GATED_FILTER"],
        data="\n".join(json.dumps(names) for names in files),
    )
    return json.loads(out)


@needs_jq
@pytest.mark.parametrize(
    ("path", "gated"),
    [(path, True) for path in GATED] + [(path, False) for path in UNGATED],
)
def test_jq_agrees_on_each_example(path, gated):
    assert _gated_by_jq([path]) is gated


@needs_jq
@pytest.mark.parametrize(
    ("files", "gated"),
    [
        ([["docs/architecture.md"], ["tests/test_cli.py"], ["README.md"]], False),
        ([["docs/architecture.md"], ["src/socialagent/app.py"]], True),
        # A rename lists the new name, then the old one.
        ([["docs/configuration.md", "docs/config.md"]], False),
        ([["src/socialagent/x.py", "tests/x.py"]], True),
        ([["tests/x.py", "src/socialagent/x.py"]], True),
        ([["docs/model.md", "docs/threat-model.md"]], True),
        ([["docs/threat-model.md", "docs/model.md"]], True),
        ([["AGENTS.md", "docs/agents.md"]], True),
        # A deleted file is listed under its own path.
        ([["docs/threat-model.md"]], True),
        ([["socialagent-admin-console/src/App.tsx"]], True),
        ([["socialagent-admin-console/docs/architecture.md"]], False),
        ([["newdir/README.md"]], True),
        # Nothing listed is no evidence that nothing gated changed.
        ([], True),
    ],
)
def test_gated_filter(files, gated):
    assert _gated_by_jq(*files) is gated


# Stands in for gh on PATH when a step's shell runs below. It records each call
# in calls, answers the i-th read of pulls/<n> from pr.<i>.json (pr.json once
# those run out), serves the file list from files.<page>.json, applies --jq with
# jq as gh does, and refuses any other call, so a new API call shows here.
GH_STUB = """#!/bin/bash
set -u
[ "$1" = api ] || exit 99
shift
method=GET filter= endpoint= fields=
while [ $# -gt 0 ]; do
  case "$1" in
    -X) method=$2; shift 2 ;;
    --paginate) shift ;;
    --jq) filter=$2; shift 2 ;;
    -f | -F) fields="$fields $2"; shift 2 ;;
    *) endpoint=${endpoint:-$1}; shift ;;
  esac
done
echo "$method $endpoint$fields" >> "$STUB_DIR/calls"
case "$method $endpoint" in
  "POST repos/owner/repo/statuses/"*) ;;
  "GET repos/owner/repo/pulls/7/files?per_page=100")
    for page in "$STUB_DIR"/files.*.json; do
      jq -r "$filter" "$page" || exit 1
    done
    ;;
  "GET repos/owner/repo/pulls/7")
    echo >> "$STUB_DIR/reads"
    body="$STUB_DIR/pr.$(wc -l < "$STUB_DIR/reads" | tr -d ' ').json"
    [ -f "$body" ] || body="$STUB_DIR/pr.json"
    if [ -n "$filter" ]; then jq -r "$filter" "$body"; else cat "$body"; fi
    ;;
  *) exit 98 ;;
esac
"""

needs_bash = pytest.mark.skipif(
    shutil.which("bash") is None, reason="needs bash, as the runner has"
)


def _run_step(tmp_path: Path, job: str, **env: str) -> subprocess.CompletedProcess:
    """Runs a job's step as the runner does, with GitHub's ${{ }} values faked."""
    step = _workflow()["jobs"][job]["steps"][0]
    stub = tmp_path / "bin" / "gh"
    stub.parent.mkdir()
    stub.write_text(GH_STUB)
    stub.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(step["run"])
    (tmp_path / "runner").mkdir()
    (tmp_path / "output").touch()
    (tmp_path / "calls").touch()
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={
            "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}",
            "STUB_DIR": str(tmp_path),
            "RUNNER_TEMP": str(tmp_path / "runner"),
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "GH_TOKEN": "unused",
            "REPO": "owner/repo",
            "PR": "7",
            "HEAD_SHA": HEAD,
            "RUN_URL": "https://example.com/run",
            "UNGATED_PATHS": _ungated_paths(),
            **{key: value for key, value in step["env"].items() if "${{" not in value},
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def _pr(base: str = "main", head: str = HEAD, changed: int | None = 1) -> dict:
    return {"base": {"ref": base}, "head": {"sha": head}, "changed_files": changed}


def _run_paths(tmp_path: Path, reads: list[dict], pages: list[list[dict]]):
    """Runs the paths step on these pull request reads and file list pages."""
    for i, pr in enumerate(reads, 1):
        (tmp_path / f"pr.{i}.json").write_text(json.dumps(pr))
    (tmp_path / "pr.json").write_text(json.dumps(reads[-1]))
    for i, page in enumerate(pages, 1):
        (tmp_path / f"files.{i:03}.json").write_text(json.dumps(page))
    run = _run_step(tmp_path, "paths")
    calls = (tmp_path / "calls").read_text().splitlines()
    return run, (tmp_path / "output").read_text(), calls


DOC = {"filename": "docs/architecture.md", "previous_filename": None}
SRC = {"filename": "src/socialagent/app.py", "previous_filename": None}
MOVED = {"filename": "tests/x.py", "previous_filename": "src/x.py"}
DOCS = [{"filename": f"docs/{i}.md", "previous_filename": None} for i in range(100)]


@needs_bash
@needs_jq
@pytest.mark.parametrize(
    ("reads", "pages", "gated"),
    [
        ([_pr()], [[DOC]], "false"),
        ([_pr()], [[SRC]], "true"),
        # A file moved out of a gated path.
        ([_pr()], [[MOVED]], "true"),
        # The gated file is on the second page.
        ([_pr(changed=101)], [DOCS, [SRC]], "true"),
        ([_pr(changed=0)], [[]], "true"),
    ],
)
def test_paths_step_reports(tmp_path, reads, pages, gated):
    run, output, calls = _run_paths(tmp_path, reads, pages)
    assert run.returncode == 0, run.stdout + run.stderr
    assert output == f"gated={gated}\n"
    assert calls[0].startswith(f"POST repos/owner/repo/statuses/{HEAD} ")
    assert "context=merge-gate state=pending" in calls[0]


@needs_bash
@needs_jq
@pytest.mark.parametrize(
    ("reads", "pages", "error"),
    [
        ([_pr(base="feature")], [[DOC]], "only for pull requests into main"),
        ([_pr(head="cd34" * 10)], [[DOC]], "newer head commit"),
        ([_pr(changed=None)], [[DOC]], "number of changed files"),
        # 3000 files listed in full still fail: the API may have cut the list.
        ([_pr(changed=3000)], [DOCS] * 30, "the API lists at most 3000"),
        ([_pr(changed=2)], [[DOC]], "Listed 1 changed files, expected 2"),
        # A name the filter cannot match stops the step before it reports.
        ([_pr()], [[{"filename": None}]], ""),
        ([_pr(), _pr(head="cd34" * 10)], [[DOC]], "moved while the files were listed"),
        ([_pr(), _pr(base="feature")], [[DOC]], "moved while the files were listed"),
    ],
)
def test_paths_step_fails_closed(tmp_path, reads, pages, error):
    run, output, _ = _run_paths(tmp_path, reads, pages)
    assert run.returncode != 0
    assert error in run.stdout + run.stderr
    assert output == ""


@needs_bash
@pytest.mark.parametrize(
    ("paths", "gated", "approval", "state"),
    [
        ("success", "false", "skipped", "success"),
        ("success", "true", "success", "success"),
        ("success", "true", "failure", "failure"),
        ("success", "true", "skipped", "failure"),
        ("success", "", "skipped", "failure"),
        ("success", "FALSE", "skipped", "failure"),
        ("failure", "false", "skipped", "failure"),
        ("cancelled", "", "skipped", "failure"),
    ],
)
def test_result_step_sets_the_status(tmp_path, paths, gated, approval, state):
    run = _run_step(tmp_path, "result", PATHS=paths, GATED=gated, APPROVAL=approval)
    calls = (tmp_path / "calls").read_text().splitlines()
    assert len(calls) == 1
    assert calls[0].startswith(f"POST repos/owner/repo/statuses/{HEAD} ")
    assert f"context=merge-gate state={state} " in calls[0]
    assert (run.returncode == 0) is (state == "success")

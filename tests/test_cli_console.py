# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``socialagent console deploy|plan|destroy``: the admin console from a pip install.

Each test points the CLI's packaged console (``console_cmd.console_dir``) at a
fixture tree, so nothing here reads or writes the checkout's
``socialagent-admin-console/`` or the installed package. No Terraform, npm,
Node.js or AWS: commands get a fake runner and a fake CloudFront client, and
the PATH checks run against stub programs.
"""

from __future__ import annotations

import argparse
import json
import tomllib
from pathlib import Path

import pytest

from socialagent.cli import _infra, _project, console_cmd
from socialagent.cli._errors import CliError, ConfigError
from socialagent.cli._runner import Result

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION = "2026.99.0"

_YAML = """\
project_name: smart-admin
environment: dev
aws_region: us-east-1
admin_emails:
  - you@example.com
shared_runtime_bucket: socialagent-runtime-123456789012
state:
  bucket: socialagent-terraform-state-123456789012-dev
"""

_SOURCE = {
    "infra-terraform/main.tf": "# root\n",
    "infra-terraform/variables.tf": "# variables\n",
    "infra-terraform/modules/api/main.tf": "# api\n",
    "backend/handler.py": "def handler(e, c):\n    return {}\n",
    "backend/requirements.txt": "boto3\n",
    "backend/shared/__init__.py": "",
    "backend/routes/__init__.py": "",
    "src/main.tsx": "export {};\n",
    "public/favicon.svg": "<svg/>\n",
    "index.html": "<html></html>\n",
    "package.json": "{}\n",
    "package-lock.json": "{}\n",
    "tsconfig.json": "{}\n",
    "vite.config.ts": "export default {};\n",
}

# What a checkout's console holds besides what the copy takes.
_JUNK = [
    "infra-terraform/.terraform/providers/registry/aws/provider-binary",
    "infra-terraform/.terraform.lock.hcl",
    "infra-terraform/terraform.tfstate",
    "infra-terraform/envs/backend-dev.hcl",
    "infra-terraform/envs/dev.tfvars",
    "infra-terraform/envs/dev.tfvars.example",
    "infra-terraform/tftest/backend_dir.tftest.hcl",
    "infra-terraform/modules/api/.build/backend.zip",
    "backend/tests/unit/test_auth.py",
    "backend/requirements-dev.txt",
    "backend/pytest.ini",
    "backend/__pycache__/handler.cpython-312.pyc",
    "backend/.pytest_cache/v/cache/nodeids",
    "node_modules/vite/index.js",
    "dist/index.html",
    "test/app.test.tsx",
    "vitest.config.ts",
    "scripts/smoke_dev_server.mjs",
    ".env.local",
    "README.md",
]


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


@pytest.fixture
def packaged(tmp_path, monkeypatch) -> Path:
    """A stand-in for the console the CLI ships, with a deployer's leftovers in it."""
    src = tmp_path / "site-packages" / "console"
    _write(src, {**_SOURCE, **{j: "junk\n" for j in _JUNK}})
    monkeypatch.setattr(console_cmd, "console_dir", lambda: src)
    monkeypatch.setattr(_infra, "_cli_version", lambda: VERSION)
    return src


@pytest.fixture
def work(tmp_path, monkeypatch) -> Path:
    """A directory outside any checkout holding the console's YAML, as cwd."""
    path = tmp_path / "work" / "admin"
    path.mkdir(parents=True)
    (path / "socialagent-console.dev.yaml").write_text(_YAML)
    monkeypatch.chdir(path)
    return path


def _copy(work: Path) -> Path:
    return work / ".socialagent" / "console"


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


_OUTPUTS = {
    "cognito_user_pool_id": "us-east-1_EXAMPLE",
    "cognito_client_id": "exampleclientid",
    "cognito_identity_pool_id": "us-east-1:00000000-0000-0000-0000-000000000000",
    "api_url": "https://abc123.execute-api.us-east-1.amazonaws.com/",
    "cloudfront_distribution_id": "E2EXAMPLE",
    "cloudfront_url": "https://d111111abcdef8.cloudfront.net",
}


class FakeRunner:
    def __init__(self):
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append((cmd, kw))
        if cmd[0] == "terraform" and cmd[2:4] == ["output", "-raw"]:
            return Result(0, _OUTPUTS[cmd[4]] + "\n")
        return Result(0)

    def steps(self) -> list[str]:
        """Each call as ``terraform <verb>`` or ``npm <args>``."""
        return [
            f"terraform {cmd[2]}" + (f" {cmd[4]}" if cmd[2] == "output" else "")
            if cmd[0] == "terraform"
            else " ".join(cmd)
            for cmd, _ in self.calls
        ]

    def call(self, step: str, nth: int = 0) -> tuple[list[str], dict]:
        found = [c for c, s in zip(self.calls, self.steps()) if s == step]
        return found[nth]


class FakeCloudFront:
    def __init__(self):
        self.batches: list[dict] = []

    def create_invalidation(self, DistributionId, InvalidationBatch):  # noqa: N803 — boto3's names
        self.batches.append({"id": DistributionId, **InvalidationBatch})
        return {"Invalidation": {"Id": f"I{len(self.batches)}"}}


def _args(**kw):
    return argparse.Namespace(**{"env": "dev", "yes": True, "tf_dir": "", **kw})


# ── deploy, plan, destroy ────────────────────────────────────────────────────


def test_deploy_runs_make_ui_deploys_steps_in_order(packaged, work, capsys):
    runner, cloudfront = FakeRunner(), FakeCloudFront()
    console_cmd.deploy(_args(), runner=runner, cloudfront=cloudfront)

    assert runner.steps() == [
        "terraform init",
        "terraform plan",
        "terraform apply",
        "terraform output cognito_user_pool_id",
        "terraform output cognito_client_id",
        "terraform output cognito_identity_pool_id",
        "terraform output api_url",
        "npm ci --ignore-scripts",
        "npm run build",
        "terraform apply",
        "terraform output cloudfront_distribution_id",
        "terraform output cloudfront_url",
    ]
    copy = _copy(work)
    tf = copy / "infra-terraform"
    var_file = work / ".socialagent" / "console.dev.tfvars.json"
    variables = [
        f"-var-file={var_file}",
        "-var",
        f"backend_dir={copy / 'backend'}",
        "-var",
        f"build_dir={copy / 'dist'}",
    ]

    init, kw = runner.call("terraform init")
    bucket = "socialagent-terraform-state-123456789012-dev"  # pragma: allowlist secret
    assert init == [
        "terraform",
        f"-chdir={tf}",
        "init",
        "-input=false",
        "-reconfigure",
        f"-backend-config=bucket={bucket}",
        "-backend-config=key=socialagent-admin-console/smart-admin-dev/terraform.tfstate",
        "-backend-config=region=us-east-1",
        "-backend-config=encrypt=true",
        "-backend-config=use_lockfile=true",
    ]
    data_dir = work / ".socialagent" / "console-terraform" / "dev"
    assert kw["env"]["TF_DATA_DIR"] == str(data_dir)

    plan, _ = runner.call("terraform plan")
    plan_file = data_dir / "console.tfplan"
    assert plan == [
        "terraform",
        f"-chdir={tf}",
        "plan",
        "-input=false",
        *variables,
        # A first deploy from this machine: no backend build here yet.
        "-replace=module.api.null_resource.backend_deps",
        f"-out={plan_file}",
    ]
    # The confirmed plan is what applies; the file, which holds state, is gone.
    assert runner.call("terraform apply")[0][3:] == ["-input=false", str(plan_file)]
    assert not plan_file.exists()
    upload, _ = runner.call("terraform apply", 1)
    assert upload[3:] == ["-input=false", "-auto-approve", *variables]

    assert json.loads(var_file.read_text()) == {
        "project_name": "smart-admin",
        "environment": "dev",
        "aws_region": "us-east-1",
        "admin_emails": ["you@example.com"],
        "shared_runtime_bucket": "socialagent-runtime-123456789012",
    }

    _, ci = runner.call("npm ci --ignore-scripts")
    assert ci["cwd"] == copy
    _, build = runner.call("npm run build")
    assert build["cwd"] == copy
    assert {k: v for k, v in build["env"].items() if k.startswith("VITE_")} == {
        "VITE_USER_POOL_ID": "us-east-1_EXAMPLE",
        "VITE_USER_POOL_CLIENT_ID": "exampleclientid",
        "VITE_IDENTITY_POOL_ID": "us-east-1:00000000-0000-0000-0000-000000000000",
        "VITE_AWS_REGION": "us-east-1",
        "VITE_API_URL": "https://abc123.execute-api.us-east-1.amazonaws.com/api",
    }

    assert len(cloudfront.batches) == 1
    batch = cloudfront.batches[0]
    assert batch["id"] == "E2EXAMPLE"
    assert batch["Paths"] == {"Quantity": 1, "Items": ["/*"]}
    assert capsys.readouterr().out.splitlines()[-1] == (
        "✓ Admin console deployed: https://d111111abcdef8.cloudfront.net"
    )


def test_each_deploy_invalidates_with_a_new_caller_reference(packaged, work):
    cloudfront = FakeCloudFront()
    for _ in range(2):
        console_cmd.deploy(_args(), runner=FakeRunner(), cloudfront=cloudfront)
    refs = [b["CallerReference"] for b in cloudfront.batches]
    assert len(set(refs)) == 2


def test_the_ui_is_built_for_the_yaml_region(packaged, work):
    (work / "socialagent-console.dev.yaml").write_text(
        _YAML.replace("us-east-1", "eu-west-1")
    )
    runner = FakeRunner()
    console_cmd.deploy(_args(), runner=runner, cloudfront=FakeCloudFront())
    assert runner.call("npm run build")[1]["env"]["VITE_AWS_REGION"] == "eu-west-1"
    assert "-backend-config=region=eu-west-1" in runner.call("terraform init")[0]


def test_deploy_without_yes_asks_and_a_no_applies_and_builds_nothing(
    packaged, work, monkeypatch
):
    monkeypatch.setattr(console_cmd, "_require_approval_source", lambda yes, w: None)
    monkeypatch.setattr(console_cmd, "_confirm", lambda q: False)
    runner = FakeRunner()
    with pytest.raises(CliError, match="cancelled"):
        console_cmd.deploy(_args(yes=False), runner=runner, cloudfront=FakeCloudFront())
    assert runner.steps() == ["terraform init", "terraform plan"]
    assert not list((work / ".socialagent" / "console-terraform").rglob("*.tfplan"))


def test_deploy_without_yes_applies_on_yes(packaged, work, monkeypatch):
    monkeypatch.setattr(console_cmd, "_require_approval_source", lambda yes, w: None)
    monkeypatch.setattr(console_cmd, "_confirm", lambda q: True)
    runner = FakeRunner()
    console_cmd.deploy(_args(yes=False), runner=runner, cloudfront=FakeCloudFront())
    assert runner.steps().count("terraform apply") == 2


def test_deploy_without_yes_needs_a_terminal(packaged, work, monkeypatch):
    monkeypatch.setattr("sys.stdin", open("/dev/null"))  # noqa: SIM115
    runner = FakeRunner()
    with pytest.raises(CliError, match="pass --yes"):
        console_cmd.deploy(_args(yes=False), runner=runner, cloudfront=FakeCloudFront())
    assert runner.calls == []


def test_plan_inits_and_plans_and_builds_nothing(packaged, work):
    runner = FakeRunner()
    console_cmd.plan(argparse.Namespace(env="dev", tf_dir=""), runner=runner)
    assert runner.steps() == ["terraform init", "terraform plan"]
    plan, _ = runner.call("terraform plan")
    assert f"backend_dir={_copy(work) / 'backend'}" in plan
    assert f"build_dir={_copy(work) / 'dist'}" in plan
    assert not any(a.startswith("-out=") for a in plan)


@pytest.mark.parametrize("yes", [True, False])
def test_destroy_passes_the_same_variables(packaged, work, monkeypatch, yes):
    monkeypatch.setattr(console_cmd, "_require_approval_source", lambda y, w: None)
    runner = FakeRunner()
    console_cmd.destroy(_args(yes=yes), runner=runner)
    assert runner.steps() == ["terraform init", "terraform destroy"]
    destroy, _ = runner.call("terraform destroy")
    assert f"backend_dir={_copy(work) / 'backend'}" in destroy
    # Without --yes, Terraform's own prompt is the confirmation.
    assert ("-auto-approve" in destroy) is yes


def _build_backend(work: Path) -> Path:
    """The backend's build in the copy, as an earlier apply on this machine leaves it."""
    copy = console_cmd.resolve_console(work)
    _write(copy.backend_build, {"handler.py": "built\n"})
    return copy.backend_build


@pytest.mark.parametrize("command", ["plan", "deploy"])
def test_a_backend_build_on_this_machine_is_not_built_again(packaged, work, command):
    _build_backend(work)
    runner = FakeRunner()
    if command == "plan":
        console_cmd.plan(_args(), runner=runner)
    else:
        console_cmd.deploy(_args(), runner=runner, cloudfront=FakeCloudFront())
    assert not [a for a in runner.call("terraform plan")[0] if a.startswith("-replace")]


def test_plan_without_the_backend_build_builds_it_again(packaged, work, capsys):
    runner = FakeRunner()
    console_cmd.plan(_args(), runner=runner)
    assert (
        "-replace=module.api.null_resource.backend_deps"
        in (runner.call("terraform plan")[0])
    )
    assert "builds it again" in capsys.readouterr().out


class _StandInRunner(FakeRunner):
    """Records what the backend build holds when Terraform destroys."""

    def __init__(self, build: Path):
        super().__init__()
        self.build = build
        self.seen: list[str] = []

    def __call__(self, cmd, **kw):
        if cmd[2] == "destroy":
            self.seen = sorted(p.name for p in self.build.iterdir())
        return super().__call__(cmd, **kw)


def test_destroy_without_the_backend_build_plans_with_a_stand_in(packaged, work):
    console = console_cmd.resolve_console(work)
    runner = _StandInRunner(console.backend_build)
    console_cmd.destroy(_args(), runner=runner)
    # The archive had a file to read, and the stand-in is gone, so a later
    # deploy from here still builds the backend.
    assert runner.seen == [".socialagent-destroy"]
    assert list(console.backend_build.iterdir()) == []
    assert not console.backend_built()


def test_destroy_removes_the_stand_in_when_terraform_fails(packaged, work):
    console = console_cmd.resolve_console(work)

    def failing(cmd, **kw):
        if cmd[2] == "destroy":
            raise CliError("terraform destroy failed")
        return Result(0)

    with pytest.raises(CliError):
        console_cmd.destroy(_args(), runner=failing)
    assert list(console.backend_build.iterdir()) == []


def test_destroy_with_the_backend_build_leaves_it_as_it_is(packaged, work):
    build = _build_backend(work)
    runner = _StandInRunner(build)
    console_cmd.destroy(_args(), runner=runner)
    assert runner.seen == ["handler.py"]
    assert (build / "handler.py").read_text() == "built\n"


def test_destroy_without_yes_needs_a_terminal(packaged, work, monkeypatch):
    monkeypatch.setattr("sys.stdin", open("/dev/null"))  # noqa: SIM115
    runner = FakeRunner()
    with pytest.raises(CliError, match="pass --yes"):
        console_cmd.destroy(_args(yes=False), runner=runner)
    assert runner.calls == []


def test_state_settings_from_the_yaml(packaged, work):
    (work / "socialagent-console.dev.yaml").write_text(
        _YAML
        + "  key: admin/console.tfstate\n  region: us-west-2\n  use_lockfile: false\n"
        + "tags:\n  team: messaging\n"
    )
    runner = FakeRunner()
    console_cmd.plan(argparse.Namespace(env="dev", tf_dir=""), runner=runner)
    init = runner.call("terraform init")[0]
    assert "-backend-config=key=admin/console.tfstate" in init
    assert "-backend-config=region=us-west-2" in init
    # Off means not passed: Terraform before 1.10 rejects the setting.
    assert not [a for a in init if "use_lockfile" in a]
    var_file = work / ".socialagent" / "console.dev.tfvars.json"
    assert json.loads(var_file.read_text())["tags"] == {"team": "messaging"}


# ── the YAML ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
@pytest.mark.parametrize("project", ["smart-admin", "other-admin"])
def test_the_default_state_key_names_the_console(tmp_path, env, project):
    # Every console resource is named <environment>-<project_name>, so two
    # consoles in one environment and one bucket need two keys.
    path = tmp_path / f"socialagent-console.{env}.yaml"
    path.write_text(
        _YAML.replace("environment: dev", f"environment: {env}").replace(
            "project_name: smart-admin", f"project_name: {project}"
        )
    )
    config = console_cmd.load_config(path, env)
    assert config["state"]["key"] == (
        f"socialagent-admin-console/{project}-{env}/terraform.tfstate"
    )


def test_the_consoles_yaml_does_not_mark_a_stack_project(work):
    # `socialagent.*.yaml` marks a stack project (for `config`, `dev`,
    # `recipe add`...); the console's YAML beside nothing else is not one.
    assert console_cmd.config_path(work, "dev").is_file()
    assert not _project._is_project(work)


def test_a_missing_yaml_is_named(packaged, work):
    (work / "socialagent-console.dev.yaml").unlink()
    runner = FakeRunner()
    with pytest.raises(ConfigError, match=r"socialagent-console\.dev\.yaml not found"):
        console_cmd.plan(argparse.Namespace(env="dev", tf_dir=""), runner=runner)
    assert runner.calls == []
    assert not (work / ".socialagent").exists()


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda y: y + "admin_email: me@example.com\n", "unknown field"),
        (lambda y: y.replace("project_name: smart-admin\n", ""), "project_name"),
        (lambda y: y.replace("environment: dev", "environment: test"), "one of"),
        (lambda y: y.replace("environment: dev", "environment: prod"), "--env is dev"),
        (
            lambda y: y.replace("  - you@example.com\n", "").replace(
                "admin_emails:", "admin_emails: you@example.com"
            ),
            "admin_emails",
        ),
        (lambda y: y.replace("  - you@example.com", "  - 42"), "admin_emails"),
        (
            lambda y: y.replace(
                "admin_emails:\n  - you@example.com\n", "admin_emails: []\n"
            ),
            "admin_emails",
        ),
        (lambda y: y + "tags:\n  cost: 1\n", "tags"),
        (lambda y: y.split("state:")[0], "`state` must be a mapping"),
        (lambda y: y.replace("  bucket:", "  bucket_name:"), "state.bucket_name"),
        (lambda y: y + "  use_lockfile: maybe\n", "use_lockfile"),
        (lambda y: y + "  key: 7\n", "state.key"),
        (lambda y: "project_name: [unclosed\n", "not valid YAML"),
        (lambda y: "- a list\n", "mapping"),
    ],
)
def test_invalid_yaml_is_refused_before_anything_runs(packaged, work, edit, message):
    path = work / "socialagent-console.dev.yaml"
    path.write_text(edit(_YAML))
    runner = FakeRunner()
    with pytest.raises(ConfigError, match=message) as exc:
        console_cmd.plan(argparse.Namespace(env="dev", tf_dir=""), runner=runner)
    assert "socialagent-console.dev.yaml" in str(exc.value)
    assert runner.calls == []


# ── PATH preflight ───────────────────────────────────────────────────────────


def _stubs(bin_dir: Path, *names: str, node: str = "v22.12.0") -> None:
    bin_dir.mkdir(exist_ok=True)
    for name in names:
        body = f"echo {node}" if name == "node" else "exit 0"
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)


@pytest.mark.parametrize(
    ("present", "node", "message"),
    [
        ((), "v22.12.0", "needs terraform and node and npm and python3"),
        (("node", "npm", "python3"), "v22.12.0", "needs terraform on PATH"),
        (("terraform", "npm", "python3"), "v22.12.0", "needs node on PATH"),
        (("terraform", "node", "python3"), "v22.12.0", "needs npm on PATH"),
        (("terraform", "node", "npm"), "v22.12.0", "needs python3 on PATH"),
        (("terraform", "node", "npm", "python3"), "v20.11.0", "node on PATH is 20.11"),
        (("terraform", "node", "npm", "python3"), "v22.11.0", "node on PATH is 22.11"),
        (("terraform", "node", "npm", "python3"), "garbage", "could not read"),
    ],
)
def test_deploy_checks_its_programs_before_anything_else(
    tmp_path, packaged, work, monkeypatch, present, node, message
):
    bin_dir = tmp_path / "bin"
    _stubs(bin_dir, *present, node=node)
    monkeypatch.setenv("PATH", str(bin_dir))
    (work / "socialagent-console.dev.yaml").unlink()
    with pytest.raises(CliError, match=message) as exc:
        console_cmd.deploy(_args())
    if "node" not in present or node != "v22.12.0":
        assert "Node.js 22.12 or later" in str(exc.value)
    assert not (work / ".socialagent").exists()


@pytest.mark.parametrize("node", ["v22.12.0", "v24.1.0"])
def test_a_new_enough_node_passes(tmp_path, monkeypatch, node):
    _stubs(tmp_path / "bin", "terraform", "node", "npm", "python3", node=node)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    console_cmd.preflight("console deploy", build=True)


@pytest.mark.parametrize("command", ["plan", "destroy"])
def test_plan_and_destroy_need_only_terraform(
    tmp_path, packaged, work, monkeypatch, command
):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(
        CliError, match=f"`socialagent console {command}` needs terraform on PATH"
    ):
        getattr(console_cmd, command)(_args())
    _stubs(tmp_path / "bin", "terraform")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    console_cmd.preflight(f"console {command}", build=False)


# ── the copy ─────────────────────────────────────────────────────────────────


def test_copy_takes_the_console_and_none_of_the_leftovers(packaged, work):
    console = console_cmd.resolve_console(work)
    assert console.root == _copy(work)
    copied = sorted(
        p.relative_to(console.root).as_posix()
        for p in console.root.rglob("*")
        if p.is_file() and p.name != _infra.MARKER
    )
    assert copied == sorted(_SOURCE)
    assert copied == console_cmd.console_files(packaged)


def test_copy_is_reused_while_the_content_hashes_the_same(packaged, work, capsys):
    console_cmd.resolve_console(work)
    assert "Admin console: this CLI's copy, written to" in capsys.readouterr().err
    console_cmd.resolve_console(work)
    assert capsys.readouterr().err == ""


def test_a_refresh_keeps_state_terraform_build_and_dist(packaged, work, capsys):
    copy = console_cmd.resolve_console(work).root
    kept = {
        "infra-terraform/terraform.tfstate": "state\n",
        "infra-terraform/.terraform/terraform.tfstate": "backend\n",
        "infra-terraform/modules/api/.build/backend.zip": "zip\n",
        "infra-terraform/modules/api/.build/package/handler.py": "built\n",
        "dist/index.html": "<html>built</html>\n",
        "node_modules/vite/index.js": "module\n",
    }
    _write(copy, kept)
    (copy / "src" / "stale.tsx").write_text("edited\n")
    (packaged / "backend" / "handler.py").write_text(
        "def handler(e, c):\n    return 1\n"
    )
    (packaged / "src" / "main.tsx").unlink()
    capsys.readouterr()

    assert console_cmd.resolve_console(work).root == copy
    assert "refreshed" in capsys.readouterr().err
    after = _snapshot(copy)
    for rel, text in kept.items():
        assert after[rel] == text.encode(), rel
    assert after["backend/handler.py"] == b"def handler(e, c):\n    return 1\n"
    assert "src/stale.tsx" not in after and "src/main.tsx" not in after
    assert console_cmd.console_files(copy) == console_cmd.console_files(packaged)


@pytest.mark.parametrize("link", [".socialagent", ".socialagent/console"])
def test_a_symlinked_copy_is_refused_and_its_target_left_alone(
    packaged, work, tmp_path, link
):
    target = tmp_path / "elsewhere"
    (target / "console").mkdir(parents=True)
    (target / "keep.txt").write_text("mine")
    (target / "console" / "keep.txt").write_text("mine")
    if link == ".socialagent":
        (work / ".socialagent").symlink_to(target)
    else:
        (work / ".socialagent").mkdir()
        (work / ".socialagent" / "console").symlink_to(target)
    before = _snapshot(target)
    with pytest.raises(CliError, match="symlink; the Admin console copy"):
        console_cmd.resolve_console(work)
    assert _snapshot(target) == before


def test_no_packaged_console_is_an_error(work, tmp_path, monkeypatch):
    monkeypatch.setattr(console_cmd, "console_dir", lambda: tmp_path / "nowhere")
    with pytest.raises(CliError, match="could not find the admin console"):
        console_cmd.resolve_console(work)


# ── resolver order ───────────────────────────────────────────────────────────


def _checkout_at(root: Path) -> Path:
    """A SMART checkout at *root*, with its admin console."""
    _write(
        root, {"infra-terraform/main.tf": "# stack\n", "pyproject.toml": "[project]\n"}
    )
    (root / "src" / "socialagent").mkdir(parents=True)
    _write(root / "socialagent-admin-console", _SOURCE)
    return root / "socialagent-admin-console"


def test_a_checkout_wins_over_the_copy(packaged, tmp_path, monkeypatch):
    console = _checkout_at(tmp_path / "repo")
    work = tmp_path / "repo" / "ops"
    work.mkdir()
    monkeypatch.chdir(work)
    assert console_cmd.resolve_console(work).root == console
    assert not (work / ".socialagent").exists()


def test_tf_dir_wins_over_a_checkout(packaged, tmp_path):
    _checkout_at(tmp_path / "repo")
    other = tmp_path / "other"
    _write(other, _SOURCE)
    found = console_cmd.resolve_console(
        tmp_path / "repo", str(other / "infra-terraform")
    )
    assert found.root == other.resolve()
    assert found.backend_dir == other.resolve() / "backend"


def test_tf_dir_must_be_the_consoles_terraform(packaged, tmp_path):
    with pytest.raises(CliError, match="no main.tf there"):
        console_cmd.resolve_console(tmp_path, str(tmp_path))
    _write(tmp_path / "bare", {"infra-terraform/main.tf": "# root\n"})
    with pytest.raises(CliError, match="backend/ and the UI"):
        console_cmd.resolve_console(
            tmp_path, str(tmp_path / "bare" / "infra-terraform")
        )


def test_a_deploy_from_the_checkout_builds_the_checkouts_console(
    packaged, tmp_path, monkeypatch
):
    console = _checkout_at(tmp_path / "repo")
    monkeypatch.chdir(tmp_path / "repo")
    (tmp_path / "repo" / "socialagent-console.dev.yaml").write_text(_YAML)
    runner = FakeRunner()
    console_cmd.deploy(_args(), runner=runner, cloudfront=FakeCloudFront())
    plan, _ = runner.call("terraform plan")
    assert plan[1] == f"-chdir={console / 'infra-terraform'}"
    assert f"backend_dir={console / 'backend'}" in plan
    assert runner.call("npm run build")[1]["cwd"] == console


# ── the copy holds what the wheel ships ──────────────────────────────────────


def test_the_copy_filter_matches_the_wheels():
    with (REPO_ROOT / "pyproject.toml").open("rb") as fh:
        wheel = tomllib.load(fh)["tool"]["hatch"]["build"]["targets"]["wheel"]
    prefix = "socialagent-admin-console/"
    assert sorted(
        p[len(prefix) :] for p in wheel["only-include"] if p.startswith(prefix)
    ) == sorted(console_cmd.CONSOLE_ENTRIES)
    assert wheel["sources"]["socialagent-admin-console"] == (
        "socialagent/cli/_assets/console"
    )
    excluded = set(wheel["exclude"])
    for name in console_cmd.CONSOLE_EXCLUDED:
        assert f"/{prefix}{name}" in excluded, name
    for name in console_cmd._CONSOLE_EXCLUDED_DIRS | {"__pycache__"}:
        assert f"/{prefix}**/{name}/" in excluded, name


def test_the_checkouts_console_is_what_npm_and_terraform_need():
    files = console_cmd.console_files(REPO_ROOT / "socialagent-admin-console")
    for required in (
        "infra-terraform/main.tf",
        "infra-terraform/modules/api/main.tf",
        "backend/handler.py",
        "backend/requirements.txt",
        "package.json",
        "package-lock.json",
        "index.html",
        "vite.config.ts",
        "tsconfig.json",
    ):
        assert required in files, required
    assert any(f.startswith("backend/routes/") for f in files)
    assert any(f.startswith("src/") for f in files)
    assert not [
        f
        for f in files
        if f.startswith(
            ("backend/tests/", "infra-terraform/tftest/", "infra-terraform/envs/")
        )
    ]

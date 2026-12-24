# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""``socialagent console deploy|plan|destroy`` — the admin console, without a checkout.

``make ui-deploy`` runs these steps from a checkout; this command runs the
same ones from a pip install, from one input: ``socialagent-console.<env>.yaml``
in the current directory. The name is outside ``socialagent.*.yaml``, the
glob that marks a stack project, so the file does not make its directory one.

- **Variables**: written to ``.socialagent/console.<env>.tfvars.json``, plus
  ``backend_dir`` and ``build_dir`` on the command line, so the Terraform builds
  the backend and uploads the UI of the copy it runs.
- **Backend**: the YAML's ``state:`` block, passed as ``-backend-config``.
- **Root**: ``--tf-dir`` (the console's ``infra-terraform/``, with ``backend/``
  and the UI beside it), else the checkout's ``socialagent-admin-console/``,
  else the copy of the console this CLI ships, kept in ``.socialagent/console/``
  by ``_infra.materialize`` (Terraform writes the backend's build there, and
  npm writes ``node_modules/`` and ``dist/``).
- **Terraform data**: ``.socialagent/console-terraform/<env>/``, one per
  environment, so a checkout's ``make ui-deploy`` and this command never share
  a backend cache.

``deploy`` applies, builds the UI with the Cognito ids and API URL that apply
returned (they are baked into the JavaScript, so the UI is built at every
deploy and needs Node.js), applies again to upload it, and invalidates the
CloudFront cache.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from socialagent.cli import _infra, _tfvars
from socialagent.cli._assets import console_dir
from socialagent.cli._deploy import _confirm, _require_approval_source
from socialagent.cli._errors import CONSOLE_ENVIRONMENTS, CliError, ConfigError
from socialagent.cli._runner import Runner, require_on_path, run

# One key per console (every resource is named <environment>-<project_name>),
# so two consoles sharing a state bucket never share a state.
DEFAULT_STATE_KEY = (
    "socialagent-admin-console/{project_name}-{environment}/terraform.tfstate"
)
# The backend's build, which the api module's null_resource writes and its
# archive_file reads (modules/api/main.tf).
BACKEND_BUILD = Path("modules", "api", ".build", "package")
BACKEND_BUILD_RESOURCE = "module.api.null_resource.backend_deps"
# package.json's `engines` (Vite 7): 22.12 is the first 22.x it runs on.
NODE_MINIMUM = (22, 12)

# What a copy of the console holds, in the layout of socialagent-admin-console/
# and of the wheel's _assets/console/: the entries the wheel's only-include
# names, less CONSOLE_EXCLUDED and what _infra.tree_files leaves out of every
# tree. Keep in step with pyproject.toml (tests/test_cli_console.py checks).
CONSOLE_ENTRIES = (
    "infra-terraform",
    "backend",
    "src",
    "public",
    "index.html",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "vite.config.ts",
)
CONSOLE_EXCLUDED = (
    "backend/tests/",
    "backend/requirements-dev.txt",
    "backend/pytest.ini",
)
_CONSOLE_EXCLUDED_DIRS = frozenset({".pytest_cache", "node_modules"})


def console_files(root: Path) -> list[str]:
    """The files of the console under *root* a copy holds, as sorted POSIX paths."""
    found: list[str] = []
    for entry in CONSOLE_ENTRIES:
        path = root / entry
        if path.is_file():
            found.append(entry)
        elif path.is_dir():
            for rel in _infra.tree_files(path):
                name = f"{entry}/{rel}"
                if name in CONSOLE_EXCLUDED or name.startswith(
                    tuple(e for e in CONSOLE_EXCLUDED if e.endswith("/"))
                ):
                    continue
                if _CONSOLE_EXCLUDED_DIRS & set(name.split("/")[:-1]):
                    continue
                found.append(name)
    return sorted(found)


CONSOLE_COPY = _infra.ManagedCopy(
    name="console",
    label="Admin console",
    files=console_files,
    probe="infra-terraform/main.tf",
    missing="could not find the admin console this CLI ships "
    "(_assets/console/) — reinstall smart-socialagent, run from inside the "
    "SMART checkout, or pass --tf-dir",
    # Besides the state: the backend's build (.build/), which Terraform
    # re-creates only when the backend changes, and the UI's dist/, which a
    # plan reads to decide what the bucket holds. node_modules/ is npm's.
    keep_dirs=frozenset(
        {"terraform.tfstate.d", ".terraform", ".build", "dist", "node_modules"}
    ),
)


@dataclass(frozen=True)
class Console:
    """Where one console's Terraform, backend and UI are."""

    root: Path

    @property
    def tf_dir(self) -> Path:
        return self.root / "infra-terraform"

    @property
    def backend_dir(self) -> Path:
        return self.root / "backend"

    @property
    def ui_dir(self) -> Path:
        return self.root

    @property
    def dist_dir(self) -> Path:
        return self.root / "dist"

    @property
    def backend_build(self) -> Path:
        return self.tf_dir / BACKEND_BUILD

    def backend_built(self) -> bool:
        """Whether the backend's build is here: every build copies handler.py in."""
        return (self.backend_build / "handler.py").is_file()


def resolve_console(work_dir: Path, tf_dir: str = "") -> Console:
    """``--tf-dir``, else the checkout's console, else this CLI's copy in *work_dir*."""
    if tf_dir:
        tf = Path(tf_dir).resolve()
        if not (tf / "main.tf").is_file():
            raise CliError(f"--tf-dir {tf_dir}: no main.tf there")
        console = Console(tf.parent)
        if (
            not (console.backend_dir / "handler.py").is_file()
            or not (console.ui_dir / "package.json").is_file()
        ):
            raise CliError(
                f"--tf-dir {tf_dir}: the admin console's infra-terraform/ has "
                "backend/ and the UI (package.json) beside it; "
                f"{tf.parent} has not"
            )
        return console
    checkout = _infra.checkout_root(work_dir)
    if checkout is not None:
        root = checkout / "socialagent-admin-console"
        if (root / "infra-terraform" / "main.tf").is_file():
            return Console(root)
    return Console(_infra.materialize(work_dir, console_dir(), copy=CONSOLE_COPY))


# ── the YAML ────────────────────────────────────────────────────────────────

_TOP_KEYS = {
    "project_name",
    "environment",
    "aws_region",
    "admin_emails",
    "shared_runtime_bucket",
    "tags",
    "state",
}
_STATE_KEYS = {"bucket", "key", "region", "use_lockfile"}


def config_path(work_dir: Path, env: str) -> Path:
    return work_dir / f"socialagent-console.{env}.yaml"


def _text(path: Path, data: dict[str, Any], key: str, where: str = "") -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{path.name}: `{where}{key}` must be a non-empty string")
    return value


def load_config(path: Path, env: str) -> dict[str, Any]:
    """Read and check *path*; return it with the state defaults filled in."""
    if not path.is_file():
        raise ConfigError(
            f"{path.name} not found in {path.parent}. Write it as "
            "docs/admin-console.md (Deploy from a pip install) shows."
        )
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must be a YAML mapping of fields")
    unknown = sorted(set(data) - _TOP_KEYS)
    if unknown:
        raise ConfigError(
            f"{path.name}: unknown field(s) {', '.join(unknown)}; the fields are "
            + ", ".join(sorted(_TOP_KEYS))
        )
    for key in ("project_name", "aws_region", "shared_runtime_bucket"):
        _text(path, data, key)
    environment = _text(path, data, "environment")
    if environment not in CONSOLE_ENVIRONMENTS:
        raise ConfigError(
            f"{path.name}: `environment` must be one of "
            f"{', '.join(CONSOLE_ENVIRONMENTS)}, not {environment!r}"
        )
    # As for the stack: --env picks the file, the file names the console, so a
    # file copied to another name cannot send a destroy to the wrong console.
    if environment != env:
        raise ConfigError(
            f"{path.name} says `environment: {environment}`, but --env is {env}"
        )
    emails = data.get("admin_emails")
    if (
        not isinstance(emails, list)
        or not emails
        or not all(isinstance(e, str) and "@" in e for e in emails)
    ):
        raise ConfigError(
            f"{path.name}: `admin_emails` must be a non-empty list of email addresses"
        )
    tags = data.get("tags", {})
    if not isinstance(tags, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in tags.items()
    ):
        raise ConfigError(f"{path.name}: `tags` must be a mapping of strings")
    state = data.get("state")
    if not isinstance(state, dict):
        raise ConfigError(
            f"{path.name}: `state` must be a mapping with at least `bucket` "
            "(the S3 bucket that holds the console's Terraform state)"
        )
    unknown = sorted(set(state) - _STATE_KEYS)
    if unknown:
        raise ConfigError(
            f"{path.name}: unknown field(s) state.{', state.'.join(unknown)}; the "
            "fields are state." + ", state.".join(sorted(_STATE_KEYS))
        )
    _text(path, state, "bucket", "state.")
    state = {
        "key": DEFAULT_STATE_KEY.format(
            project_name=data["project_name"], environment=environment
        ),
        "region": data["aws_region"],
        "use_lockfile": True,
        **state,
    }
    _text(path, state, "key", "state.")
    _text(path, state, "region", "state.")
    if not isinstance(state["use_lockfile"], bool):
        raise ConfigError(f"{path.name}: `state.use_lockfile` must be true or false")
    return {**data, "tags": tags, "state": state}


def tfvars(config: dict[str, Any]) -> dict[str, Any]:
    """The console's Terraform variables the YAML sets."""
    out = {
        key: config[key]
        for key in (
            "project_name",
            "environment",
            "aws_region",
            "admin_emails",
            "shared_runtime_bucket",
        )
    }
    if config["tags"]:
        out["tags"] = config["tags"]
    return out


def backend_config(config: dict[str, Any]) -> dict[str, str]:
    state = config["state"]
    backend = {
        "bucket": state["bucket"],
        "key": state["key"],
        "region": state["region"],
        "encrypt": "true",
    }
    # Only when on: Terraform before 1.10 does not know the setting at all.
    if state["use_lockfile"]:
        backend["use_lockfile"] = "true"
    return backend


# ── preflight ───────────────────────────────────────────────────────────────


def node_version(node: str = "node") -> tuple[int, int] | None:
    """``node --version`` as (major, minor), or ``None`` when it cannot be read."""
    try:
        out = run([node, "--version"], capture=True).stdout
    except CliError:
        return None
    match = re.match(r"v?(\d+)\.(\d+)", out.strip())
    return (int(match.group(1)), int(match.group(2))) if match else None


def preflight(command: str, *, build: bool) -> None:
    """Fail before anything changes when a program *command* runs is missing.

    ``deploy`` builds the UI (Node.js and npm) and the backend (Terraform's
    local-exec runs ``python3 -m pip``); ``plan`` and ``destroy`` need only
    Terraform.
    """
    if not build:
        require_on_path(command, "terraform")
        return
    require_on_path(command, "terraform", "node", "npm", "python3")
    found = node_version(shutil.which("node") or "node")
    minimum = ".".join(map(str, NODE_MINIMUM))
    if found is None:
        raise CliError(
            f"`socialagent {command}` could not read `node --version`; it builds "
            f"the UI with Node.js {minimum} or later"
        )
    if found < NODE_MINIMUM:
        raise CliError(
            f"`socialagent {command}` builds the UI with Node.js {minimum} or "
            f"later; node on PATH is {found[0]}.{found[1]}"
        )


# ── Terraform ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Job:
    """One console command's inputs, resolved."""

    work_dir: Path
    cfg_path: Path
    config: dict[str, Any]
    console: Console
    var_file: Path

    @property
    def data_dir(self) -> Path:
        return (
            self.work_dir
            / ".socialagent"
            / "console-terraform"
            / self.config["environment"]
        )

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["TF_DATA_DIR"] = str(self.data_dir)
        env.setdefault("AWS_REGION", self.config["aws_region"])
        if not env.get("TF_PLUGIN_CACHE_DIR"):
            cache = self.work_dir / ".socialagent" / "plugin-cache"
            cache.mkdir(parents=True, exist_ok=True)
            env["TF_PLUGIN_CACHE_DIR"] = str(cache)
        return env

    def tf(self, *args: str) -> list[str]:
        return ["terraform", f"-chdir={self.console.tf_dir}", *args]

    def variables(self) -> list[str]:
        return [
            f"-var-file={self.var_file}",
            "-var",
            f"backend_dir={self.console.backend_dir}",
            "-var",
            f"build_dir={self.console.dist_dir}",
        ]


def _prepare(args: Any) -> Job:
    work_dir = Path.cwd().resolve()
    cfg_path = config_path(work_dir, args.env)
    config = load_config(cfg_path, args.env)
    console = resolve_console(work_dir, getattr(args, "tf_dir", ""))
    var_file = (
        _tfvars.work_dir(work_dir) / f"console.{config['environment']}.tfvars.json"
    )
    var_file.write_text(json.dumps(tfvars(config), indent=2) + "\n")
    job = Job(work_dir, cfg_path, config, console, var_file)
    job.data_dir.mkdir(parents=True, exist_ok=True)
    print(
        f"Admin console {config['project_name']} ({config['environment']}) — "
        f"{console.root}, state s3://{config['state']['bucket']}/{config['state']['key']}"
    )
    return job


def _init(job: Job, runner: Runner) -> None:
    runner(
        job.tf(
            "init",
            "-input=false",
            "-reconfigure",
            *(
                f"-backend-config={k}={v}"
                for k, v in backend_config(job.config).items()
            ),
        ),
        env=job.env(),
    )


def _rebuild_backend(job: Job) -> list[str]:
    """``-replace`` of the backend's build when it is missing here, else nothing.

    The build lives only on the machine that ran the last apply. Elsewhere (a
    new machine, CI, a deleted copy) state says the build ran, so Terraform
    would not run it again, and its archive_file fails on the missing
    directory. Replacing the build runs it again and makes the archive wait
    for it.
    """
    if job.console.backend_built():
        return []
    print("The backend's build is not on this machine; this run builds it again.")
    return [f"-replace={BACKEND_BUILD_RESOURCE}"]


def _output(job: Job, runner: Runner, name: str) -> str:
    return runner(
        job.tf("output", "-raw", name), env=job.env(), capture=True
    ).stdout.strip()


def invalidate(distribution_id: str, region: str, cloudfront: Any = None) -> str:
    """Invalidate every path of the distribution; return the invalidation id."""
    if cloudfront is None:
        import boto3  # noqa: PLC0415

        cloudfront = boto3.client("cloudfront", region_name=region)
    response = cloudfront.create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": 1, "Items": ["/*"]},
            # Unique per call: a reused reference returns the earlier
            # invalidation instead of making a new one.
            "CallerReference": f"socialagent-console-{uuid.uuid4()}",
        },
    )
    return response["Invalidation"]["Id"]


def deploy(args: Any, runner: Runner = run, cloudfront: Any = None) -> None:
    """``socialagent console deploy [--env] [--yes] [--tf-dir]``."""
    # A fake runner (the tests') runs nothing, so only the real one needs them.
    if runner is run:
        preflight("console deploy", build=True)
    job = _prepare(args)
    _require_approval_source(args.yes, "console deploy")
    env = job.env()
    _init(job, runner)

    print("── 1/4: infrastructure (Cognito, API, S3, CloudFront)")
    # Plan to a file and apply that file, as `socialagent deploy` does, so what
    # the operator confirmed is what runs.
    plan_file = job.data_dir / "console.tfplan"
    plan_file.touch(mode=0o600)
    try:
        runner(
            job.tf(
                "plan",
                "-input=false",
                *job.variables(),
                *_rebuild_backend(job),
                f"-out={plan_file}",
            ),
            env=env,
        )
        if not args.yes and not _confirm("Apply this plan?"):
            raise CliError("cancelled; nothing applied")
        runner(job.tf("apply", "-input=false", str(plan_file)), env=env)
    finally:
        # The plan file carries the prior state in clear.
        plan_file.unlink(missing_ok=True)

    print("── 2/4: building the UI with the console's Cognito ids and API URL")
    build_env = {
        **os.environ,
        "VITE_USER_POOL_ID": _output(job, runner, "cognito_user_pool_id"),
        "VITE_USER_POOL_CLIENT_ID": _output(job, runner, "cognito_client_id"),
        "VITE_IDENTITY_POOL_ID": _output(job, runner, "cognito_identity_pool_id"),
        "VITE_AWS_REGION": job.config["aws_region"],
        "VITE_API_URL": _output(job, runner, "api_url") + "api",
    }
    # The build needs no package's install script (Vite loads esbuild's binary
    # from its platform package), so none runs on the deployer's machine.
    runner(["npm", "ci", "--ignore-scripts"], cwd=job.console.ui_dir)
    runner(["npm", "run", "build"], cwd=job.console.ui_dir, env=build_env)

    print("── 3/4: uploading the UI")
    # The same changes as `make ui-deploy`'s second apply: the files of dist/.
    runner(job.tf("apply", "-input=false", "-auto-approve", *job.variables()), env=env)

    print("── 4/4: invalidating the CloudFront cache")
    distribution = _output(job, runner, "cloudfront_distribution_id")
    invalidation = invalidate(distribution, job.config["aws_region"], cloudfront)
    print(f"Invalidation {invalidation} on {distribution}")
    print(f"✓ Admin console deployed: {_output(job, runner, 'cloudfront_url')}")


def plan(args: Any, runner: Runner = run) -> None:
    """``socialagent console plan [--env] [--tf-dir]``: init and plan, nothing built."""
    if runner is run:
        preflight("console plan", build=False)
    job = _prepare(args)
    _init(job, runner)
    runner(
        job.tf("plan", "-input=false", *job.variables(), *_rebuild_backend(job)),
        env=job.env(),
    )


def destroy(args: Any, runner: Runner = run) -> None:
    """``socialagent console destroy [--env] [--yes] [--tf-dir]``."""
    if runner is run:
        preflight("console destroy", build=False)
    job = _prepare(args)
    _require_approval_source(args.yes, "console destroy")
    _init(job, runner)
    cmd = job.tf("destroy", *job.variables())
    if args.yes:
        cmd += ["-auto-approve", "-input=false"]
    # A destroy plan reads the backend's archive too, and cannot -replace the
    # build. The archive of a stand-in file lets it plan; nothing uploads it,
    # since the function is destroyed, and the stand-in goes afterwards, so a
    # later deploy still sees no build here and builds it.
    stand_in = None
    if not job.console.backend_built():
        job.console.backend_build.mkdir(parents=True, exist_ok=True)
        stand_in = job.console.backend_build / ".socialagent-destroy"
        stand_in.write_text("A stand-in for the backend's build, for a destroy.\n")
    try:
        runner(cmd, env=job.env())
    finally:
        if stand_in is not None:
            stand_in.unlink(missing_ok=True)
    print("✓ Admin console destroyed")

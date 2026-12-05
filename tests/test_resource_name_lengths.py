# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every resource name the stack's Terraform writes fits its service's limit.

The names are built from ``environment`` and ``project_name``, so the longest
of each that ``infra-terraform/variables.tf`` accepts makes the longest name.
``variables.tf`` checks neither against the services' limits (#246). With
per-stack buckets ``plan`` already refused a longer ``test`` or ``prod`` name,
so nothing was created; with ``shared_runtime_bucket`` set, a longer name could
pass ``plan`` and fail part way through ``apply`` (at 32 characters with
``test`` or ``prod``, on the template-sync bucket).

The check reads the ``.tf`` sources, with no Terraform binary: each name
attribute of a resource, written as one quoted string that interpolates the
stack's prefix, is rebuilt from the longest values and compared with
``LIMITS``. A new resource type or name attribute has no entry there, which
fails the test until its limit is added, and a name attribute that uses the
prefix on one line in a form the scan cannot rebuild (a conditional, a function
call) fails too. A name held in a local, passed in as a module variable or
written across several lines is not checked; none is written that way today.
Names the code builds at run time, such as EventBridge schedule names, are not
in the ``.tf`` files and have tests of their own.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TF_ROOT = REPO_ROOT / "infra-terraform"

ACCOUNT_ID = "123456789012"

# The longest name each service accepts: the botocore service model's max or
# pattern where it has one, and the service's documented limit where it has
# none (S3, Lambda, SQS, SNS, DynamoDB, CloudWatch dashboards, CloudTrail,
# CloudFormation). None marks a name with no documented length limit, listed
# so that it is a decision and not an omission.
LIMITS: dict[tuple[str, str], int | None] = {
    ("aws_s3_bucket", "bucket"): 63,
    ("aws_iam_role", "name"): 64,
    ("aws_iam_role_policy", "name"): 128,
    ("aws_iam_policy", "name"): 128,
    # The API takes an ARN up to 140; the name alone is 64.
    ("aws_lambda_function", "function_name"): 64,
    ("aws_lambda_layer_version", "layer_name"): 140,
    ("aws_bedrockagentcore_agent_runtime", "agent_runtime_name"): 48,
    ("aws_bedrockagentcore_memory", "name"): 48,
    ("aws_bedrock_guardrail", "name"): 50,
    ("aws_scheduler_schedule_group", "name"): 64,
    ("aws_sqs_queue", "name"): 80,
    ("aws_sns_topic", "name"): 256,
    ("aws_sns_topic", "display_name"): 100,
    ("aws_codebuild_project", "name"): 150,
    ("aws_ecr_repository", "name"): 256,
    ("aws_dynamodb_table", "name"): 255,
    ("aws_secretsmanager_secret", "name"): 512,
    ("aws_cloudwatch_log_group", "name"): 512,
    ("aws_cloudwatch_metric_alarm", "alarm_name"): 255,
    ("aws_cloudwatch_dashboard", "dashboard_name"): 255,
    ("aws_cloudtrail", "name"): 128,
    ("aws_cloudformation_stack", "name"): 128,
    ("aws_cloudwatch_log_resource_policy", "policy_name"): None,
    ("aws_api_gateway_rest_api", "name"): None,
    ("aws_api_gateway_api_key", "name"): None,
    ("aws_api_gateway_authorizer", "name"): None,
    ("aws_api_gateway_usage_plan", "name"): None,
}

# Attributes that only describe a resource; their limits are far beyond reach.
_DESCRIPTIVE = {"description"}

# A for_each key or value inside a name, replaced by the longest it can be.
_EACH = {
    # modules/monitoring: one alarm per Lambda function name.
    ("aws_cloudwatch_metric_alarm", "alarm_name", "${each.value}"): "f" * 64,
    # modules/secrets: one secret per name the deployer lists, which only the
    # service limits, so only the prefix is checked here.
    ("aws_secretsmanager_secret", "name", "${each.key}"): "s",
}

_BLOCK = re.compile(r'^resource "([^"]+)" "([^"]+)"')
_TOP = re.compile(r"^[a-z_]+\b")
_ATTR = re.compile(r'^\s*([a-z_]+)\s*=\s*"(.*)"\s*$')
# A quoted value may hold quotes inside an interpolation, as replace() does.
_PREFIX_DEF = re.compile(
    r'(prefix(?:_s3|_underscore)?)\s*=\s*("(?:\$\{[^}]*\}|[^"$])*"|lower\(local\.prefix\))'
)
_STACK_INPUTS = (
    "${local.prefix",
    "${local.stack_id}",
    "${var.environment}",
    "${var.project_name}",
)
_ANY_ATTR = re.compile(r"^\s*([a-z_]+)\s*=\s*(.+?)\s*$")
_STACK_REFERENCE = re.compile(
    r"local\.(?:prefix|stack_id)|var\.(?:project_name|environment)"
)


def _longest_inputs() -> tuple[str, str]:
    """The longest environment and project name variables.tf accepts."""
    tf = (TF_ROOT / "variables.tf").read_text()
    project = tf[tf.index('variable "project_name"') :]
    pattern = re.search(r'regex\("([^"]+)"', project).group(1)
    rest_max = re.fullmatch(r"\^\[a-z\]\[a-z0-9-\]\{\d+,(\d+)\}\$", pattern).group(1)
    environment = tf[tf.index('variable "environment"') :]
    envs = re.findall(
        r'"([a-z]+)"', re.search(r"contains\(\[([^\]]+)\]", environment).group(1)
    )
    # Hyphens in the name change no length, and a letters-only name keeps the
    # underscore forms the same length too.
    return max(envs, key=len), "a" * (1 + int(rest_max))


def _resolve(template: str, prefixes: dict[str, str], env: str, project: str) -> str:
    out = template
    out = out.replace(
        '${replace(var.project_name, "-", "_")}', project.replace("-", "_")
    )
    out = out.replace("${var.environment}", env).replace("${var.project_name}", project)
    for name in ("prefix_underscore", "prefix_s3", "prefix"):
        if name in prefixes:
            out = out.replace(f"${{local.{name}}}", prefixes[name])
    out = out.replace("${local.stack_id}", f"{project}-{env}")
    out = out.replace("${local.account_id}", ACCOUNT_ID)
    return out.replace("${data.aws_caller_identity.current.account_id}", ACCOUNT_ID)


def _locals_blocks(text: str) -> list[str]:
    """The bodies of ``text``'s top-level ``locals`` blocks, comments removed.

    So a lifecycle rule's ``filter { prefix = ... }`` or a commented-out line
    cannot stand in for the module's prefix."""
    text = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(("#", "//"))
    )
    bodies = []
    for match in re.finditer(r"^locals\s*\{", text, re.MULTILINE):
        depth, start = 1, match.end()
        for index in range(start, len(text)):
            depth += {"{": 1, "}": -1}.get(text[index], 0)
            if depth == 0:
                bodies.append(text[start:index])
                break
    return bodies


def _prefixes(directory: Path, env: str, project: str) -> dict[str, str]:
    """The prefix locals one module (or the root) defines, resolved."""
    found: dict[str, str] = {}
    for tf in sorted(directory.glob("*.tf")):
        for body in _locals_blocks(tf.read_text()):
            # A block's own keys only: two spaces in, as terraform fmt (which
            # CI enforces) writes them, or the one key of a one-line block. A
            # key of a nested map is further in, and a trailing comment comes
            # after the first match on its line.
            lines = [body.strip()] if "\n" not in body else body.splitlines()
            for line in lines:
                if "\n" in body and not re.match(r"^  [a-z_]", line):
                    continue
                match = _PREFIX_DEF.match(line.strip())
                if match:
                    # Terraform refuses a local defined twice in a module, so a
                    # second one here is text the reader mistook for a key.
                    assert match.group(1) not in found, (
                        f"{directory.name}: {match.group(1)} read twice ({tf.name})"
                    )
                    found[match.group(1)] = match.group(2)
    resolved: dict[str, str] = {}
    for name in ("prefix", "prefix_underscore", "prefix_s3"):
        value = found.get(name)
        if value is None:
            continue
        if value == "lower(local.prefix)":
            resolved[name] = resolved["prefix"].lower()
        else:
            resolved[name] = _resolve(value.strip('"'), {}, env, project)
    return resolved


def _names(env: str, project: str) -> list[tuple[str, str, str, str]]:
    """(location, resource type, attribute, built name) for each stack name."""
    names = []
    for tf in sorted(TF_ROOT.rglob("*.tf")):
        parts = tf.relative_to(TF_ROOT).parts
        # bootstrap is its own root, named from state.prefix, not the project.
        if parts[0] in {"bootstrap", "tftest"} or ".terraform" in parts:
            continue
        prefixes = _prefixes(tf.parent, env, project)
        resource = None
        for number, line in enumerate(tf.read_text().splitlines(), 1):
            if _TOP.match(line):
                block = _BLOCK.match(line)
                resource = block.group(1) if block else None
                continue
            attr = _ATTR.match(line)
            if resource is None or attr is None or attr.group(1) in _DESCRIPTIVE:
                continue
            key, template = attr.group(1), attr.group(2)
            if not any(marker in template for marker in _STACK_INPUTS):
                continue
            for (rtype, rattr, token), stand_in in _EACH.items():
                if (rtype, rattr) == (resource, key):
                    template = template.replace(token, stand_in)
            location = f"{tf.relative_to(REPO_ROOT)}:{number}"
            names.append(
                (location, resource, key, _resolve(template, prefixes, env, project))
            )
    return names


def test_longest_inputs_follow_variables_tf():
    env, project = _longest_inputs()
    assert len(env) == 4
    assert re.fullmatch(r"^[a-z][a-z0-9-]{2,26}$", project)
    assert len(project) == 27


def test_scan_finds_the_stack_names():
    # A scan that silently matched nothing would pass the check below.
    found = {(rtype, attr) for _, rtype, attr, _ in _names(*_longest_inputs())}
    for expected in [
        ("aws_s3_bucket", "bucket"),
        ("aws_iam_role", "name"),
        ("aws_lambda_function", "function_name"),
        ("aws_bedrockagentcore_agent_runtime", "agent_runtime_name"),
        ("aws_bedrockagentcore_memory", "name"),
    ]:
        assert expected in found
    assert len(_names(*_longest_inputs())) > 50


def test_every_name_is_fully_resolved():
    unresolved = [
        f"{loc} {name}"
        for loc, _, _, name in _names(*_longest_inputs())
        if "${" in name
    ]
    assert not unresolved, (
        "names with an interpolation the check cannot size:\n" + "\n".join(unresolved)
    )


def test_every_name_has_a_known_limit():
    unknown = sorted(
        {
            f"{rtype}.{attr} ({loc})"
            for loc, rtype, attr, _ in _names(*_longest_inputs())
            if (rtype, attr) not in LIMITS
        }
    )
    assert not unknown, "add the service's name limit to LIMITS for:\n" + "\n".join(
        unknown
    )


def test_every_name_fits_its_limit():
    env, project = _longest_inputs()
    too_long = []
    for loc, rtype, attr, name in _names(env, project):
        limit = LIMITS.get((rtype, attr))
        if limit is not None and len(name) > limit:
            too_long.append(f"{loc} {rtype}.{attr}: {name} ({len(name)} > {limit})")
    assert not too_long, (
        f"with environment {env!r} and a {len(project)}-character project_name:\n"
        + "\n".join(too_long)
    )


def test_conversation_logs_bucket_is_the_tightest():
    # The bucket #246 found: 27 characters leaves it exactly at S3's 63.
    env, project = _longest_inputs()
    bucket = next(
        name
        for loc, _, _, name in _names(env, project)
        if loc.startswith("infra-terraform/main.tf") and "conversation-logs" in name
    )
    assert bucket == f"{env}-{project}-conversation-logs-{ACCOUNT_ID}"
    assert len(bucket) == 63


def _directories_with_names() -> list[Path]:
    env, project = _longest_inputs()
    return sorted(
        {(REPO_ROOT / loc.split(":")[0]).parent for loc, *_ in _names(env, project)}
    )


@pytest.mark.parametrize(
    "directory",
    _directories_with_names(),
    ids=lambda d: str(d.relative_to(TF_ROOT)) or "root",
)
def test_each_prefix_is_the_whole_stack_prefix(directory):
    # A prefix read short (a nested key, a comment) would measure every name
    # in the module short, and the length check would pass on it.
    env, project = _longest_inputs()
    expected = {f"{env}-{project}", f"{env}_{project.replace('-', '_')}"}
    prefixes = _prefixes(directory, env, project)
    assert all(value in expected for value in prefixes.values()), prefixes


def test_cli_rules_match_terraform():
    # The two CLI copies refuse what Terraform would, before anything is built.
    from socialagent.cli import _schema
    from socialagent.cli.init import PROJECT_NAME_PATTERN

    tf = (TF_ROOT / "variables.tf").read_text()
    project = tf[tf.index('variable "project_name"') :]
    terraform_pattern = re.search(r'regex\("([^"]+)"', project).group(1)
    assert _schema._PROJECT_RE.pattern == PROJECT_NAME_PATTERN == terraform_pattern
    # The lengths every refusal states, read back out of the pattern.
    low, high = map(int, re.search(r"\{(\d+),(\d+)\}", terraform_pattern).groups())
    lengths = f"{low + 1}-{high + 1}"
    terraform_message = re.search(r'error_message\s*=\s*"([^"]+)"', project).group(1)
    assert f"be {lengths} characters" in terraform_message
    assert _schema.PROJECT_NAME_RULE.startswith(f"{lengths} ")
    block = tf[tf.index('variable "environment"') :]
    envs = re.findall(
        r'"([a-z]+)"', re.search(r"contains\(\[([^\]]+)\]", block).group(1)
    )
    from socialagent.cli._errors import ENVIRONMENTS

    assert tuple(envs) == ENVIRONMENTS


@pytest.mark.parametrize(
    ("length", "valid"), [(3, True), (27, True), (28, False), (35, False)]
)
def test_cli_project_length(length, valid):
    from socialagent.cli import _schema

    config = {"project": "a" * length, "environment": "prod", "region": "us-east-1"}
    errors = [e for e in _schema.validate(config) if e.startswith("project must")]
    assert (errors == []) is valid


def test_no_name_uses_the_prefix_in_a_form_the_check_cannot_rebuild():
    # A conditional, a function call or a multi-line string would be skipped by
    # the scan above, and a name that is too long would pass unchecked.
    name_attrs = {attr for _, attr in LIMITS} | {"name_prefix", "bucket_prefix"}
    unreadable = []
    for tf in sorted(TF_ROOT.rglob("*.tf")):
        parts = tf.relative_to(TF_ROOT).parts
        if parts[0] in {"bootstrap", "tftest"} or ".terraform" in parts:
            continue
        resource = None
        for number, line in enumerate(tf.read_text().splitlines(), 1):
            if _TOP.match(line):
                block = _BLOCK.match(line)
                resource = block.group(1) if block else None
                continue
            attr = _ANY_ATTR.match(line)
            if resource is None or attr is None or attr.group(1) not in name_attrs:
                continue
            if _ATTR.match(line) or not _STACK_REFERENCE.search(attr.group(2)):
                continue
            unreadable.append(f"{tf.relative_to(REPO_ROOT)}:{number} {line.strip()}")
    assert not unreadable, "write these names as one quoted string:\n" + "\n".join(
        unreadable
    )

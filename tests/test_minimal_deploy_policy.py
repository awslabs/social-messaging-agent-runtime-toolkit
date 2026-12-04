# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Least-privilege checks for the documented minimal deploy policy."""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[1]
_POLICY_PATH = _REPO_ROOT / "infra-terraform" / "minimal-deploy-policy.json"
_LAMBDAS_TF = _REPO_ROOT / "infra-terraform" / "modules" / "lambdas" / "main.tf"
_IAM_TF = _REPO_ROOT / "infra-terraform" / "modules" / "iam" / "main.tf"
_VARIABLES_TF = _REPO_ROOT / "infra-terraform" / "variables.tf"
# IAM's limit for a managed policy, which it measures without whitespace.
_MANAGED_POLICY_MAX_CHARS = 6144
# The README's example stack, dev-sales-bot, for the policy's placeholders.
_EXAMPLE_STACK = {
    "<partition>": "aws",
    "<region>": "us-east-1",
    "<account-id>": "123456789012",
    "<environment>": "dev",
    "<project-name>": "sales-bot",
}
# A role of that stack, with its name suffix in Terraform in place of {}.
_EXAMPLE_ROLE_ARN = "arn:aws:iam::123456789012:role/dev-sales-bot-{}"
_EVENT_INVOKE_ACTIONS = {
    "lambda:PutFunctionEventInvokeConfig",
    "lambda:GetFunctionEventInvokeConfig",
    "lambda:UpdateFunctionEventInvokeConfig",
    "lambda:DeleteFunctionEventInvokeConfig",
}
# The AWS provider creates, reads, updates and deletes an aws_lambda_alias with
# these, and Lambda authorizes all four on the unqualified function ARN.
_ALIAS_ACTIONS = {
    "lambda:CreateAlias",
    "lambda:GetAlias",
    "lambda:UpdateAlias",
    "lambda:DeleteAlias",
}
# What the provider calls for an aws_iam_policy: CreatePolicy, which needs
# TagPolicy too because default_tags puts tags on the request; GetPolicy and
# GetPolicyVersion to read it; ListPolicyVersions, DeletePolicyVersion (the
# oldest, once there are five) and CreatePolicyVersion to change its document;
# ListPolicyVersions, DeletePolicyVersion and DeletePolicy to destroy it.
_MANAGED_POLICY_ACTIONS = {
    "iam:CreatePolicy",
    "iam:TagPolicy",
    "iam:GetPolicy",
    "iam:GetPolicyVersion",
    "iam:ListPolicyVersions",
    "iam:CreatePolicyVersion",
    "iam:DeletePolicyVersion",
    "iam:DeletePolicy",
}
# An aws_iam_role_policy_attachment attaches, finds the attachment in the
# role's list and detaches, each authorized on the role.
_ATTACHMENT_ACTIONS = {
    "iam:AttachRolePolicy",
    "iam:ListAttachedRolePolicies",
    "iam:DetachRolePolicy",
}
# Among the calls the provider makes for an aws_iam_role, the ones that create,
# read and delete it, each authorized on the role.
_ROLE_ACTIONS = {"iam:CreateRole", "iam:GetRole", "iam:DeleteRole"}
# A bucket of the example stack, with its name between the prefix and the
# account id in Terraform in place of {}.
_EXAMPLE_BUCKET_ARN = "arn:aws:s3:::dev-sales-bot-{}-123456789012"
# What the S3 statement grants on a bucket, and on the objects in it.
_BUCKET_ACTIONS = {
    "s3:CreateBucket",
    "s3:DeleteBucket",
    "s3:GetBucketPolicy",
    "s3:PutBucketPolicy",
    "s3:GetBucketVersioning",
    "s3:PutBucketVersioning",
    "s3:GetBucketPublicAccessBlock",
    "s3:PutBucketPublicAccessBlock",
    "s3:GetLifecycleConfiguration",
    "s3:PutLifecycleConfiguration",
    "s3:GetBucketAcl",
    "s3:GetBucketLocation",
    "s3:ListBucket",
}
_OBJECT_ACTIONS = {"s3:PutObject", "s3:GetObject", "s3:DeleteObject"}
# The bootstrap root's buckets belong to the account, not to a stack.
_BOOTSTRAP_DIR = _REPO_ROOT / "infra-terraform" / "bootstrap"
# A module's prefix, on a line of its own or in a one-line locals block.
_PREFIX_RE = r'(?:^|\{)\s*prefix\s*=\s*"\$\{var\.environment\}-\$\{var\.project_name\}"'
# What the provider calls for an aws_kms_key with a key policy, rotation on
# and tags: CreateKey, which needs PutKeyPolicy and TagResource for the policy
# and tags it carries, then EnableKeyRotation; DescribeKey, GetKeyPolicy,
# GetKeyRotationStatus and ListResourceTags while it waits for each to apply
# and on every read; PutKeyPolicy and UpdateKeyDescription when the policy or
# the description changes; ScheduleKeyDeletion to destroy it.
_KMS_KEY_ACTIONS = {
    "kms:CreateKey",
    "kms:PutKeyPolicy",
    "kms:TagResource",
    "kms:EnableKeyRotation",
    "kms:DescribeKey",
    "kms:GetKeyPolicy",
    "kms:GetKeyRotationStatus",
    "kms:ListResourceTags",
    "kms:UpdateKeyDescription",
    "kms:ScheduleKeyDeletion",
}
# The policy names a function by this template, with the function's name
# suffix in Terraform (webhook, scheduler, notification) in place of {}.
_ARN_TEMPLATE = (
    "arn:<partition>:lambda:<region>:<account-id>:"
    "function:<environment>-<project-name>-{}"
)
# And a managed policy by this one, with its name suffix in Terraform
# (agentcore-stack-denies) in place of {}.
_POLICY_ARN_TEMPLATE = (
    "arn:<partition>:iam::<account-id>:policy/<environment>-<project-name>-{}"
)


def _as_list(value: str | list[str]) -> list[str]:
    return [value] if isinstance(value, str) else value


def _matches_action(pattern: str, action: str) -> bool:
    return fnmatch.fnmatchcase(action.lower(), pattern.lower())


def _block(tf: str, kind: str, name: str) -> str:
    start = tf.index(f'resource "{kind}" "{name}"')
    return tf[start : tf.index("\n}\n", start)]


def _terraform_files() -> list[tuple[Path, str]]:
    """Every Terraform file of the stack, so a resource added anywhere later
    counts."""
    return [
        (tf_file, tf_file.read_text())
        for tf_file in sorted((_REPO_ROOT / "infra-terraform").rglob("*.tf"))
        if ".terraform" not in tf_file.parts
    ]


def _targeted_functions(kind: str) -> set[str]:
    """The name suffix of each Lambda that a ``kind`` resource names by its
    ``function_name``, such as an async invoke config or an alias."""
    targeted: set[str] = set()
    for tf_file, tf in _terraform_files():
        suffixes: dict[str, str] = {}
        for resource in re.findall(
            r'^resource "aws_lambda_function" "(\w+)"', tf, re.M
        ):
            named = re.search(
                r'^\s*function_name\s*=\s*"\$\{local\.prefix\}-([\w-]+)"\s*$',
                _block(tf, "aws_lambda_function", resource),
                re.M,
            )
            if named:
                suffixes[resource] = named.group(1)
        for name in re.findall(rf'^resource "{kind}" "(\w+)"', tf, re.M):
            target = re.search(
                r"^\s*function_name\s*=\s*aws_lambda_function\.(\w+)(?:\[\d+\])?"
                r"\.function_name\s*$",
                _block(tf, kind, name),
                re.M,
            )
            assert target and target.group(1) in suffixes, (
                f"{tf_file}: cannot tell which Lambda the {kind} {name} "
                'names, or its function_name is not "${local.prefix}-<name>"'
            )
            targeted.add(suffixes[target.group(1)])
    return targeted


def _invoke_config_functions() -> set[str]:
    """The name suffix of each Lambda the stack gives an async invoke config."""
    return _targeted_functions("aws_lambda_function_event_invoke_config")


def _alias_functions() -> set[str]:
    """The name suffix of each Lambda the stack gives an alias."""
    return _targeted_functions("aws_lambda_alias")


def _managed_policies() -> set[str]:
    """The name suffix of each managed policy the stack creates.

    Each must be named ``"${local.prefix}-<name>"`` in a file whose prefix is
    ``"${var.environment}-${var.project_name}"``, the name the policy's ARN
    template spells out."""
    named: set[str] = set()
    for tf_file, tf in _terraform_files():
        policies = re.findall(r'^resource "aws_iam_policy" "(\w+)"', tf, re.M)
        if not policies:
            continue
        assert re.search(
            r'^\s*prefix\s*=\s*"\$\{var\.environment\}-\$\{var\.project_name\}"\s*$',
            tf,
            re.M,
        ), f"{tf_file}: local.prefix is not <environment>-<project-name>"
        for policy in policies:
            name = re.search(
                r'^\s*name\s*=\s*"\$\{local\.prefix\}-([\w-]+)"\s*$',
                _block(tf, "aws_iam_policy", policy),
                re.M,
            )
            assert name, (
                f'{tf_file}: the managed policy {policy} is not named "${{local.prefix}}-<name>"'
            )
            named.add(name.group(1))
    return named


def _prefixed_dirs(files: list[tuple[Path, str]]) -> set[Path]:
    """The module directories whose ``local.prefix`` is
    ``<environment>-<project-name>``."""
    return {tf_file.parent for tf_file, tf in files if re.search(_PREFIX_RE, tf, re.M)}


def _stack_roles() -> dict[tuple[Path, str], str]:
    """The name suffix of each IAM role the stack creates, by its module's
    directory and resource name.

    Each must be named ``"<environment>-<project-name>-<name>"``, spelled out or
    as ``"${local.prefix}-<name>"`` in a module whose prefix is that, the names
    the role statement covers."""
    files = _terraform_files()
    prefixed = _prefixed_dirs(files)
    roles: dict[tuple[Path, str], str] = {}
    for tf_file, tf in files:
        for role in re.findall(r'^resource "aws_iam_role" "(\w+)"', tf, re.M):
            name = re.search(
                r'^\s*name\s*=\s*"(\$\{local\.prefix\}|'
                r'\$\{var\.environment\}-\$\{var\.project_name\})-([\w-]+)"\s*$',
                _block(tf, "aws_iam_role", role),
                re.M,
            )
            assert name, (
                f"{tf_file}: the role {role} is not named "
                '"<environment>-<project-name>-<name>"'
            )
            assert name.group(1) != "${local.prefix}" or tf_file.parent in prefixed, (
                f"{tf_file}: local.prefix is not <environment>-<project-name>"
            )
            roles[(tf_file.parent, role)] = name.group(2)
    return roles


def _stack_buckets() -> dict[tuple[Path, str], str]:
    """The name of each S3 bucket the stack creates, between its prefix and its
    account id, by its module's directory and resource name.

    Each must be named ``"${local.prefix}-<name>-<account id>"``, or with
    ``local.prefix_s3``, which is ``lower(local.prefix)``, in a module whose
    prefix is ``<environment>-<project-name>``: the names the S3 statement
    covers. Both name parts are lowercase already, so lowering keeps them."""
    files = [
        (tf_file, tf)
        for tf_file, tf in _terraform_files()
        if _BOOTSTRAP_DIR not in tf_file.parents
    ]
    prefixed = _prefixed_dirs(files)
    lowered = {
        tf_file.parent
        for tf_file, tf in files
        if re.search(r"^\s*prefix_s3\s*=\s*lower\(local\.prefix\)\s*$", tf, re.M)
    }
    account_local = {
        tf_file.parent
        for tf_file, tf in files
        if re.search(
            r"^\s*account_id\s*=\s*data\.aws_caller_identity\.current\.account_id\s*$",
            tf,
            re.M,
        )
    }
    buckets: dict[tuple[Path, str], str] = {}
    for tf_file, tf in files:
        for bucket in re.findall(r'^resource "aws_s3_bucket" "(\w+)"', tf, re.M):
            name = re.search(
                r'^\s*bucket\s*=\s*"\$\{local\.(prefix|prefix_s3)\}-([\w-]+)-'
                r'\$\{(local\.account_id|data\.aws_caller_identity\.current\.account_id)\}"\s*$',
                _block(tf, "aws_s3_bucket", bucket),
                re.M,
            )
            assert name, (
                f"{tf_file}: the bucket {bucket} is not named "
                '"<environment>-<project-name>-<name>-<account-id>"'
            )
            assert tf_file.parent in prefixed, (
                f"{tf_file}: local.prefix is not <environment>-<project-name>"
            )
            assert name.group(1) == "prefix" or tf_file.parent in lowered, (
                f"{tf_file}: local.prefix_s3 is not lower(local.prefix)"
            )
            assert (
                name.group(3) != "local.account_id" or tf_file.parent in account_local
            ), f"{tf_file}: local.account_id is not the caller's account id"
            buckets[(tf_file.parent, bucket)] = name.group(2)
    return buckets


def _attached_roles() -> dict[str, set[str]]:
    """The ``policy_arn`` of each policy the stack attaches to a role, by the
    role's name suffix."""
    roles = _stack_roles()
    attached: dict[str, set[str]] = {}
    for tf_file, tf in _terraform_files():
        for name in re.findall(
            r'^resource "aws_iam_role_policy_attachment" "(\w+)"', tf, re.M
        ):
            block = _block(tf, "aws_iam_role_policy_attachment", name)
            role = re.search(
                r"^\s*role\s*=\s*aws_iam_role\.(\w+)(?:\[\d+\])?\.name\s*$", block, re.M
            )
            policy = re.search(r"^\s*policy_arn\s*=\s*(\S.*?)\s*$", block, re.M)
            assert role and (tf_file.parent, role.group(1)) in roles and policy, (
                f"{tf_file}: cannot tell which stack role the attachment {name} names"
            )
            suffix = roles[(tf_file.parent, role.group(1))]
            attached.setdefault(suffix, set()).add(policy.group(1))
    return attached


def _fill(text: str, values: dict[str, str]) -> str:
    for placeholder, value in values.items():
        text = text.replace(placeholder, value)
    return text


def _allowed_on(needed: set[str], arn: str) -> set[str]:
    """The actions of ``needed`` that an Allow grants on ``arn``, with the
    placeholders filled in for the README's example stack."""
    policy = json.loads(_fill(_POLICY_PATH.read_text(), _EXAMPLE_STACK))
    return {
        action
        for statement in policy["Statement"]
        if statement.get("Effect") == "Allow"
        and any(
            fnmatch.fnmatchcase(arn, resource)
            for resource in _as_list(statement["Resource"])
        )
        for pattern in _as_list(statement.get("Action", []))
        for action in needed
        if _matches_action(pattern, action)
    }


def _allowed(needed: set[str]) -> set[str]:
    """The actions of ``needed`` that an Allow grants on any resource."""
    policy = json.loads(_POLICY_PATH.read_text())
    return {
        action
        for statement in policy["Statement"]
        if statement.get("Effect") == "Allow"
        for pattern in _as_list(statement.get("Action", []))
        for action in needed
        if _matches_action(pattern, action)
    }


def _assert_granted_exactly(
    actions: set[str], expected: set[str], what: str, owner: str
) -> None:
    """Each of ``actions`` is granted on each ARN template in ``expected``, by
    its exact name, and on no other resource.

    A NotAction that leaves one of them in, an action wildcard that reaches one,
    or a statement that grants one on anything else fails."""
    policy = json.loads(_POLICY_PATH.read_text())
    granted: dict[str, set[str]] = {}

    for statement in policy["Statement"]:
        if statement.get("Effect") != "Allow":
            continue
        if "NotAction" in statement:
            excluded = _as_list(statement["NotAction"])
            exposed = {
                action
                for action in actions
                if not any(_matches_action(pattern, action) for pattern in excluded)
            }
            assert not exposed, (
                f"NotAction grants {what} access without an exact action: "
                f"{sorted(exposed)}"
            )
            continue
        for pattern in _as_list(statement.get("Action", [])):
            matched = {action for action in actions if _matches_action(pattern, action)}
            if not matched:
                continue
            assert pattern in actions, (
                f"{pattern} grants {what} access through a wildcard"
            )
            resources = _as_list(statement["Resource"])
            assert set(resources) <= expected, (
                f"{statement.get('Sid')} grants {what} access on "
                f"{sorted(set(resources) - expected)}, not an exact ARN template of "
                f"{owner}"
            )
            for resource in resources:
                granted.setdefault(resource, set()).update(matched)

    for resource in sorted(expected):
        missing = actions - granted.get(resource, set())
        assert not missing, f"no statement grants {sorted(missing)} on {resource}"


def test_event_invoke_configuration_actions_require_the_exact_function_arns() -> None:
    """No broad action or resource can alter another Lambda's async settings.

    Each Lambda the stack gives an async invoke config gets the four actions on
    its exact ARN template, and no other resource gets any of them. The AWS
    provider applies such a config with Put, Get and Delete, so a config added
    to Terraform later fails here until the policy has a statement for it."""
    _assert_granted_exactly(
        _EVENT_INVOKE_ACTIONS,
        {_ARN_TEMPLATE.format(name) for name in _invoke_config_functions()},
        "EventInvokeConfig",
        "a Lambda the stack gives an invoke config",
    )


def test_alias_actions_require_the_exact_function_arns() -> None:
    """The deployer manages the notification Lambda's ``runtime`` alias and no
    other function's aliases.

    The agent runtime role's Allow names only that alias of the notification
    Lambda, so a deployer without these actions fails at the alias after the
    runtime already points at it. Each Lambda the stack gives an alias gets the
    four on its exact ARN template, unqualified, which is the resource Lambda
    authorizes them on, so an alias added to Terraform later fails here until
    the policy has a statement for it."""
    _assert_granted_exactly(
        _ALIAS_ACTIONS,
        {_ARN_TEMPLATE.format(name) for name in _alias_functions()},
        "alias",
        "a Lambda the stack gives an alias",
    )


def test_managed_policy_actions_require_the_exact_policy_arns() -> None:
    """The deployer manages the stack's own managed policies and no others.

    The provider's create, read, update and delete of each, tags included, are
    granted on its exact ARN template, and no other resource gets any of them,
    so a managed policy added to Terraform later fails here until the policy
    has a statement for it."""
    _assert_granted_exactly(
        _MANAGED_POLICY_ACTIONS,
        {_POLICY_ARN_TEMPLATE.format(name) for name in _managed_policies()},
        "managed policy",
        "a managed policy the stack creates",
    )


def test_deployer_can_attach_the_managed_policies_to_the_stack_roles() -> None:
    """Attaching a policy is authorized on the role, not on the policy, so with
    its placeholders filled in the role statement must grant it on each role
    the stack attaches a policy to, the agent runtime role among them."""
    attached = _attached_roles()
    assert any(
        policy.startswith("aws_iam_policy.")
        for policies in attached.values()
        for policy in policies
    ), "no role attaches a managed policy the stack creates"
    assert "agentcore-runtime" in attached
    for role in sorted(attached):
        arn = _EXAMPLE_ROLE_ARN.format(role)
        granted = _allowed_on(_ATTACHMENT_ACTIONS, arn)
        assert granted == _ATTACHMENT_ACTIONS, (
            f"not granted on {arn}: {sorted(_ATTACHMENT_ACTIONS - granted)}"
        )


def test_role_statement_covers_each_stack_role_and_no_other() -> None:
    """Each role the stack creates is ``<environment>-<project-name>-<name>``,
    so the deployer can create, read and delete it, and filled in for one stack
    the role statement reaches no role of another stack or account."""
    roles = set(_stack_roles().values())
    assert "agentcore-runtime" in roles
    for role in sorted(roles):
        arn = _EXAMPLE_ROLE_ARN.format(role)
        granted = _allowed_on(_ROLE_ACTIONS, arn)
        assert granted == _ROLE_ACTIONS, (
            f"not granted on {arn}: {sorted(_ROLE_ACTIONS - granted)}"
        )
    for arn in (
        "arn:aws:iam::123456789012:role/prod-sales-bot-agentcore-runtime",
        "arn:aws:iam::123456789012:role/dev-other-bot-agentcore-runtime",
        "arn:aws:iam::111122223333:role/dev-sales-bot-agentcore-runtime",
    ):
        assert not _allowed_on(_ROLE_ACTIONS | _ATTACHMENT_ACTIONS, arn), arn


def test_s3_statement_covers_each_stack_bucket_and_no_other() -> None:
    """Each bucket the stack creates is
    ``<environment>-<project-name>-<name>-<account-id>``, so filled in for one
    stack the S3 statement grants its bucket actions on each and its object
    actions in each, and none on a bucket of another stack, one whose project
    name is a prefix of this one's included."""
    buckets = set(_stack_buckets().values())
    assert {"conversation-logs", "audit-trails", "layer-build"} <= buckets
    for bucket in sorted(buckets):
        arn = _EXAMPLE_BUCKET_ARN.format(bucket)
        for needed, resource in (
            (_BUCKET_ACTIONS, arn),
            (_OBJECT_ACTIONS, f"{arn}/layer-source.zip"),
        ):
            granted = _allowed_on(needed, resource)
            assert granted == needed, (
                f"not granted on {resource}: {sorted(needed - granted)}"
            )
    for arn in (
        "arn:aws:s3:::prod-sales-bot-layer-build-123456789012",
        "arn:aws:s3:::dev-other-bot-layer-build-123456789012",
        "arn:aws:s3:::dev-sales-layer-build-123456789012",
    ):
        assert not _allowed_on(_BUCKET_ACTIONS | _OBJECT_ACTIONS, arn), arn
        assert not _allowed_on(_OBJECT_ACTIONS, f"{arn}/layer-source.zip"), arn


def test_deployer_can_read_the_log_groups_tags() -> None:
    """The provider lists a log group's tags with ``logs:ListTagsForResource``
    when it reads the group, right after creating it and on every refresh, so
    without it the first apply fails after each group exists and every later
    plan fails."""
    groups = [
        name
        for _, tf in _terraform_files()
        for name in re.findall(
            r'^resource "aws_cloudwatch_log_group" "(\w+)"', tf, re.M
        )
    ]
    assert groups, "the stack creates no log group"
    needed = {
        "logs:CreateLogGroup",
        "logs:DescribeLogGroups",
        "logs:ListTagsForResource",
        "logs:TagResource",
    }
    arn = "arn:aws:logs:us-east-1:123456789012:log-group:/aws/lambda/dev-sales-bot-webhook"
    granted = _allowed_on(needed, arn)
    assert granted == needed, f"not granted on {arn}: {sorted(needed - granted)}"


def test_policy_fits_a_managed_policy_with_the_longest_names() -> None:
    """The README has the policy attached as a managed policy, which IAM caps at
    6,144 characters without whitespace.

    Each scoped statement repeats the environment and project name, so it must
    fit with the longest the Terraform accepts, read from its validations, and
    the longest partition and Region names botocore lists, as well as with the
    placeholders left in."""
    variables = _VARIABLES_TF.read_text()
    project = re.search(
        r'regex\("\^\[a-z\]\[a-z0-9-\]\{\d+,(\d+)\}\$", var\.project_name\)',
        variables,
    )
    environments = re.search(r"contains\(\[([^\]]+)\], var\.environment\)", variables)
    assert project and environments, "cannot read the name limits from variables.tf"
    longest = {
        "<partition>": "aws-us-gov",
        "<region>": "us-isof-south-1",
        "<account-id>": "123456789012",
        "<environment>": max(re.findall(r'"(\w+)"', environments.group(1)), key=len),
        "<project-name>": "a" * (int(project.group(1)) + 1),
    }
    document = _POLICY_PATH.read_text()
    filled = _fill(document, longest)
    assert "<" not in filled, "a placeholder the README does not name"
    for text in (document, filled):
        size = len(re.sub(r"\s", "", text))
        assert size <= _MANAGED_POLICY_MAX_CHARS, (
            f"{size} characters without whitespace, over IAM's "
            f"{_MANAGED_POLICY_MAX_CHARS} for a managed policy"
        )


def test_deployer_can_manage_the_stack_kms_keys() -> None:
    """The provider reads a key's rotation status and tags on every refresh,
    and waits on both after creating it, so without them the first apply fails
    after the key exists and every later plan fails.

    The stack's keys carry a key policy and rotation, which the list assumes."""
    keys = [
        _block(tf, "aws_kms_key", name)
        for _, tf in _terraform_files()
        for name in re.findall(r'^resource "aws_kms_key" "(\w+)"', tf, re.M)
    ]
    assert keys, "the stack creates no KMS key"
    for key in keys:
        assert re.search(r"^\s*enable_key_rotation\s*=\s*true\s*$", key, re.M)
        assert re.search(r"^\s*policy\s*=", key, re.M)
    granted = _allowed(_KMS_KEY_ACTIONS)
    assert granted == _KMS_KEY_ACTIONS, (
        f"not granted: {sorted(_KMS_KEY_ACTIONS - granted)}"
    )


@pytest.mark.parametrize("function", ["webhook", "scheduler", "notification"])
def test_arn_template_supports_each_aws_partition_without_wildcards(
    function: str,
) -> None:
    """Replacing the documented fields produces one exact function ARN."""
    for partition, region in (
        ("aws", "us-east-1"),
        ("aws-cn", "cn-north-1"),
        ("aws-us-gov", "us-gov-west-1"),
    ):
        arn = (
            _ARN_TEMPLATE.format(function)
            .replace("<partition>", partition)
            .replace("<region>", region)
            .replace("<account-id>", "123456789012")
            .replace("<environment>", "dev")
            .replace("<project-name>", "sales-bot")
        )
        assert arn == (
            f"arn:{partition}:lambda:{region}:123456789012:"
            f"function:dev-sales-bot-{function}"
        )
        assert "*" not in arn
        assert "<" not in arn


def test_policy_arn_template_supports_each_aws_partition_without_wildcards() -> None:
    """Replacing the documented fields produces one exact managed policy ARN."""
    for partition in ("aws", "aws-cn", "aws-us-gov"):
        arn = (
            _POLICY_ARN_TEMPLATE.format("agentcore-stack-denies")
            .replace("<partition>", partition)
            .replace("<account-id>", "123456789012")
            .replace("<environment>", "dev")
            .replace("<project-name>", "sales-bot")
        )
        assert arn == (
            f"arn:{partition}:iam::123456789012:"
            "policy/dev-sales-bot-agentcore-stack-denies"
        )
        assert "*" not in arn
        assert "<" not in arn


def test_arn_templates_track_the_terraform_function_names() -> None:
    """The policy templates and Terraform retain the same stack-specific names.

    The webhook's and the scheduler's are the stack's two invoke configs, and
    the notification Lambda's is its one alias."""
    terraform = _LAMBDAS_TF.read_text()
    assert 'prefix = "${var.environment}-${var.project_name}"' in terraform
    assert 'function_name = "${local.prefix}-webhook"' in terraform
    assert 'function_name = "${local.prefix}-scheduler"' in terraform
    assert 'function_name = "${local.prefix}-notification"' in terraform
    assert _invoke_config_functions() == {"webhook", "scheduler"}
    assert _alias_functions() == {"notification"}


def test_policy_arn_template_tracks_the_terraform_policy_name() -> None:
    """The stack's one managed policy is the agent runtime role's Denies."""
    terraform = _IAM_TF.read_text()
    assert 'prefix = "${var.environment}-${var.project_name}"' in terraform
    assert 'name = "${local.prefix}-agentcore-stack-denies"' in terraform
    assert _managed_policies() == {"agentcore-stack-denies"}


def test_deployer_can_protect_and_expire_the_runtime_log_group() -> None:
    """The runtime log group's steps run ``aws logs`` with the deployer's
    credentials, and the provider puts, reads and deletes the data protection
    policies on it and on the Lambda groups.

    Each ``aws logs <command>`` in the module must be granted, read from the
    module itself, so a command added to it later fails here until it is."""
    monitoring = (
        _REPO_ROOT / "infra-terraform" / "modules" / "monitoring" / "main.tf"
    ).read_text()
    code = re.sub(r"^\s*#.*$", "", monitoring, flags=re.MULTILINE)
    commands = re.findall(r"\baws logs ([a-z-]+)", code)
    assert commands, "the runtime log group steps run no aws logs command"
    needed = {
        "logs:" + "".join(word.capitalize() for word in command.split("-"))
        for command in commands
    } | {
        "logs:PutDataProtectionPolicy",
        "logs:GetDataProtectionPolicy",
        "logs:DeleteDataProtectionPolicy",
    }
    assert {"logs:CreateLogGroup", "logs:PutRetentionPolicy"} <= needed
    granted = _allowed(needed)
    assert granted == needed, f"not granted: {sorted(needed - granted)}"


# A tag action and the action that undoes it. The provider's ``default_tags``
# applies ``local.common_tags`` and ``var.tags`` to every resource, so after a
# key is removed the next apply calls the untag API on each one (#244). The
# pairing is not a prefix swap: ``TagQueue`` goes with ``UntagQueue`` and
# CloudTrail's ``AddTags`` with ``RemoveTags``.
_UNTAG_FOR_TAG = {
    "iam:TagRole": "iam:UntagRole",
    "iam:TagPolicy": "iam:UntagPolicy",
    "lambda:TagResource": "lambda:UntagResource",
    "sns:TagResource": "sns:UntagResource",
    "sqs:TagQueue": "sqs:UntagQueue",
    "dynamodb:TagResource": "dynamodb:UntagResource",
    "bedrock-agentcore:TagResource": "bedrock-agentcore:UntagResource",
    "logs:TagResource": "logs:UntagResource",
    "kms:TagResource": "kms:UntagResource",
    "secretsmanager:TagResource": "secretsmanager:UntagResource",
    "bedrock:TagResource": "bedrock:UntagResource",
    "cloudtrail:AddTags": "cloudtrail:RemoveTags",
    "ssm:AddTagsToResource": "ssm:RemoveTagsFromResource",
}


def _granted(statement: dict) -> set[str]:
    return set(_as_list(statement.get("Action", [])))


def _allow_statements() -> list[dict]:
    policy = json.loads(_POLICY_PATH.read_text())
    return [s for s in policy["Statement"] if s.get("Effect") == "Allow"]


def test_every_tag_action_has_its_untag_pair_on_the_same_resources() -> None:
    """Each tag action is granted beside the action that undoes it.

    Read from the policy, so a tag action added to a statement later fails
    here until its pair is added to the same statement: the untag must reach
    the same resources the tag does, so it cannot live in another one."""
    missing: dict[str, list[str]] = {}
    for statement in _allow_statements():
        granted = _granted(statement)
        unpaired = [
            f"{tag} without {_UNTAG_FOR_TAG[tag]}"
            for tag in sorted(granted & set(_UNTAG_FOR_TAG))
            if _UNTAG_FOR_TAG[tag] not in granted
        ]
        if unpaired:
            missing[statement.get("Sid", "")] = unpaired
    assert not missing, f"tag actions with no untag pair: {missing}"


def test_the_pairing_table_covers_every_tag_action_in_the_policy() -> None:
    """A tag action the table does not know cannot be checked for its pair.

    Fails when a tag action appears in the policy that ``_UNTAG_FOR_TAG`` has
    no entry for, so the table is extended rather than silently skipped."""
    unknown = sorted(
        {
            action
            for statement in _allow_statements()
            for action in _granted(statement)
            if _is_tag_action(action)
        }
        - set(_UNTAG_FOR_TAG)
    )
    assert not unknown, f"tag actions missing from _UNTAG_FOR_TAG: {unknown}"


def _is_tag_action(action: str) -> bool:
    """Whether an action's verb tags a resource: ``TagRole``, ``TagQueue``,
    ``TagResource``, ``AddTags`` or ``AddTagsToResource``."""
    verb = action.rsplit(":", 1)[-1].lower()
    return verb.startswith("tag") or verb.startswith("addtags")


def _iam_policy_size(policy: dict) -> int:
    """The size IAM counts: the document without white space."""
    return len(json.dumps(policy, separators=(",", ":"), ensure_ascii=False))


@pytest.mark.xfail(
    _iam_policy_size(json.loads(_POLICY_PATH.read_text())) > 6144,
    strict=True,
    reason=(
        "minimal-deploy-policy.json is over IAM's 6,144-character limit for a "
        "managed policy and cannot be attached as one document. It was already "
        "6,196 before #244's untag actions; the split into two documents is "
        "#245. The split makes this pass and strict mode then fails the run, "
        "so the marker is removed with it."
    ),
)
def test_the_policy_fits_one_managed_policy() -> None:
    """Pinned per tests/test_cli_e2e.py: a known defect is an xfail until fixed."""
    assert _iam_policy_size(json.loads(_POLICY_PATH.read_text())) <= 6144

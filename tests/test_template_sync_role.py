# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The template sync role grants exactly the EUM Social calls the build makes.

The CodeBuild build runs ``socialagent templates sync`` without
``--delete-removed``. This reads, from the source, every ``self._client.<op>``
call that ``sync_templates`` reaches through the provider with
``delete_removed=False``, maps each to its IAM action, and compares that set
with the ``social-messaging:`` actions in ``modules/templates/main.tf``, both
ways: a call the role lacks fails the deployed sync, and a grant with no call
is one the build does not need.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

from socialagent.templates.sync import sync_templates

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SYNC_PY = _REPO_ROOT / "src" / "socialagent" / "templates" / "sync.py"
_PROVIDER_PY = _REPO_ROOT / "src" / "socialagent" / "providers" / "eum_social.py"
_TEMPLATES_TF = _REPO_ROOT / "infra-terraform" / "modules" / "templates" / "main.tf"

# boto3 socialmessaging operation -> IAM action. An operation missing here fails
# the test, so a new call gets its action named before it reaches the build.
_OPERATION_TO_ACTION = {
    "get_linked_whatsapp_business_account_phone_number": (
        "social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber"
    ),
    "list_whatsapp_message_templates": "social-messaging:ListWhatsAppMessageTemplates",
    "create_whatsapp_message_template": "social-messaging:CreateWhatsAppMessageTemplate",
    "update_whatsapp_message_template": "social-messaging:UpdateWhatsAppMessageTemplate",
    "get_whatsapp_message_template": "social-messaging:GetWhatsAppMessageTemplate",
    "delete_whatsapp_message_template": "social-messaging:DeleteWhatsAppMessageTemplate",
}


def _function(tree: ast.AST, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == name
        ):
            return node
    raise AssertionError(f"{name} not found")


def _tests_delete_removed(test: ast.expr) -> bool:
    """True when the branch runs only with delete_removed set."""
    if isinstance(test, ast.Name):
        return test.id == "delete_removed"
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return any(_tests_delete_removed(value) for value in test.values)
    return False


def _provider_methods_called(node: ast.AST) -> set[str]:
    """``provider.<method>`` calls reached with delete_removed=False."""
    if isinstance(node, ast.If) and _tests_delete_removed(node.test):
        children: list[ast.AST] = list(node.orelse)
    else:
        children = list(ast.iter_child_nodes(node))
    found: set[str] = set()
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "provider"
    ):
        found.add(node.func.attr)
    for child in children:
        found |= _provider_methods_called(child)
    return found


def _client_operations(
    methods: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    name: str,
    seen: set[str],
) -> set[str]:
    """``self._client.<op>`` calls in a method, its nested defs and the
    ``self.<method>`` calls it makes."""
    if name in seen:
        return set()
    seen.add(name)
    operations: set[str] = set()
    for node in ast.walk(methods[name]):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        target = node.func.value
        if (
            isinstance(target, ast.Attribute)
            and target.attr == "_client"
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
        ):
            operations.add(node.func.attr)
        elif (
            isinstance(target, ast.Name)
            and target.id == "self"
            and node.func.attr in methods
        ):
            operations |= _client_operations(methods, node.func.attr, seen)
    return operations


def _sync_operations() -> set[str]:
    sync_tree = ast.parse(_SYNC_PY.read_text(encoding="utf-8"))
    called = _provider_methods_called(_function(sync_tree, "sync_templates"))

    provider_tree = ast.parse(_PROVIDER_PY.read_text(encoding="utf-8"))
    provider_class = next(
        node
        for node in ast.walk(provider_tree)
        if isinstance(node, ast.ClassDef) and node.name == "EUMSocialProvider"
    )
    methods = {
        node.name: node
        for node in provider_class.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    missing = called - methods.keys()
    assert not missing, (
        f"sync_templates calls provider methods EUMSocialProvider lacks: {missing}"
    )

    operations: set[str] = set()
    seen: set[str] = set()
    for name in called:
        operations |= _client_operations(methods, name, seen)
    return operations


def _granted_actions() -> set[str]:
    return set(
        re.findall(
            r'"(social-messaging:[A-Za-z]+)"', _TEMPLATES_TF.read_text(encoding="utf-8")
        )
    )


def test_template_role_grants_exactly_the_sync_calls():
    # The build relies on the default: it passes no --delete-removed.
    assert (
        inspect.signature(sync_templates).parameters["delete_removed"].default is False
    )
    buildspec = re.search(
        r"<<-BUILDSPEC\n(.*?)\n\s*BUILDSPEC",
        _TEMPLATES_TF.read_text(encoding="utf-8"),
        re.S,
    )
    assert buildspec is not None
    assert "socialagent templates sync" in buildspec.group(1)
    assert "--delete-removed" not in buildspec.group(1)

    operations = _sync_operations()
    unmapped = operations - _OPERATION_TO_ACTION.keys()
    assert not unmapped, (
        f"name the IAM action of these socialmessaging calls: {unmapped}"
    )

    called_actions = {_OPERATION_TO_ACTION[op] for op in operations}
    assert called_actions == {
        "social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber",
        "social-messaging:ListWhatsAppMessageTemplates",
        "social-messaging:CreateWhatsAppMessageTemplate",
    }
    assert _granted_actions() == called_actions


def _hcl_block(text: str, header: str) -> str:
    start = text.index(header)
    depth = 0
    for i in range(text.index("{", start), len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start : i + 1]
    raise AssertionError(f"unbalanced block {header}")


def test_root_passes_waba_id_to_the_templates_module():
    """The template role reads whatsapp.waba_id only if the root hands it on."""
    root = (_REPO_ROOT / "infra-terraform" / "main.tf").read_text()
    block = _hcl_block(root, 'module "templates"')
    assert re.search(r"^\s*waba_id\s*=\s*var\.waba_id\s*$", block, re.MULTILINE), block


def test_template_sync_runs_after_its_policy():
    """The sync build runs after the role's policy is written, so it uses the new grants."""
    trigger = _hcl_block(
        _TEMPLATES_TF.read_text(), 'resource "null_resource" "trigger_template_sync"'
    )
    depends = re.search(r"depends_on\s*=\s*\[([^\]]*)\]", trigger)
    assert depends and "aws_iam_role_policy.template_sync" in depends.group(1), trigger

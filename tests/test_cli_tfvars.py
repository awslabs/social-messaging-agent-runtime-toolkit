# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""socialagent.<env>.yaml (v3) -> Terraform variables."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from socialagent.cli import _schema
from socialagent.cli._errors import ConfigError
from socialagent.cli._tfvars import generate, terraform_variables, tfvars_path, write

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_TF = REPO_ROOT / "infra-terraform"

_BASE = {
    "schema_version": 3,
    "project": "my-bot",
    "environment": "dev",
    "region": "us-east-1",
}


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, Path]:
    """A fake checkout: <root>/infra-terraform (real variables.tf) + <root>/projects/my-bot."""
    tf = tmp_path / "infra-terraform"
    tf.mkdir()
    (tf / "variables.tf").write_text((REAL_TF / "variables.tf").read_text())
    project = tmp_path / "projects" / "my-bot"
    (project / "handlers").mkdir(parents=True)
    return project, tf


def test_parses_every_variable_and_the_required_ones():
    variables = terraform_variables(REAL_TF)
    assert len(variables) == 67
    required = {n for n, req in variables.items() if req}
    assert required == {
        "project_name",
        "environment",
        "agent_source_dir",
        "handlers_dir",
    }


def test_minimal_config_matches_a_hand_written_tfvars(checkout):
    project, tf = checkout
    out = generate({**_BASE, "deployment_type": "zip"}, project, tf)
    # The shape `socialagent init` used to write into infra-terraform/envs/.
    assert out == {
        "project_name": "my-bot",
        "environment": "dev",
        "aws_region": "us-east-1",
        "deployment_type": "zip",
        "agent_source_dir": "../projects/my-bot",
        "handlers_dir": "../projects/my-bot/handlers",
    }


def test_project_outside_the_checkout_gets_absolute_paths(tmp_path, checkout):
    _, tf = checkout
    elsewhere = tmp_path.parent / f"{tmp_path.name}-elsewhere" / "bot"
    elsewhere.mkdir(parents=True)
    out = generate(_BASE, elsewhere, tf)
    assert out["agent_source_dir"] == str(elsewhere.resolve())
    assert out["handlers_dir"] == str((elsewhere / "handlers").resolve())


def test_absent_fields_are_omitted_so_terraform_defaults_apply(checkout):
    project, tf = checkout
    out = generate(_BASE, project, tf)
    for variable in (
        "templates_path",
        "agent_image_tag",
        "enable_state_table",
        "secrets",
    ):
        assert variable not in out


def test_first_class_sections_map_to_their_variables(checkout):
    project, tf = checkout
    cfg = {
        **_BASE,
        "agent": {
            "image_tag": "v1",
            "dockerfile": "Dockerfile.x",
            "environment": {"A": "1"},
        },
        "whatsapp": {"phone_number_id": "arn:aws:p", "templates": "templates.yaml"},
        "error_messages": {"generic": "Disculpa."},
        "features": {"state_table": True},
    }
    out = generate(cfg, project, tf)
    assert out["agent_image_tag"] == "v1"
    assert out["dockerfile_path"] == "Dockerfile.x"  # relative to source dir, verbatim
    assert out["agent_environment_variables"] == {"A": "1"}
    assert out["phone_number_id"] == "arn:aws:p"
    assert out["templates_path"] == "../projects/my-bot/templates.yaml"
    assert out["error_msg_generic"] == "Disculpa."
    assert out["enable_state_table"] is True


def test_waba_id_reaches_the_tfvars(checkout):
    # The template sync role manages templates on this WABA only.
    project, tf = checkout
    cfg = {
        **_BASE,
        "whatsapp": {
            "phone_number_id": "phone-number-id-0123456789abcdef",
            "waba_id": "waba-0123456789abcdef",
        },
    }
    out = generate(cfg, project, tf)
    assert out["waba_id"] == "waba-0123456789abcdef"


def test_secrets_are_names_only(checkout):
    project, tf = checkout
    out = generate({**_BASE, "secrets": ["partner_api", "crm"]}, project, tf)
    assert out["secrets"] == {"partner_api": {}, "crm": {}}


def test_terraform_block_passes_through(checkout):
    project, tf = checkout
    out = generate(
        {**_BASE, "terraform": {"log_retention_days": 14, "tags": {"a": "b"}}},
        project,
        tf,
    )
    assert out["log_retention_days"] == 14
    assert out["tags"] == {"a": "b"}


def test_guardrail_policy_passes_through(checkout):
    # The guardrail's messages and topics are per project, Spanish ones included.
    project, tf = checkout
    policy = {
        "guardrail_blocked_input_message": "Lo siento, no puedo ayudarte con eso.",
        "guardrail_blocked_output_message": "Lo siento, no puedo compartir eso.",
        "guardrail_denied_topics": [],
        "guardrail_content_filter_strength": "HIGH",
    }
    out = generate({**_BASE, "terraform": policy}, project, tf)
    assert {k: out[k] for k in policy} == policy


def test_removed_enable_guardrails_reaches_the_plan(checkout):
    # enable_guardrails stays declared so that its validation fails the plan on
    # any value; dropped here, a leftover one would be ignored again.
    project, tf = checkout
    out = generate({**_BASE, "terraform": {"enable_guardrails": False}}, project, tf)
    assert out["enable_guardrails"] is False


def test_unknown_terraform_key_is_an_error(checkout):
    project, tf = checkout
    with pytest.raises(ConfigError, match="log_retention_dayz is not a variable"):
        generate({**_BASE, "terraform": {"log_retention_dayz": 1}}, project, tf)


def test_every_generated_key_is_a_real_variable(checkout):
    # A maximal config: every first-class field set.
    project, tf = checkout
    cfg = {
        **_BASE,
        "deployment_type": "zip",
        "description": "d",
        "blueprint": "minimal",
    }
    for dotted in _schema.FIRST_CLASS:
        head, _, tail = dotted.partition(".")
        if tail:
            cfg.setdefault(head, {})[tail] = "x"
    cfg["features"] = {"state_table": True, "scheduler_lambda": False}
    cfg["agent"]["environment"] = {"A": "1"}
    cfg["secrets"] = ["s"]
    out = generate(cfg, project, tf)
    assert set(out) <= set(terraform_variables(tf))
    assert len(out) == len(_schema.FIRST_CLASS) + 1


def test_write_creates_gitignored_json(checkout):
    project, tf = checkout
    path = write(_BASE, project, tf)
    assert path == tfvars_path(project, _BASE)
    assert path.name == "my-bot-dev.tfvars.json"
    assert json.loads(path.read_text())["project_name"] == "my-bot"
    assert (path.parent / ".gitignore").read_text().strip().endswith("*")


# ── The SDK package a root with no checkout above it installs ──────────────


def test_sdk_variables_are_written_where_terraform_declares_them(checkout):
    project, tf = checkout
    sdk = {"sdk_package_spec": "smart-socialagent==2026.10.0"}
    out = generate(_BASE, project, tf, sdk)
    assert out["sdk_package_spec"] == "smart-socialagent==2026.10.0"
    assert "sdk_package_spec" not in generate(_BASE, project, tf)


def test_sdk_variables_are_dropped_for_a_root_without_them(checkout):
    # A --tf-dir root from before package mode declares neither variable.
    project, tf = checkout
    text = (tf / "variables.tf").read_text()
    (tf / "variables.tf").write_text(text.split('variable "sdk_package_spec"')[0])
    out = generate(_BASE, project, tf, {"sdk_package_spec": "smart-socialagent==1.0"})
    assert "sdk_package_spec" not in out


@pytest.mark.parametrize("key", ["sdk_package_spec", "sdk_wheel_path"])
def test_a_terraform_entry_may_not_choose_the_sdk(checkout, key):
    # The CLI decides the SDK's source from how it was installed; a YAML key
    # would let a project's file put another package in the Lambdas.
    project, tf = checkout
    config = {**_BASE, "terraform": {key: "smart-socialagent==2026.9.0"}}
    with pytest.raises(ConfigError, match=f"{key} cannot be set here"):
        generate(
            config, project, tf, {"sdk_package_spec": "smart-socialagent==2026.10.0"}
        )


def test_write_carries_the_sdk_variables(checkout):
    project, tf = checkout
    wheel = str(project / "dist" / "x.whl")
    path = write(_BASE, project, tf, {"sdk_wheel_path": wheel})
    assert json.loads(path.read_text())["sdk_wheel_path"] == wheel

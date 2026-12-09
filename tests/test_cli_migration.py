# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The hard cut of ADR-0013: what counts as an unmigrated project, and the
refusal that names the steps. ``deploy`` and ``dev`` call it once the deploy
supplies the runtime."""

from __future__ import annotations

from pathlib import Path

import pytest

from socialagent.cli._errors import CliError
from socialagent.cli._migration import (
    check_migrated,
    find_unmigrated,
    runtime_command_stub,
)


def _env_file(project: Path, env: str, version: int | None) -> None:
    line = "" if version is None else f"schema_version: {version}\n"
    (project / f"socialagent.{env}.yaml").write_text(
        f"{line}project: my-bot\nenvironment: {env}\nregion: us-east-1\n",
        encoding="utf-8",
    )


def _copy(directory: Path) -> None:
    (directory / "socialagent_runtime").mkdir(parents=True)
    (directory / "socialagent_runtime" / "__init__.py").write_text("")


def test_a_migrated_project_passes(tmp_path):
    _env_file(tmp_path, "dev", 4)
    _env_file(tmp_path, "prod", 4)
    assert find_unmigrated(tmp_path) is None
    check_migrated(tmp_path)


def test_an_existing_project_gets_both_steps_schema_first(tmp_path):
    _env_file(tmp_path, "dev", 3)
    _env_file(tmp_path, "prod", 3)
    _copy(tmp_path)
    with pytest.raises(CliError) as raised:
        check_migrated(tmp_path)
    message = str(raised.value)
    assert (
        "1. Set `schema_version: 4` in socialagent.dev.yaml, socialagent.prod.yaml"
        in message
    )
    assert "2. Remove socialagent_runtime/" in message
    assert message.index("schema_version: 4") < message.index("Remove")


def test_a_project_halfway_through_names_only_what_is_left(tmp_path):
    _env_file(tmp_path, "dev", 4)
    _env_file(tmp_path, "prod", 3)
    _copy(tmp_path)
    found = find_unmigrated(tmp_path)
    assert found is not None
    assert found.v3_files == ("socialagent.prod.yaml",)
    assert found.copies == ("socialagent_runtime/",)


def test_a_copy_left_after_setting_v4_is_refused(tmp_path):
    _env_file(tmp_path, "dev", 4)
    _copy(tmp_path)
    with pytest.raises(CliError, match=r"1\. Remove socialagent_runtime/"):
        check_migrated(tmp_path)


def test_a_v3_file_without_a_copy_is_refused(tmp_path):
    """An older CLI's `config init --env` writes a v3 file into a migrated
    project; deploying it would ship no runtime from that CLI."""
    _env_file(tmp_path, "dev", 4)
    _env_file(tmp_path, "prod", 3)
    with pytest.raises(
        CliError, match=r"1\. Set `schema_version: 4` in socialagent\.prod\.yaml"
    ):
        check_migrated(tmp_path)


def _env_file_with_source(project: Path, env: str, version: int, source: str) -> None:
    (project / f"socialagent.{env}.yaml").write_text(
        f"schema_version: {version}\nproject: my-bot\nenvironment: {env}\n"
        f"region: us-east-1\nagent:\n  source_dir: {source}\n",
        encoding="utf-8",
    )


def test_a_copy_in_the_agent_source_dir_counts(tmp_path):
    _env_file_with_source(tmp_path, "dev", 4, "agent")
    _copy(tmp_path / "agent")
    found = find_unmigrated(tmp_path)
    assert found is not None
    assert found.copies == ("agent/socialagent_runtime/",)


def test_every_files_source_dir_is_checked_whatever_env_a_command_uses(tmp_path):
    """The refusal is project-wide: a copy under prod's source_dir counts even
    when dev names another one."""
    _env_file_with_source(tmp_path, "dev", 4, "a")
    _env_file_with_source(tmp_path, "prod", 4, "b")
    _copy(tmp_path / "b")
    found = find_unmigrated(tmp_path)
    assert found is not None
    assert found.copies == ("b/socialagent_runtime/",)


def test_one_copy_is_named_once_when_source_dir_is_the_project(tmp_path):
    _env_file_with_source(tmp_path, "dev", 3, ".")
    _copy(tmp_path)
    found = find_unmigrated(tmp_path)
    assert found is not None
    assert found.copies == ("socialagent_runtime/",)


def test_a_symlinked_copy_is_named_as_a_link_without_a_trailing_slash(tmp_path):
    """`rm -r socialagent_runtime/` on a symlink follows it and empties the
    target, which may be a SMART checkout; the step names the link."""
    _env_file(tmp_path, "dev", 4)
    _copy(tmp_path / "elsewhere")
    (tmp_path / "socialagent_runtime").symlink_to(
        tmp_path / "elsewhere" / "socialagent_runtime"
    )
    found = find_unmigrated(tmp_path)
    assert found is not None
    assert found.copies == (
        "the symlink socialagent_runtime (not the directory it points to)",
    )
    assert "socialagent_runtime/" not in found.message()


@pytest.mark.parametrize("version", [1, 2, None])
def test_a_pre_v3_file_with_a_copy_moves_the_settings_before_the_copy_goes(
    tmp_path, version
):
    """A v1 or v2 file lacks the stack's settings: setting v4 alone would pass
    deploy's guard on old files and reset them, and dropping the file from the
    list would leave only the copy step, the order the ADR forbids."""
    _env_file(tmp_path, "dev", version)
    _copy(tmp_path)
    message = find_unmigrated(tmp_path).message()
    assert (
        "1. Move the stack's settings into socialagent.dev.yaml "
        "(see docs/configuration.md), then set `schema_version: 4` there"
    ) in message
    assert "2. Remove socialagent_runtime/" in message


def test_steps_for_old_and_v3_files_both_come_before_the_copy(tmp_path):
    _env_file(tmp_path, "dev", 2)
    _env_file(tmp_path, "prod", 3)
    _copy(tmp_path)
    message = find_unmigrated(tmp_path).message()
    assert "1. Move the stack's settings into socialagent.dev.yaml" in message
    assert "2. Set `schema_version: 4` in socialagent.prod.yaml" in message
    assert "3. Remove socialagent_runtime/" in message


def test_a_file_that_is_not_yaml_is_left_to_load(tmp_path):
    (tmp_path / "socialagent.dev.yaml").write_text("schema_version: [3\n")
    _env_file(tmp_path, "prod", 4)
    assert find_unmigrated(tmp_path) is None


def test_a_file_that_is_not_utf8_is_left_to_load(tmp_path):
    (tmp_path / "socialagent.dev.yaml").write_bytes(
        b"schema_version: 3\nproject: \xff\n"
    )
    _env_file(tmp_path, "prod", 4)
    assert find_unmigrated(tmp_path) is None


def test_a_v3_file_without_a_copy_is_not_said_to_use_the_vendored_runtime(tmp_path):
    _env_file(tmp_path, "dev", 3)
    message = find_unmigrated(tmp_path).message()
    assert "vendored" not in message
    assert "has not finished the move" in message


def test_other_yaml_files_are_ignored(tmp_path):
    _env_file(tmp_path, "dev", 4)
    (tmp_path / "templates.yaml").write_text("schema_version: 3\n")
    assert find_unmigrated(tmp_path) is None


# `runtime status` and `runtime update` for one release after the cut. They
# replace today's commands in the same commit that wires check_migrated in.


@pytest.mark.parametrize("command", ["status", "update"])
def test_the_runtime_stub_prints_the_steps_and_fails_until_migrated(
    tmp_path, capsys, command
):
    _env_file(tmp_path, "dev", 3)
    _copy(tmp_path)
    assert runtime_command_stub(command, tmp_path) == 1
    out = capsys.readouterr().out
    assert f"`socialagent runtime {command}` goes away in the next release" in out
    assert "1. Set `schema_version: 4` in socialagent.dev.yaml" in out
    assert "2. Remove socialagent_runtime/" in out


@pytest.mark.parametrize("command", ["status", "update"])
def test_the_runtime_stub_says_a_migrated_project_is_done(tmp_path, capsys, command):
    _env_file(tmp_path, "dev", 4)
    assert runtime_command_stub(command, tmp_path) == 0
    assert "This project is migrated." in capsys.readouterr().out


def test_the_runtime_stub_finds_a_copy_in_the_configured_source_dir(tmp_path, capsys):
    _env_file_with_source(tmp_path, "dev", 4, "other")
    _env_file_with_source(tmp_path, "prod", 4, "agent")
    _copy(tmp_path / "agent")
    assert runtime_command_stub("status", tmp_path) == 1
    assert "Remove agent/socialagent_runtime/" in capsys.readouterr().out


def test_the_runtime_stub_reads_a_file_that_does_not_load(tmp_path, capsys):
    """The stub reads versions and source_dir raw, so a file with an unknown
    field still gets the steps rather than a validation error."""
    (tmp_path / "socialagent.dev.yaml").write_text(
        "schema_version: 3\nproject: my-bot\nnot_a_field: 1\n", encoding="utf-8"
    )
    assert runtime_command_stub("update", tmp_path) == 1
    assert "socialagent.dev.yaml" in capsys.readouterr().out

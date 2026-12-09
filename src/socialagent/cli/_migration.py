# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The hard cut of ADR-0013: refuse a project that still holds the runtime.

The deploy supplies the agent runtime, so a project holds no copy of it, and
its ``socialagent.<env>.yaml`` files say so with ``schema_version: 4``. A
project that still has a ``socialagent_runtime/`` copy, or a file below v4,
has not migrated; ``deploy`` and ``dev`` refuse it and name the steps that
migrate it. The check is project-wide, whatever ``--env`` names: it reads
every ``socialagent.*.yaml`` and looks for a copy at the project root and in
each file's ``agent.source_dir``.

The order of the steps matters: with v4 set before the copy goes, every state
in between is refused, by a CLI from before ADR-0013 (it does not read v4) or
by this one (it refuses the copy). Removing the copy first would leave a v3
project with no copy, which an older CLI deploys without a runtime. A v1 or v2
file also lacks the stack's settings, so its step moves them into the file
before it sets v4: setting v4 alone would pass ``deploy``'s guard on old files
and reset those settings to Terraform's defaults.

Files are read raw, never through ``load()``: these checks also run on
projects whose files do not load. A file that is not valid YAML is skipped
here and reported by ``load()`` for the environment a command uses; one
unreadable file of another environment goes unlisted.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from socialagent.cli import _schema
from socialagent.cli._errors import CliError

RUNTIME_DIR = "socialagent_runtime"


@dataclass(frozen=True)
class Unmigrated:
    """What keeps a project from being migrated.

    ``pre_v3_files`` and ``v3_files`` name ``socialagent.<env>.yaml`` files by
    version; ``copies`` describes each runtime copy relative to the project.
    """

    pre_v3_files: tuple[str, ...]
    v3_files: tuple[str, ...]
    copies: tuple[str, ...]

    def message(self) -> str:
        """The refusal, listing what was found, in the order that migrates it."""
        v4 = f"`schema_version: {_schema.SCHEMA_VERSION}`"
        steps = []
        if self.pre_v3_files:
            steps.append(
                "Move the stack's settings into "
                + ", ".join(self.pre_v3_files)
                + f" (see docs/configuration.md), then set {v4} there"
            )
        if self.v3_files:
            steps.append(f"Set {v4} in " + ", ".join(self.v3_files))
        if self.copies:
            steps.append("Remove " + ", ".join(self.copies))
        numbered = "\n".join(f"  {n}. {step}" for n, step in enumerate(steps, 1))
        return (
            "This project has not finished the move to the runtime the deploy "
            "supplies (ADR-0013). Migrate it in this order:\n"
            f"{numbered}\n"
            "Commit the changes together, then run the command again."
        )


def _read(path: Path) -> dict[str, Any] | None:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    return raw if isinstance(raw, dict) else None


def _version(raw: dict[str, Any]) -> int:
    """The file's ``schema_version`` as written; 1 when absent, as ``load()`` reads it."""
    version = raw.get("schema_version", 1)
    return version if isinstance(version, int) else 1


def _describe_copy(path: Path, project: Path) -> str:
    try:
        shown = path.relative_to(project).as_posix()
    except ValueError:
        shown = path.as_posix()
    if path.is_symlink():
        # `rm -r link/` follows the link and empties its target, which may be
        # a SMART checkout; name the link itself, with no trailing slash.
        return f"the symlink {shown} (not the directory it points to)"
    return f"{shown}/"


def find_unmigrated(project_dir: Path) -> Unmigrated | None:
    """What keeps *project_dir* from being migrated, or ``None`` if nothing."""
    project = project_dir.resolve()
    pre_v3: list[str] = []
    v3: list[str] = []
    candidates = [project / RUNTIME_DIR]
    for path in sorted(project.glob("socialagent.*.yaml")):
        raw = _read(path)
        if raw is None:
            continue
        version = _version(raw)
        if version < _schema.SHAPE_VERSION:
            pre_v3.append(path.name)
        elif version < _schema.SCHEMA_VERSION:
            v3.append(path.name)
        agent = raw.get("agent")
        source = agent.get("source_dir") if isinstance(agent, dict) else None
        if isinstance(source, str) and source:
            candidates.append((project / source).resolve() / RUNTIME_DIR)
    copies = tuple(
        _describe_copy(path, project)
        for path in dict.fromkeys(candidates)
        if path.is_dir() or path.is_symlink()
    )
    found = Unmigrated(tuple(pre_v3), tuple(v3), copies)
    return found if found.pre_v3_files or found.v3_files or found.copies else None


def check_migrated(project_dir: Path) -> None:
    """Raise :class:`CliError` naming the steps if the project is not migrated."""
    found = find_unmigrated(project_dir)
    if found is not None:
        raise CliError(found.message())


def runtime_command_stub(command: str, project_dir: Path) -> int:
    """What ``socialagent runtime <command>`` prints for one release after the cut.

    Both commands managed the project's copy, which no longer exists. They
    print the steps that migrate the project, or that it is migrated, and
    return the exit code: 1 while the project is not migrated, 0 once it is.
    The caller passes ``project_root()``, which refuses outside a project, so
    an empty directory never reads as migrated.
    """
    print(
        f"`socialagent runtime {command}` goes away in the next release: the "
        "deploy supplies the agent runtime, so a project holds no copy to "
        "check or update (ADR-0013)."
    )
    found = find_unmigrated(project_dir)
    if found is None:
        print("This project is migrated.")
        return 0
    print(found.message())
    return 1

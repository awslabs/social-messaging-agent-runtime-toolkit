# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The hard cut of ADR-0013: refuse a project that still holds the runtime.

The deploy supplies the agent runtime, so a project holds no copy of it, and
its ``socialagent.<env>.yaml`` files say so with ``schema_version: 4``. A
project that still has a ``socialagent_runtime/`` copy, or a v3 file, has not
migrated; ``deploy`` and ``dev`` refuse it and name the two steps that
migrate it. The order matters: with v4 set before the copy goes, every state
in between is refused, by a CLI from before ADR-0013 (it does not read v4) or
by this one (it refuses the copy). Removing the copy first would leave a v3
project with no copy, which an older CLI deploys without a runtime.

A v1 or v2 file is left to ``deploy``'s own refusal, which asks for the
stack's settings to be moved into the file first.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from socialagent.cli import _schema
from socialagent.cli._errors import CliError
from socialagent.cli.config_file import file_schema_version

RUNTIME_DIR = "socialagent_runtime"


@dataclass(frozen=True)
class Unmigrated:
    """What keeps a project from being migrated.

    ``old_files`` names the v3 ``socialagent.<env>.yaml`` files; ``copies``
    gives each runtime copy relative to the project, with a trailing slash.
    """

    old_files: tuple[str, ...]
    copies: tuple[str, ...]

    def message(self) -> str:
        """The refusal, listing what was found, in the order that migrates it."""
        steps = []
        if self.old_files:
            steps.append(
                f"Set `schema_version: {_schema.SCHEMA_VERSION}` in "
                + ", ".join(self.old_files)
            )
        if self.copies:
            steps.append("Remove " + ", ".join(self.copies))
        numbered = "\n".join(f"  {n}. {step}" for n, step in enumerate(steps, 1))
        return (
            "This project still uses the vendored agent runtime; the deploy now "
            "supplies it (ADR-0013). Migrate the project in this order:\n"
            f"{numbered}\n"
            "Commit the changes together, then run the command again."
        )


def _old_files(project_dir: Path) -> tuple[str, ...]:
    found = []
    for path in sorted(project_dir.glob("socialagent.*.yaml")):
        try:
            version = file_schema_version(path)
        except (OSError, yaml.YAMLError):
            # Loading the file reports it; this check only reads versions.
            continue
        if _schema.SHAPE_VERSION <= version < _schema.SCHEMA_VERSION:
            found.append(path.name)
    return tuple(found)


def _copies(project_dir: Path, source_dir: str | None) -> tuple[str, ...]:
    project = project_dir.resolve()
    candidates = [project / RUNTIME_DIR]
    if source_dir:
        candidates.append((project / source_dir).resolve() / RUNTIME_DIR)
    found = []
    for path in dict.fromkeys(candidates):
        if path.is_dir() or path.is_symlink():
            try:
                shown = path.relative_to(project).as_posix()
            except ValueError:
                shown = path.as_posix()
            found.append(f"{shown}/")
    return tuple(found)


def find_unmigrated(
    project_dir: Path, source_dir: str | None = None
) -> Unmigrated | None:
    """What keeps *project_dir* from being migrated, or ``None`` if nothing.

    *source_dir* is the config's ``agent.source_dir``; a copy there counts as
    much as one at the project root.
    """
    found = Unmigrated(_old_files(project_dir), _copies(project_dir, source_dir))
    return found if found.old_files or found.copies else None


def check_migrated(project_dir: Path, source_dir: str | None = None) -> None:
    """Raise :class:`CliError` naming the two steps if the project is not migrated."""
    found = find_unmigrated(project_dir, source_dir)
    if found is not None:
        raise CliError(found.message())


def _source_dir(project_dir: Path) -> str | None:
    """``agent.source_dir`` from the project's first file that sets it.

    Every environment builds the same agent, so any file names it. Read raw,
    since these stubs run on projects whose files may not load.
    """
    for path in sorted(project_dir.glob("socialagent.*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        agent = raw.get("agent") if isinstance(raw, dict) else None
        source = agent.get("source_dir") if isinstance(agent, dict) else None
        if isinstance(source, str) and source:
            return source
    return None


def runtime_command_stub(command: str, project_dir: Path) -> int:
    """What ``socialagent runtime <command>`` prints for one release after the cut.

    Both commands managed the project's copy, which no longer exists. They
    print the steps that migrate the project, or that it is migrated, and
    return the exit code: 1 while the project is not migrated, 0 once it is.
    """
    print(
        f"`socialagent runtime {command}` goes away in the next release: the "
        "deploy supplies the agent runtime, so a project holds no copy to "
        "check or update (ADR-0013)."
    )
    found = find_unmigrated(project_dir, _source_dir(project_dir))
    if found is None:
        print("This project is migrated.")
        return 0
    print(found.message())
    return 1

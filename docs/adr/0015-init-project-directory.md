---
id: ADR-0015
title: "Choose the init destination from the working directory"
status: Proposed
date: 2026-11-29
deciders: SMART maintainers
supersedes: []
superseded_by: null
tags: [cli, scaffolding]
---

# ADR-0015: Choose the init destination from the working directory

| Status | Date | Deciders |
|---|---|---|
| Proposed | 2026-11-29 | SMART maintainers |

## Context

Someone installing the CLI from a wheel can start a project without a toolkit checkout. Toolkit contributors also use the CLI to try blueprints while working inside the source tree. The checkout has a git-ignored `projects/` directory for those generated projects.

## Decision

Keep the current destination rule for `socialagent init <name>`. From outside the checkout, create `./<name>`. From anywhere inside the checkout, create `projects/<name>` under its root. Should this existing behavior become the documented CLI contract?

## Alternatives considered

- Always create the project under the current directory. Running the command from a blueprint or SDK directory would then place generated files alongside toolkit source.
- Always create a `projects/` directory. A wheel user starting a standalone repository would get an extra directory level even when already in the intended parent directory.

## Consequences

The same command can produce different relative paths depending on where it runs. To create a standalone project while developing SMART, change to a directory outside the checkout first. The current detector walks upward looking for `src/socialagent/`, so an unrelated tree with that layout also selects checkout mode.

This decision leaves the quick starts in `README.md` and `docs/getting-started.md` unchanged. Both continue to lead with the checkout workflow.

## Open questions

- Should checkout recognition continue to use the source directory alone, or should a future change require another toolkit-specific marker?

## Enforced by

- `src/socialagent/cli/init.py` finds the checkout root and chooses the parent directory.
- `tests/test_cli_init.py::test_init_creates_standalone_project_directory` checks the standalone path.
- `tests/test_cli_init.py::test_init_from_checkout_subdirectory_uses_root_projects` checks the checkout path from a nested directory.
- `tests/test_cli_e2e.py::test_init_inside_checkout_targets_projects_and_writes_no_tfvars` verifies the checkout destination end to end.

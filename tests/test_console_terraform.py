# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The admin console's Terraform reads its backend from ``backend_dir``.

``socialagent console deploy`` runs a copy of the console's Terraform that the
CLI ships, and points ``backend_dir`` at the backend source beside that copy.
A path to the backend that does not go through the variable would build the
Lambda from whatever sits at ``../backend`` instead, or fail where nothing
does. The triggers are also planned with a given ``backend_dir`` by
``socialagent-admin-console/infra-terraform/tftest/backend_dir.tftest.hcl``;
the build commands run only in an apply, and the default only resolves from
the root, so those two are read from the source here.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CONSOLE_TF = REPO_ROOT / "socialagent-admin-console" / "infra-terraform"
API_TF = CONSOLE_TF / "modules" / "api" / "main.tf"

_DEFAULT = "${path.root}/../backend"


def _block(text: str, header: str) -> str:
    start = text.index(header)
    end = re.compile(r"^\}", re.M).search(text, start)
    assert end, f"{header} is not closed"
    return text[start : end.end()]


def test_the_api_module_reads_the_backend_only_through_backend_dir():
    text = API_TF.read_text()
    assert re.search(
        r'^\s*backend_dir\s*=\s*coalesce\(var\.backend_dir,\s*"\$\{path\.root\}/\.\./backend"\)',
        text,
        re.M,
    ), "local.backend_dir must default to the backend/ beside the root"
    assert text.count(_DEFAULT) == 1, (
        f"modules/api/main.tf names {_DEFAULT} outside local.backend_dir"
    )
    variable = _block(text, 'variable "backend_dir"')
    assert re.search(r"^\s*default\s*=\s*null\s*$", variable, re.M)


def test_the_build_copies_every_backend_tree_from_backend_dir():
    deps = _block(API_TF.read_text(), 'resource "null_resource" "backend_deps"')
    for source in ("requirements.txt", "handler.py", "shared", "routes"):
        assert f'"${{local.backend_dir}}/{source}"' in deps, source
        assert f'filemd5("${{local.backend_dir}}/{source}' in deps or (
            f'fileset("${{local.backend_dir}}/{source}"' in deps
        ), f"no trigger hashes {source}"


def test_the_root_passes_backend_dir_and_keeps_build_dir():
    variables = (CONSOLE_TF / "variables.tf").read_text()
    backend = _block(variables, 'variable "backend_dir"')
    assert re.search(r"^\s*default\s*=\s*null\s*$", backend, re.M)
    build = _block(variables, 'variable "build_dir"')
    assert re.search(r'^\s*default\s*=\s*"\.\./dist"\s*$', build, re.M)
    api = _block((CONSOLE_TF / "main.tf").read_text(), 'module "api"')
    assert re.search(r"^\s*backend_dir\s*=\s*var\.backend_dir\s*$", api, re.M)

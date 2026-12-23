# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Importing ``socialagent_runtime`` needs no AWS library and no agent config.

The modules that call AWS (``notify``, ``state``, ``scheduler``, ``attachments``)
load on first use, so a project's own tests, or any process with the package on
its path, can import the package and ``messages`` without ``boto3``,
``bedrock-agentcore`` or ``NOTIFICATION_LAMBDA_ARN``. The log and span masking
still install on import. Each case runs in a fresh interpreter, because this
suite's conftest mocks ``bedrock_agentcore`` and imports the package.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

_PKG_DIR = Path(__file__).parent.parent / "packages" / "socialagent-runtime"

# Refuses the AWS libraries, so an import of any of them fails as it would in
# an environment that does not have them installed.
_PRELUDE = textwrap.dedent(
    f"""
    import importlib.abc, importlib.util, logging, sys

    class _NoAws(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in {{"boto3", "botocore", "bedrock_agentcore"}}:
                raise ImportError(f"{{name}} is not installed here")
            return None

    sys.meta_path.insert(0, _NoAws())
    spec = importlib.util.spec_from_file_location(
        "socialagent_runtime",
        {str(_PKG_DIR / "__init__.py")!r},
        submodule_search_locations=[{str(_PKG_DIR)!r}],
    )
    runtime = importlib.util.module_from_spec(spec)
    sys.modules["socialagent_runtime"] = runtime
    spec.loader.exec_module(runtime)
    """
)


def _run(body: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "NOTIFICATION_LAMBDA_ARN"}
    return subprocess.run(
        [sys.executable, "-I", "-c", _PRELUDE + textwrap.dedent(body)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_messages_imports_without_aws_libraries_or_config() -> None:
    result = _run(
        """
        from socialagent_runtime import messages
        assert messages.text("hola")["type"] == "text"
        loaded = {m.split(".")[0] for m in sys.modules}
        assert not loaded & {"boto3", "botocore", "bedrock_agentcore"}, loaded
        assert "socialagent_runtime.notify" not in sys.modules
        assert "socialagent_runtime.config" not in sys.modules
        """
    )
    assert result.returncode == 0, result.stderr


def test_importing_the_package_installs_log_masking() -> None:
    result = _run(
        """
        from socialagent_runtime import messages  # noqa: F401
        record = logging.getLogRecordFactory()(
            "x", logging.INFO, "x.py", 1, "order for %s", ("+525555550100",), None
        )
        assert record.getMessage() == "order for +...0100", record.getMessage()
        """
    )
    assert result.returncode == 0, result.stderr


def test_importing_the_package_installs_span_masking() -> None:
    result = _run(
        """
        from opentelemetry.sdk.trace import Span
        from socialagent_runtime import messages  # noqa: F401
        assert getattr(Span.record_exception, "_socialagent_masks_phone_numbers", False)
        """
    )
    assert result.returncode == 0, result.stderr


def test_submodules_stay_reachable_as_package_attributes() -> None:
    result = _run(
        """
        import os
        os.environ["NOTIFICATION_LAMBDA_ARN"] = "__socialagent_dev__"
        sys.meta_path.pop(0)  # this case has the AWS libraries
        for name in ("config", "notify", "state", "scheduler", "attachments"):
            module = getattr(runtime, name)
            assert module is sys.modules[f"socialagent_runtime.{name}"], name
        assert runtime.record_turn is runtime.notify.record_turn
        """
    )
    assert result.returncode == 0, result.stderr


def test_aws_backed_names_still_load_on_first_use() -> None:
    result = _run(
        """
        try:
            runtime.socialagent_notify_context
        except ImportError as exc:
            assert "is not installed here" in str(exc), exc
        else:
            raise AssertionError("notify loaded without boto3")
        """
    )
    assert result.returncode == 0, result.stderr

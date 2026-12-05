# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A restart never removes a Lambda's environment variables.

``UpdateFunctionConfiguration`` replaces the whole environment, so a restart that
could not read the variables must write nothing instead of the timestamp alone.
"""

import json
from unittest.mock import MagicMock

import pytest

REGISTRY = {"outputs": {"webhook_lambda": "dev-bot-webhook"}}


@pytest.fixture
def ops(monkeypatch):
    from routes import ops

    lam = MagicMock()
    monkeypatch.setattr(ops, "lambda_client", lam)
    monkeypatch.setattr(ops, "_get_registry", lambda _id: REGISTRY)
    return ops, lam


def test_restart_keeps_the_existing_variables(ops):
    module, lam = ops
    lam.get_function_configuration.return_value = {"Environment": {"Variables": {"A": "1"}}}

    resp = module.handle_restart_lambda({"id": "bot-dev", "lambda_name": "webhook"}, {})

    assert resp["statusCode"] == 200
    sent = lam.update_function_configuration.call_args.kwargs["Environment"]["Variables"]
    assert sent["A"] == "1"
    assert "RESTART_TIMESTAMP" in sent


def test_restart_refuses_when_lambda_cannot_return_the_variables(ops):
    module, lam = ops
    lam.get_function_configuration.return_value = {
        "Environment": {"Error": {"ErrorCode": "AccessDeniedException", "Message": "kms:Decrypt"}}
    }

    resp = module.handle_restart_lambda({"id": "bot-dev", "lambda_name": "webhook"}, {})

    assert resp["statusCode"] == 500
    assert json.loads(resp["body"])["error"].startswith("Restart failed")
    lam.update_function_configuration.assert_not_called()


def test_nuclear_reset_skips_a_lambda_whose_variables_cannot_be_read(ops, monkeypatch):
    module, lam = ops
    monkeypatch.setattr(module, "_lambda_suffixes", lambda _config: ["webhook"])
    lam.get_function_configuration.return_value = {"Environment": {"Error": {"ErrorCode": "x"}}}

    resp = module.handle_nuclear_reset({"id": "bot-dev"}, {})

    assert json.loads(resp["body"])["lambdas_restarted"] == []
    lam.update_function_configuration.assert_not_called()

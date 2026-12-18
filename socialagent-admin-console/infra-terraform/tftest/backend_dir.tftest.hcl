# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Plans the api module on its own with mocked providers: no credentials, no
# state, nothing built. `make tf-validate` runs it with
# `terraform test -test-directory=tftest`, outside the default tests/ directory
# for the reason infra-terraform/tftest/ gives (override_during and newer
# syntax would raise the deploy minimum in versions.tf).
#
# `socialagent console deploy` runs a copy of this Terraform whose backend/ is
# not beside the root, and points backend_dir at it. The Lambda zip is rebuilt
# only when a trigger changes, so the triggers must hash the files backend_dir
# names: hashing another tree would leave a changed backend undeployed. A plan
# runs no provisioner, so the copy commands are pinned by
# tests/test_console_terraform.py instead, as is the default (the backend/
# beside the root), which a module run cannot show: its path.root is the module.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }
  mock_data "aws_region" {
    defaults = {
      name = "us-east-1"
    }
  }
}
mock_provider "archive" {}
mock_provider "null" {}

variables {
  project_name                = "backend-dir-test"
  environment                 = "dev"
  cognito_user_pool_arn       = "arn:aws:cognito-idp:us-east-1:123456789012:userpool/us-east-1_EXAMPLE"
  cognito_user_pool_client_id = "exampleclientid"
  tags                        = {}
}

run "triggers_hash_the_backend_dir_given" {
  command = plan

  module {
    source = "./modules/api"
  }

  variables {
    backend_dir = "tftest/fixtures/backend"
  }

  assert {
    condition = null_resource.backend_deps.triggers == tomap({
      handler_hash      = filemd5("tftest/fixtures/backend/handler.py")
      requirements_hash = filemd5("tftest/fixtures/backend/requirements.txt")
      shared_hash       = sha256(filemd5("tftest/fixtures/backend/shared/__init__.py"))
      routes_hash       = sha256(filemd5("tftest/fixtures/backend/routes/__init__.py"))
    })
    error_message = "The backend Lambda's triggers must hash the backend_dir given, or a changed backend there is never rebuilt."
  }

  assert {
    condition     = null_resource.backend_deps.triggers.handler_hash != filemd5("../backend/handler.py")
    error_message = "The fixture handler must differ from backend/handler.py, or this run cannot tell the two trees apart."
  }
}

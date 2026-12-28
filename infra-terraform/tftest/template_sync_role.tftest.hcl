# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Plans modules/templates alone and checks the template sync role as rendered
# JSON: it lists and creates templates on the stack's WABA
# only, reads the WABA of the stack's number only, and grants nothing the
# build does not call. The CodeBuild trigger reruns when the policy changes,
# so the apply that changes a grant runs the sync under it. Expected values
# are literal on purpose: a test that read them from the policy would pass
# any grant added to it. The last two runs plan the root: with template sync
# on and a waba_id, and with a malformed waba_id.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }
  mock_data "aws_region" {
    defaults = {
      id   = "us-east-1"
      name = "us-east-1"
    }
  }
  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }
}
mock_provider "archive" {}
mock_provider "null" {}
mock_provider "random" {}

# A mocked plan leaves the bucket id and the log group ARN unknown, and the
# template sync policy names both, so without these it cannot be compared.
override_resource {
  target          = aws_s3_bucket.template_source
  override_during = plan
  values = {
    id  = "dev-acme-template-source"
    arn = "arn:aws:s3:::dev-acme-template-source"
  }
}

override_resource {
  target          = aws_cloudwatch_log_group.template_sync
  override_during = plan
  values = {
    arn = "arn:aws:logs:us-east-1:123456789012:log-group:/aws/codebuild/dev-acme-template-sync"
  }
}

variables {
  project_name    = "acme"
  environment     = "dev"
  templates_path  = "../blueprints/personal-assistant/templates.yaml"
  phone_number_id = "phone-number-id-0123456789abcdef"
  waba_id         = "waba-0123456789abcdef"

  # modules/templates inputs, for the module runs
  socialagent_sdk_dir        = "../src/socialagent"
  socialagent_pyproject_path = "../pyproject.toml"

  # stack root inputs, for the root run
  agent_source_dir = "../blueprints/personal-assistant"
  handlers_dir     = "../blueprints/personal-assistant/handlers"
  guardrail        = "none"
}

run "template_role_waba_pinned" {
  command = plan
  module {
    source = "./modules/templates"
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.template_sync.policy).Statement : s
      if s.Sid == "EUMTemplateManage"
      ])) == jsonencode({
      Sid      = "EUMTemplateManage"
      Effect   = "Allow"
      Action   = ["social-messaging:ListWhatsAppMessageTemplates", "social-messaging:CreateWhatsAppMessageTemplate"]
      Resource = "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef"
    })
    error_message = "With waba_id set, the template sync role may list and create templates on that WABA only, and nothing else on it."
  }
}

run "template_sync_reruns_on_policy_change" {
  command = plan
  module {
    source = "./modules/templates"
  }

  assert {
    condition     = null_resource.trigger_template_sync.triggers["policy_hash"] == sha256(aws_iam_role_policy.template_sync.policy)
    error_message = "The template sync reruns when the role's policy changes, so the apply that changes a grant runs the sync under it."
  }
}

run "template_role_waba_arn_form" {
  command = plan
  module {
    source = "./modules/templates"
  }

  variables {
    waba_id = "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef"
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.template_sync.policy).Statement : s.Resource
      if s.Sid == "EUMTemplateManage"
    ] == ["arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef"]
    error_message = "A WABA ARN names the same WABA as its waba-<id> id."
  }
}

run "template_role_waba_empty" {
  command = plan
  module {
    source = "./modules/templates"
  }

  variables {
    waba_id = ""
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.template_sync.policy).Statement : s.Resource
      if s.Sid == "EUMTemplateManage"
    ] == ["arn:aws:social-messaging:us-east-1:123456789012:waba/*"]
    error_message = "With waba_id empty, the template sync role manages templates on the WABAs of this account in this Region, never on every resource."
  }
}

run "template_role_phone_pinned" {
  command = plan
  module {
    source = "./modules/templates"
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.template_sync.policy).Statement : s
      if s.Sid == "EUMPhoneNumberLookup"
      ])) == jsonencode({
      Sid      = "EUMPhoneNumberLookup"
      Effect   = "Allow"
      Action   = ["social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber"]
      Resource = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
    })
    error_message = "The template sync role reads the WABA of the stack's number only, given as a phone-number-id-<id> id."
  }
}

run "template_role_phone_pinned_arn_form" {
  command = plan
  module {
    source = "./modules/templates"
  }

  variables {
    phone_number_id = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.template_sync.policy).Statement : s.Resource
      if s.Sid == "EUMPhoneNumberLookup"
    ] == ["arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"]
    error_message = "The template sync role reads the WABA of the stack's number only, given as its ARN."
  }
}

run "template_role_no_unused_actions" {
  command = plan
  module {
    source = "./modules/templates"
  }

  variables {
    waba_id = ""
  }

  assert {
    condition = length([
      for s in jsondecode(aws_iam_role_policy.template_sync.policy).Statement : s
      if contains(flatten([s.Action]), "social-messaging:ListLinkedWhatsAppBusinessAccounts")
    ]) == 0
    error_message = "The template sync makes no ListLinkedWhatsAppBusinessAccounts call, so its role does not grant it."
  }

  assert {
    condition = length([
      for s in jsondecode(aws_iam_role_policy.template_sync.policy).Statement : s
      if contains(flatten([s.Resource]), "*")
    ]) == 0
    error_message = "Every template sync statement names its resources."
  }
}

run "root_plans_with_template_sync" {
  command = plan

  assert {
    condition     = length(module.templates) == 1
    error_message = "The root plans module.templates with templates_path, phone_number_id and waba_id set."
  }
}

run "waba_id_malformed" {
  command = plan

  variables {
    waba_id = "0123456789abcdef"
  }

  expect_failures = [var.waba_id]
}

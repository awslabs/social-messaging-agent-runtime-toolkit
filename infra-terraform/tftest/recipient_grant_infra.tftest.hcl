# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Plans the stack root with mocked providers, as
# audit_trails_bucket_policy.tftest.hcl does, and checks how the recipient
# grant is wired: the symmetric key and its policy, the notification Lambda's
# runtime alias, the environment each Lambda and the runtime get, and the one
# KMS action each role may take on the key. The webhook and the scheduler Lambda
# (on the event handler role) mint grants, the notification Lambda verifies
# them, and the runtime only carries them. The lists below are literal on
# purpose.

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

# A mocked plan leaves these ARNs unknown, and a policy or an environment that
# names an unknown value cannot be compared.
override_resource {
  target          = aws_kms_key.recipient_grant
  override_during = plan
  values = {
    arn = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
  }
}

override_resource {
  target          = aws_s3_bucket.audit_trails
  override_during = plan
  values = {
    id  = "grant-test-audit-trails"
    arn = "arn:aws:s3:::grant-test-audit-trails"
  }
}

override_resource {
  target          = aws_s3_bucket.conversation_logs
  override_during = plan
  values = {
    id  = "grant-test-conversation-logs"
    arn = "arn:aws:s3:::grant-test-conversation-logs"
  }
}

override_resource {
  target          = module.iam.aws_iam_role.scheduler
  override_during = plan
  values = {
    arn = "arn:aws:iam::123456789012:role/dev-grant-test-scheduler"
  }
}

override_resource {
  target          = module.lambdas.aws_lambda_function.notification
  override_during = plan
  values = {
    arn = "arn:aws:lambda:us-east-1:123456789012:function:dev-grant-test-notification"
  }
}

# The key policy names these roles by ARN.
override_resource {
  target          = module.iam.aws_iam_role.lambda_execution
  override_during = plan
  values = {
    arn = "arn:aws:iam::123456789012:role/dev-grant-test-lambda"
  }
}

override_resource {
  target          = module.iam.aws_iam_role.event_handler
  override_during = plan
  values = {
    arn = "arn:aws:iam::123456789012:role/dev-grant-test-event-handler"
  }
}

override_resource {
  target          = module.iam.aws_iam_role.notification_service
  override_during = plan
  values = {
    arn = "arn:aws:iam::123456789012:role/dev-grant-test-notification"
  }
}

override_module {
  target          = module.memory
  override_during = plan
  outputs = {
    memory_id   = "grant_test_memory-abc123"
    memory_arn  = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/grant_test_memory-abc123"
    memory_name = "grant_test_memory"
  }
}

override_module {
  target          = module.state
  override_during = plan
  outputs = {
    table_name = "dev-grant-test-state"
    table_arn  = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-grant-test-state"
  }
}

variables {
  project_name            = "grant-test"
  environment             = "dev"
  agent_source_dir        = "../blueprints/minimal"
  handlers_dir            = "../blueprints/minimal/handlers"
  guardrail               = "none"
  enable_scheduler_lambda = true
  enable_state_table      = true
}

run "grant_key" {
  command = plan

  assert {
    condition = [
      aws_kms_key.recipient_grant.customer_master_key_spec,
      aws_kms_key.recipient_grant.key_usage,
      tostring(aws_kms_key.recipient_grant.enable_key_rotation),
      tostring(aws_kms_key.recipient_grant.deletion_window_in_days),
    ] == ["SYMMETRIC_DEFAULT", "ENCRYPT_DECRYPT", "true", "30"]
    error_message = "The grant key is a symmetric key for Encrypt and Decrypt, rotated automatically, deleted no sooner than 30 days after it is scheduled."
  }

  assert {
    condition     = aws_kms_key.recipient_grant.tags["socialagent:purpose"] == "recipient-grant"
    error_message = "The grant key is tagged with what it is for."
  }

  assert {
    condition = jsonencode(jsondecode(aws_kms_key.recipient_grant.policy).Statement) == jsonencode([
      {
        Sid       = "AccountRoot"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::123456789012:root" }
        Action    = "kms:*"
        Resource  = "*"
      },
      {
        Sid       = "DenyGrantMintOutsideStackMinters"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = ["kms:Encrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*"]
        Resource  = "*"
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = [
              "arn:aws:iam::123456789012:role/dev-grant-test-lambda",
              "arn:aws:iam::123456789012:role/dev-grant-test-event-handler",
            ]
          }
        }
      },
      {
        Sid       = "DenyGrantVerifyOutsideNotification"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = ["kms:Decrypt"]
        Resource  = "*"
        Condition = {
          ArnNotEquals = {
            "aws:PrincipalArn" = ["arn:aws:iam::123456789012:role/dev-grant-test-notification"]
          }
        }
      },
      {
        Sid       = "DenyKmsGrantCreation"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = ["kms:CreateGrant"]
        Resource  = "*"
      },
    ])
    error_message = "The key policy keeps key management with the account root, allows Encrypt only to the webhook and event handler roles and Decrypt only to the notification role, and lets no principal create a KMS grant."
  }

  assert {
    condition     = output.recipient_grant_key_arn == "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
    error_message = "The key ARN is an output, for scripts/e2e_test.py."
  }
}

run "grant_key_test_minter" {
  command = plan

  variables {
    recipient_grant_test_minter_arns = ["arn:aws:iam::123456789012:role/e2e"]
  }

  assert {
    condition = {
      for s in jsondecode(aws_kms_key.recipient_grant.policy).Statement :
      s.Sid => s.Condition.ArnNotEquals["aws:PrincipalArn"] if s.Effect == "Deny" && can(s.Condition)
      } == {
      DenyGrantMintOutsideStackMinters = [
        "arn:aws:iam::123456789012:role/dev-grant-test-lambda",
        "arn:aws:iam::123456789012:role/dev-grant-test-event-handler",
        "arn:aws:iam::123456789012:role/e2e",
      ]
      DenyGrantVerifyOutsideNotification = ["arn:aws:iam::123456789012:role/dev-grant-test-notification"]
    }
    error_message = "A test minter role is added to the Encrypt allow list only, never to Decrypt."
  }
}

run "grant_key_test_minter_must_be_a_role_arn" {
  command = plan

  variables {
    recipient_grant_test_minter_arns = ["arn:aws:sts::123456789012:assumed-role/e2e/session"]
  }

  expect_failures = [var.recipient_grant_test_minter_arns]
}

run "runtime_alias" {
  command = plan

  assert {
    condition = [
      module.lambdas.notification_runtime_alias.name,
      module.lambdas.notification_runtime_alias.function_name,
      module.lambdas.notification_runtime_alias.function_version,
    ] == ["runtime", "dev-grant-test-notification", "$LATEST"]
    error_message = "The runtime alias points at the notification function's $LATEST, the ARN an invoke of the alias is authorized against and runtime_role_least_privilege checks no runtime Deny matches."
  }

  assert {
    condition     = module.runtime.environment_variables["NOTIFICATION_LAMBDA_ARN"] == "arn:aws:lambda:us-east-1:123456789012:function:dev-grant-test-notification:runtime"
    error_message = "The runtime reaches the notification Lambda through its runtime alias."
  }

  assert {
    condition     = !contains(keys(module.runtime.environment_variables), "SCHEDULER_ROLE_ARN")
    error_message = "The runtime creates no schedules, so it gets no scheduler role."
  }
}

run "lambda_environment" {
  command = plan

  assert {
    condition = [
      module.lambdas.environment_variables.webhook["RECIPIENT_GRANT_KEY_ARN"],
      module.lambdas.environment_variables.notification["RECIPIENT_GRANT_KEY_ARN"],
      module.lambdas.environment_variables.event["RECIPIENT_GRANT_KEY_ARN"],
      module.lambdas.environment_variables.scheduler["RECIPIENT_GRANT_KEY_ARN"],
    ] == [for _ in range(4) : "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"]
    error_message = "The webhook, notification, event and scheduler Lambdas get the grant key."
  }

  assert {
    condition = [
      for name in ["SCHEDULER_PREFIX", "SCHEDULER_LAMBDA_ARN"] :
      module.lambdas.environment_variables.notification[name]
      ] == [
      for name in ["SCHEDULER_PREFIX", "SCHEDULER_LAMBDA_ARN"] :
      module.runtime.environment_variables[name]
    ]
    error_message = "The schedule op creates schedules under the prefix and with the target the runtime lists and cancels them by."
  }

  assert {
    condition = [
      module.lambdas.environment_variables.notification["SCHEDULER_PREFIX"],
      module.lambdas.environment_variables.notification["SCHEDULER_LAMBDA_ARN"],
      module.lambdas.environment_variables.notification["SCHEDULER_ROLE_ARN"],
      ] == [
      "dev-grant-test",
      "arn:aws:lambda:us-east-1:123456789012:function:dev-grant-test-scheduler",
      "arn:aws:iam::123456789012:role/dev-grant-test-scheduler",
    ]
    error_message = "The notification Lambda gets the stack's schedule prefix, the scheduler Lambda as target and the scheduler role."
  }

  assert {
    condition     = !contains(keys(module.lambdas.environment_variables.notification), "SOCIALAGENT_MAX_SCHEDULES_PER_USER")
    error_message = "Without an override the notification Lambda keeps its own default cap."
  }
}

run "schedule_cap_override" {
  command = plan

  variables {
    agent_environment_variables = { SOCIALAGENT_MAX_SCHEDULES_PER_USER = "20" }
  }

  assert {
    condition     = module.lambdas.environment_variables.notification["SOCIALAGENT_MAX_SCHEDULES_PER_USER"] == "20"
    error_message = "The cap the agent applies is the one the schedule op applies."
  }
}

run "kms_grants" {
  command = plan
  module {
    source = "./modules/iam"
  }

  variables {
    memory_arn              = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/grant_test_memory-abc123"
    state_table_arn         = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-grant-test-state"
    media_bucket_arn        = "arn:aws:s3:::grant-test-conversation-logs"
    recipient_grant_key_arn = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"

    runtime_session_key_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-grant-test-runtime-session-key-AbCdEf"  # pragma: allowlist secret
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-grant-test-scheduler"
    }
  }

  assert {
    condition = jsonencode({
      for name, policy in {
        webhook          = aws_iam_role_policy.lambda_custom.policy
        event_handler    = aws_iam_role_policy.event_handler.policy
        notification     = aws_iam_role_policy.notification_service.policy
        runtime_platform = aws_iam_role_policy.agentcore_platform.policy
        runtime_custom   = aws_iam_role_policy.agentcore_custom.policy
        } : name => [
        for s in jsondecode(policy).Statement : s
        if anytrue([for a in flatten([lookup(s, "Action", [])]) : startswith(a, "kms:")])
      ]
      }) == jsonencode({
      event_handler = [{
        Sid       = "RecipientGrantMint"
        Effect    = "Allow"
        Action    = ["kms:Encrypt"]
        Resource  = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
        Condition = { StringEquals = { "kms:EncryptionContext:socialagent:purpose" = "recipient-grant" } }
      }]
      notification = [{
        Sid       = "RecipientGrantVerify"
        Effect    = "Allow"
        Action    = ["kms:Decrypt"]
        Resource  = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
        Condition = { StringEquals = { "kms:EncryptionContext:socialagent:purpose" = "recipient-grant" } }
      }]
      runtime_custom = []
      runtime_platform = [{
        Sid      = "DenyRecipientGrantKey"
        Effect   = "Deny"
        Action   = ["kms:*"]
        Resource = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
      }]
      webhook = [{
        Sid       = "RecipientGrantMint"
        Effect    = "Allow"
        Action    = ["kms:Encrypt"]
        Resource  = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
        Condition = { StringEquals = { "kms:EncryptionContext:socialagent:purpose" = "recipient-grant" } }
      }]
    })
    error_message = "The webhook and the event handler role may only encrypt, the notification role may only decrypt, each on the grant key alone and only with the recipient-grant encryption context, and the runtime role may do nothing with it."
  }
}

run "notification_schedule_op_grants" {
  command = plan
  module {
    source = "./modules/iam"
  }

  variables {
    memory_arn              = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/grant_test_memory-abc123"
    state_table_arn         = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-grant-test-state"
    media_bucket_arn        = "arn:aws:s3:::grant-test-conversation-logs"
    recipient_grant_key_arn = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"

    runtime_session_key_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-grant-test-runtime-session-key-AbCdEf"  # pragma: allowlist secret
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-grant-test-scheduler"
    }
  }

  assert {
    condition = jsonencode([
      for s in jsondecode(aws_iam_role_policy.notification_service.policy).Statement : s
      if contains(["SchedulerCreate", "SchedulerList", "PassSchedulerRole", "ScheduleCapLease"], s.Sid)
      ]) == jsonencode([
      {
        Sid      = "SchedulerCreate"
        Effect   = "Allow"
        Action   = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:GetSchedule"]
        Resource = "arn:aws:scheduler:us-east-1:123456789012:schedule/default/dev-grant-test-*"
      },
      {
        Sid      = "SchedulerList"
        Effect   = "Allow"
        Action   = ["scheduler:ListSchedules"]
        Resource = "*"
      },
      {
        Sid       = "PassSchedulerRole"
        Effect    = "Allow"
        Action    = ["iam:PassRole"]
        Resource  = "arn:aws:iam::123456789012:role/dev-grant-test-scheduler"
        Condition = { StringEquals = { "iam:PassedToService" = "scheduler.amazonaws.com" } }
      },
      {
        Sid      = "ScheduleCapLease"
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:DeleteItem"]
        Resource = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-grant-test-state"
        Condition = {
          "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["_schedlock#*"] }
          Null                      = { "dynamodb:LeadingKeys" = "false" }
        }
      },
    ])
    error_message = "The schedule op may create and update the stack's schedules, list schedules, pass the scheduler role to EventBridge Scheduler only, and write and delete the cap lease and nothing else in the state table."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.notification_service.policy).Statement : s
      if s.Sid == "ScheduleFiringRecord"
      ])) == jsonencode({
      Sid      = "ScheduleFiringRecord"
      Effect   = "Allow"
      Action   = ["dynamodb:PutItem"]
      Resource = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-grant-test-state"
      Condition = {
        "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["_schedule#*"] }
      }
    })
    error_message = "The firing record grant stays PutItem only: a DeleteItem there would let a delivered firing run again."
  }
}

run "reserved_environment_key" {
  command = plan

  variables {
    agent_environment_variables = { NOTIFICATION_LAMBDA_ARN = "arn:aws:lambda:us-east-1:123456789012:function:dev-grant-test-notification" }
  }

  expect_failures = [var.agent_environment_variables]
}

run "schedule_cap_must_be_a_positive_integer" {
  command = plan

  variables {
    agent_environment_variables = { SOCIALAGENT_MAX_SCHEDULES_PER_USER = "20 per user" }
  }

  expect_failures = [var.agent_environment_variables]
}

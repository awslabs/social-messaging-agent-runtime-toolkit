# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Plans the stack root with mocked providers, as
# recipient_grant_infra.tftest.hcl does, and checks how the runtime session key
# is wired (#216): the secret Terraform generates it into, the environment that
# names it, and the one Secrets Manager action each role may take. The webhook
# and the scheduler Lambda build runtime session ids
# (socialagent.runtime_session), so only they get the secret's ARN and may read
# it; the scheduler Lambda shares the event handler role with the event Lambda,
# so its grant holds only for calls from the scheduler function. The lists
# below are literal on purpose.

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

# A mocked plan leaves these ARNs unknown, and an environment or a policy that
# names an unknown value cannot be compared.
override_resource {
  target          = aws_secretsmanager_secret.runtime_session_key
  override_during = plan
  values = {
    id  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf"
    arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf"
  }
}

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
    id  = "session-test-audit-trails"
    arn = "arn:aws:s3:::session-test-audit-trails"
  }
}

override_resource {
  target          = aws_s3_bucket.conversation_logs
  override_during = plan
  values = {
    id  = "session-test-conversation-logs"
    arn = "arn:aws:s3:::session-test-conversation-logs"
  }
}

override_resource {
  target          = module.iam.aws_iam_role.scheduler
  override_during = plan
  values = {
    arn = "arn:aws:iam::123456789012:role/dev-session-test-scheduler"
  }
}

override_resource {
  target          = module.lambdas.aws_lambda_function.notification
  override_during = plan
  values = {
    arn = "arn:aws:lambda:us-east-1:123456789012:function:dev-session-test-notification"
  }
}

override_module {
  target          = module.memory
  override_during = plan
  outputs = {
    memory_id   = "session_test_memory-abc123"
    memory_arn  = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/session_test_memory-abc123"
    memory_name = "session_test_memory"
  }
}

override_module {
  target          = module.state
  override_during = plan
  outputs = {
    table_name = "dev-session-test-state"
    table_arn  = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-session-test-state"
  }
}

variables {
  project_name            = "session-test"
  environment             = "dev"
  agent_source_dir        = "../blueprints/minimal"
  handlers_dir            = "../blueprints/minimal/handlers"
  guardrail               = "none"
  enable_scheduler_lambda = true
  enable_state_table      = true
}

run "session_key_secret" {
  command = plan

  assert {
    condition = [
      aws_secretsmanager_secret.runtime_session_key.name,
      tostring(aws_secretsmanager_secret.runtime_session_key.recovery_window_in_days),
    ] == ["dev-session-test-runtime-session-key", "0"]
    error_message = "The runtime session key is the stack's <env>-<project>-runtime-session-key secret, deleted at once on a destroy, so the stack can be created again under the same name."
  }

  assert {
    condition = [
      tostring(random_password.runtime_session_key.length),
      tostring(random_password.runtime_session_key.special),
    ] == ["48", "false"]
    error_message = "The key is 48 letters and digits that Terraform generates, past the 32 characters socialagent.runtime_session requires."
  }

  assert {
    condition     = aws_secretsmanager_secret_version.runtime_session_key.secret_id == "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf"
    error_message = "The generated key is the value of the runtime session key secret."
  }
}

run "session_key_environment" {
  command = plan

  assert {
    condition = [
      module.lambdas.environment_variables.webhook["RUNTIME_SESSION_KEY_SECRET_ARN"],
      module.lambdas.environment_variables.scheduler["RUNTIME_SESSION_KEY_SECRET_ARN"],
    ] == [for _ in range(2) : "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf"]
    error_message = "The webhook and the scheduler Lambda, which build runtime session ids, name the runtime session key secret."
  }

  assert {
    condition = [
      for env in [
        module.lambdas.environment_variables.notification,
        module.lambdas.environment_variables.event,
        module.runtime.environment_variables,
      ] : contains(keys(env), "RUNTIME_SESSION_KEY_SECRET_ARN")
    ] == [false, false, false]
    error_message = "The notification and event Lambdas and the agent runtime build no runtime session id, so they do not name the key's secret."
  }
}

run "session_key_without_scheduler" {
  command = plan

  variables {
    enable_scheduler_lambda = false
  }

  assert {
    condition     = module.lambdas.environment_variables.webhook["RUNTIME_SESSION_KEY_SECRET_ARN"] == "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf"
    error_message = "The webhook names the runtime session key secret whether or not the stack has a scheduler Lambda."
  }

  assert {
    condition     = !contains(keys(module.lambdas.environment_variables), "scheduler")
    error_message = "Without the scheduler Lambda there is no scheduler environment."
  }
}

run "session_key_grants" {
  command = plan
  module {
    source = "./modules/iam"
  }

  variables {
    memory_arn                     = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/session_test_memory-abc123"
    state_table_arn                = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-session-test-state"
    media_bucket_arn               = "arn:aws:s3:::session-test-conversation-logs"
    recipient_grant_key_arn        = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
    runtime_session_key_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf" # pragma: allowlist secret
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-session-test-scheduler"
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
        if anytrue([for a in flatten([lookup(s, "Action", [])]) : startswith(a, "secretsmanager:")])
      ]
      }) == jsonencode({
      event_handler = [{
        Sid      = "RuntimeSessionKey"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf"
        Condition = {
          ArnEquals = { "lambda:SourceFunctionArn" = "arn:aws:lambda:us-east-1:123456789012:function:dev-session-test-scheduler" }
        }
      }]
      notification     = []
      runtime_custom   = []
      runtime_platform = []
      webhook = [{
        Sid      = "RuntimeSessionKey"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-session-test-runtime-session-key-AbCdEf"
      }]
    })
    error_message = "The webhook role and, for the scheduler function's calls only, the event handler role may read the runtime session key and nothing else in Secrets Manager; the notification and runtime roles get no Secrets Manager action."
  }
}

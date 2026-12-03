# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Plans modules/iam alone with mocked providers and checks the AgentCore
# Runtime role's two policies as rendered JSON, so a concat, a variable or a
# for expression cannot hide a wider grant from a text match. Agent code and
# anything it imports run as this role, so each run pins one boundary of it.
# The lists below are literal on purpose: a test that read them from the
# policy would pass any grant added to it.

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
}

variables {
  project_name       = "acme"
  environment        = "dev"
  memory_arn         = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/acme_memory-abc123"
  enable_state_table = true
  state_table_arn    = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-acme-state"
  media_bucket_arn   = "arn:aws:s3:::dev-acme-media"

  recipient_grant_key_arn        = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
  runtime_session_key_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-acme-runtime-session-key-AbCdEf"  # pragma: allowlist secret
}

run "no_account_wide_agentcore" {
  command = plan
  module {
    source = "./modules/iam"
  }

  assert {
    condition = alltrue(flatten([
      for policy in [aws_iam_role_policy.agentcore_platform.policy, aws_iam_role_policy.agentcore_custom.policy] : [
        for s in jsondecode(policy).Statement : [
          for a in flatten([s.Action]) : !strcontains(a, "*")
        ] if s.Effect == "Allow"
      ]
    ]))
    error_message = "No Allow in the runtime role may use a wildcard action."
  }

  assert {
    condition = length(setsubtract(toset(flatten([
      for policy in [aws_iam_role_policy.agentcore_platform.policy, aws_iam_role_policy.agentcore_custom.policy] : [
        for s in jsondecode(policy).Statement : [
          for a in flatten([s.Action]) : a if startswith(a, "bedrock-agentcore:")
        ] if s.Effect == "Allow"
      ]
      ])), toset([
      "bedrock-agentcore:GetWorkloadAccessToken",
      "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
      "bedrock-agentcore:CreateEvent",
      "bedrock-agentcore:GetEvent",
      "bedrock-agentcore:ListEvents",
      "bedrock-agentcore:DeleteEvent",
      "bedrock-agentcore:GetLastKTurns",
      "bedrock-agentcore:SearchMemory",
      "bedrock-agentcore:RetrieveMemoryRecords",
    ]))) == 0
    error_message = "The runtime role may allow only the workload token and the stack Memory's data-plane actions from AgentCore."
  }

  assert {
    condition = one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s.Resource if s.Sid == "MemoryAccess"
    ]) == ["arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/acme_memory-abc123"]
    error_message = "Memory actions must name only the stack's memory."
  }
}

run "workload_token_scoped" {
  command = plan
  module {
    source = "./modules/iam"
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_platform.policy).Statement : s if s.Sid == "WorkloadAccessToken"
      ])) == jsonencode({
      Sid    = "WorkloadAccessToken"
      Effect = "Allow"
      Action = [
        "bedrock-agentcore:GetWorkloadAccessToken",
        "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
      ]
      Resource = [
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:workload-identity-directory/default",
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:workload-identity-directory/default/workload-identity/dev_acme_runtime-*",
      ]
    })
    error_message = "The workload token grant must name only this stack's runtime identity."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_platform.policy).Statement : s if s.Sid == "DenyWorkloadTokenForUser"
      ])) == jsonencode({
      Sid      = "DenyWorkloadTokenForUser"
      Effect   = "Deny"
      Action   = ["bedrock-agentcore:GetWorkloadAccessTokenForUserId"]
      Resource = "*"
    })
    error_message = "The runtime must never mint a token on behalf of a user id."
  }
}

run "runtime_denies" {
  command = plan
  module {
    source = "./modules/iam"
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_platform.policy).Statement : s if s.Sid == "DenyInvokeSmartRuntimes"
      ])) == jsonencode({
      Sid    = "DenyInvokeSmartRuntimes"
      Effect = "Deny"
      Action = ["bedrock-agentcore:InvokeAgentRuntime*"]
      Resource = flatten([
        for env in ["dev", "test", "staging", "prod"] : [
          "arn:aws:bedrock-agentcore:*:123456789012:runtime/${env}_*_runtime-*",
          "arn:aws:bedrock-agentcore:*:123456789012:runtime/${env}_*_runtime-*/runtime-endpoint/*",
        ]
      ])
    })
    error_message = "The runtime must not invoke any SMART runtime, its own included, in any Region."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_platform.policy).Statement : s if s.Sid == "DenySocialMessaging"
      ])) == jsonencode({
      Sid      = "DenySocialMessaging"
      Effect   = "Deny"
      Action   = ["social-messaging:*"]
      Resource = "*"
    })
    error_message = "The runtime must not call EUM Social; it sends through the notification Lambda."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_platform.policy).Statement : s if s.Sid == "DenyInvokeSmartLambdas"
      ])) == jsonencode({
      Sid    = "DenyInvokeSmartLambdas"
      Effect = "Deny"
      Action = ["lambda:InvokeFunction", "lambda:InvokeAsync"]
      Resource = flatten([
        for env in ["dev", "test", "staging", "prod"] : [
          [
            for name in ["webhook", "event", "scheduler", "event-authorizer", "api"] : [
              "arn:aws:lambda:*:123456789012:function:${env}-*-${name}",
              "arn:aws:lambda:*:123456789012:function:${env}-*-${name}:*",
            ]
          ],
          "arn:aws:lambda:*:123456789012:function:${env}-*-notification",
        ]
      ])
    })
    error_message = "The runtime must not invoke any SMART stack's webhook, event, scheduler, authorizer or console function, in any Region, nor any notification function unqualified, where a send needs no grant."
  }

  # An invoke through the runtime alias, which names $LATEST, is authorized
  # against the function's :$LATEST ARN, so a Deny that matches that ARN, at
  # $LATEST or at :*, refuses the alias too. Each invoke Deny's resource
  # becomes a regex, its * any run of characters, matched against both ARNs.
  assert {
    condition = alltrue([
      for arn in [
        "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-notification:$LATEST",
        "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-notification:runtime",
        ] : !anytrue([
          for pattern in flatten([
            for s in concat(
              jsondecode(aws_iam_role_policy.agentcore_platform.policy).Statement,
              jsondecode(aws_iam_policy.agentcore_stack_denies.policy).Statement,
              jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement,
            ) : try(s.Resource, []) if s.Effect == "Deny" && anytrue([for a in flatten([try(s.Action, [])]) : can(regex("^(\\*|lambda:\\*|lambda:Invoke)", a))])
          ]) : can(regex("^${replace(replace(replace(replace(pattern, ".", "\\."), "$", "\\$"), "*", ".*"), "?", ".")}$", arn))
      ])
    ])
    error_message = "The runtime's Denies must not match its notification function at $LATEST or its runtime alias: an invoke through the alias, which names $LATEST, is authorized against the :$LATEST ARN, so such a Deny refuses every direct send, upload and schedule request."
  }

  # Every schedule comes from the notification Lambda's schedule op, which
  # checks the cap and the recipient's grant: the runtime creates none itself
  # and passes no SMART stack's role to a service, even under a project's broad
  # Allow.
  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_policy.agentcore_stack_denies.policy).Statement : s if s.Sid == "DenyDirectSchedules"
      ])) == jsonencode({
      Sid      = "DenyDirectSchedules"
      Effect   = "Deny"
      Action   = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule"]
      Resource = "*"
    })
    error_message = "The runtime must not create or update a schedule itself."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_policy.agentcore_stack_denies.policy).Statement : s if s.Sid == "DenyPassSmartRoles"
      ])) == jsonencode({
      Sid      = "DenyPassSmartRoles"
      Effect   = "Deny"
      Action   = ["iam:PassRole"]
      Resource = [for env in ["dev", "test", "staging", "prod"] : "arn:aws:iam::123456789012:role/${env}-*"]
    })
    error_message = "The runtime must not pass any SMART stack's role to a service."
  }

  # The runtime publishes to no SMART topic, the inbound ones the webhook
  # answers included, even under a project's broad Allow.
  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_policy.agentcore_stack_denies.policy).Statement : s if s.Sid == "DenyPublishSmartTopics"
      ])) == jsonencode({
      Sid      = "DenyPublishSmartTopics"
      Effect   = "Deny"
      Action   = ["sns:Publish"]
      Resource = [for env in ["dev", "test", "staging", "prod"] : "arn:aws:sns:*:123456789012:${env}-*"]
    })
    error_message = "The runtime must not publish to any SMART stack's SNS topic."
  }

  # Everything but reading and invoking: the notification alias stays callable
  # because lambda:InvokeFunction is in NotAction, so do not remove it.
  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_policy.agentcore_stack_denies.policy).Statement : s if s.Sid == "DenyManageStackLambdas"
      ])) == jsonencode({
      Sid       = "DenyManageStackLambdas"
      Effect    = "Deny"
      NotAction = ["lambda:Get*", "lambda:InvokeFunction", "lambda:List*"]
      Resource = [
        "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-*",
        "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-*:*",
      ]
    })
    error_message = "The runtime must not change its stack's Lambdas, and must still invoke them."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_policy.agentcore_stack_denies.policy).Statement : s if s.Sid == "DenyWriteStackIam"
      ])) == jsonencode({
      Sid       = "DenyWriteStackIam"
      Effect    = "Deny"
      NotAction = ["iam:Get*", "iam:List*"]
      Resource = [
        "arn:aws:iam::123456789012:role/dev-acme-*",
        "arn:aws:iam::123456789012:policy/dev-acme-*",
      ]
    })
    error_message = "The runtime must not write to its stack's IAM roles or policies, this Denies policy included."
  }

  assert {
    condition = one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s.Resource if s.Sid == "InvokeNotificationLambda"
    ]) == "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-notification:runtime"
    error_message = "The runtime's Allow names only its own notification Lambda, and only its runtime alias."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_platform.policy).Statement : s if s.Sid == "DenyRecipientGrantKey"
      ])) == jsonencode({
      Sid      = "DenyRecipientGrantKey"
      Effect   = "Deny"
      Action   = ["kms:*"]
      Resource = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
    })
    error_message = "The runtime must not use the recipient grant key, even under a project's broad KMS Allow: it carries grants, it never mints them."
  }
}

run "runtime_creates_no_schedules" {
  command = plan
  module {
    source = "./modules/iam"
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s if s.Sid == "SchedulerManage"
      ])) == jsonencode({
      Sid      = "SchedulerManage"
      Effect   = "Allow"
      Action   = ["scheduler:DeleteSchedule", "scheduler:GetSchedule"]
      Resource = "arn:aws:scheduler:us-east-1:123456789012:schedule/default/dev-acme-*"
    })
    error_message = "The runtime may read and cancel the stack's schedules; the notification Lambda's schedule op creates them."
  }

  assert {
    condition = !anytrue(flatten([
      for policy in [aws_iam_role_policy.agentcore_platform.policy, aws_iam_role_policy.agentcore_custom.policy] : [
        for s in jsondecode(policy).Statement : [
          for a in flatten([s.Action]) : contains(["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "iam:PassRole"], a)
        ] if s.Effect == "Allow"
      ]
    ]))
    error_message = "The runtime may not create or update a schedule or pass the scheduler role."
  }
}

# IAM caps a role's inline policies at 10,240 characters together, whitespace
# aside (jsonencode writes none), and every ARN repeats the project name. 35
# characters is the longest name variables.tf accepts, prod is the longest
# environment, and a 69-character shared inbound topic ARN adds to a Deny. Its
# topic name stays under 35 characters: 35 after the account id read as a
# Telegram bot token to the secret scanner. The bound is below the limit by
# the room a project's Allows in agentcore_custom need; the stack's own Denies
# in agentcore_stack_denies are a managed policy with a separate
# 6,144-character limit.
run "policy_size_with_the_longest_project_name" {
  command = plan
  module {
    source = "./modules/iam"
  }

  variables {
    project_name       = "abcdefghij-abcdefghij-abcdefghij-ab"
    environment        = "prod"
    state_table_arn    = "arn:aws:dynamodb:us-east-1:123456789012:table/prod-abcdefghij-abcdefghij-abcdefghij-ab-state"
    media_bucket_arn   = "arn:aws:s3:::prod-abcdefghij-abcdefghij-abcdefghij-ab-conversation-logs-123456789012"
    enable_state_table = true

    enable_inbound_attachments = true

    shared_sns_topic_arn = "arn:aws:sns:us-east-1:123456789012:shared-whatsapp-inbound-topic-abcd"
  }

  assert {
    condition     = length(aws_iam_role_policy.agentcore_platform.policy) + length(aws_iam_role_policy.agentcore_custom.policy) < 9600
    error_message = "The runtime role's two inline policies must stay under 9,600 characters, which leaves a project room for its Allows under IAM's 10,240 aggregate limit."
  }

  assert {
    condition     = length(aws_iam_policy.agentcore_stack_denies.policy) < 6144
    error_message = "The stack Denies policy must stay under IAM's 6,144-character managed policy limit."
  }
}

run "state_partition_condition" {
  command = plan
  module {
    source = "./modules/iam"
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s.Condition if s.Sid == "DynamoDBStateAccess"
      ])) == jsonencode({
      "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["+*"] }
      Null                      = { "dynamodb:LeadingKeys" = "false" }
    })
    error_message = "The runtime may reach only user partitions (E.164 phone keys) of the state table; Null keeps a request with no key from passing."
  }

  assert {
    condition = length([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s.Sid
      if strcontains(jsonencode(s.Resource), "table/dev-acme-state")
    ]) == 3
    error_message = "Only DynamoDBStateAccess and the two state Denies may name the state table."
  }

  assert {
    condition = jsonencode([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s
      if contains(["DenyStateNonUserPartitions", "DenyStateWithoutPartitionKey"], s.Sid)
      ]) == jsonencode([
      {
        Sid    = "DenyStateNonUserPartitions"
        Effect = "Deny"
        Action = ["dynamodb:*"]
        Resource = [
          "arn:aws:dynamodb:us-east-1:123456789012:table/dev-acme-state",
          "arn:aws:dynamodb:us-east-1:123456789012:table/dev-acme-state/index/*",
        ]
        Condition = { "ForAnyValue:StringNotLike" = { "dynamodb:LeadingKeys" = ["+*"] } }
      },
      {
        Sid    = "DenyStateWithoutPartitionKey"
        Effect = "Deny"
        Action = ["dynamodb:*"]
        Resource = [
          "arn:aws:dynamodb:us-east-1:123456789012:table/dev-acme-state",
          "arn:aws:dynamodb:us-east-1:123456789012:table/dev-acme-state/index/*",
        ]
        Condition = { Null = { "dynamodb:LeadingKeys" = "true" } }
      },
    ])
    error_message = "Non-user partitions and keyless requests (Scan, unkeyed PartiQL) must be denied even under a project's broad Allow; ForAnyValue catches one bad key among a batch's or a transaction's."
  }
}

run "exact_stack_names" {
  command = plan
  module {
    source = "./modules/iam"
  }

  assert {
    condition = one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s.Resource if s.Sid == "ECRImageAccess"
    ]) == "arn:aws:ecr:us-east-1:123456789012:repository/dev-acme-agent"
    error_message = "Image pulls must name this stack's repository only."
  }

  assert {
    condition = one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s.Resource if s.Sid == "S3AgentCodeAccess"
      ]) == [
      "arn:aws:s3:::dev-acme-agent-code-123456789012",
      "arn:aws:s3:::dev-acme-agent-code-123456789012/*",
    ]
    error_message = "Agent code reads must name this stack's bucket only."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s if s.Sid == "CloudWatchLogs"
      ])) == jsonencode({
      Sid    = "CloudWatchLogs"
      Effect = "Allow"
      Action = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
      Resource = [
        "arn:aws:logs:us-east-1:123456789012:log-group:/aws/bedrock-agentcore/runtimes/dev_acme_runtime-*",
        "arn:aws:logs:us-east-1:123456789012:log-group:/aws/bedrock-agentcore/runtimes/dev_acme_runtime-*:log-stream:*",
      ]
    })
    error_message = "The runtime writes and lists only its own log groups."
  }

  assert {
    condition = jsonencode(one([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : s if s.Sid == "CloudWatchDescribeLogGroups"
      ])) == jsonencode({
      Sid      = "CloudWatchDescribeLogGroups"
      Effect   = "Allow"
      Action   = ["logs:DescribeLogGroups"]
      Resource = "arn:aws:logs:us-east-1:123456789012:log-group:/aws/bedrock-agentcore/runtimes/*"
    })
    error_message = "DescribeLogGroups keeps the resource it has always had, no wider."
  }
}

run "no_lambda_log_read" {
  command = plan
  module {
    source = "./modules/iam"
  }

  assert {
    condition = !anytrue(flatten([
      for s in jsondecode(aws_iam_role_policy.agentcore_custom.policy).Statement : [
        for a in flatten([s.Action]) : contains(["logs:FilterLogEvents", "logs:GetLogEvents"], a)
      ]
    ]))
    error_message = "The runtime has no reason to read the Lambdas' logs."
  }
}

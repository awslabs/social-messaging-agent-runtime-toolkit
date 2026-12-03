# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# Plans modules/iam alone and checks the webhook, notification and event roles
# as rendered JSON: each reaches only this stack's phone number and its WABA
# (whatsapp.waba_id, or this account's WABAs in this Region when it is empty),
# its own DLQs, its own functions' log groups and the exact names this stack
# creates. The root_phone runs plan the root to check the phone_number_id
# validation; the lambda_log_groups runs plan modules/lambdas and the
# root_lambda_log_groups runs the root, for the log groups created before the
# functions. Expected values are literal on purpose: a test that read them
# from the policy would pass any grant added to it.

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
    id  = "acme-audit-trails"
    arn = "arn:aws:s3:::acme-audit-trails"
  }
}

override_resource {
  target          = aws_s3_bucket.conversation_logs
  override_during = plan
  values = {
    id  = "acme-conversation-logs"
    arn = "arn:aws:s3:::acme-conversation-logs"
  }
}

override_resource {
  target          = module.iam.aws_iam_role.scheduler
  override_during = plan
  values = {
    arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
  }
}

override_resource {
  target          = module.lambdas.aws_lambda_function.notification
  override_during = plan
  values = {
    arn = "arn:aws:lambda:us-east-1:123456789012:function:dev-acme-notification"
  }
}

override_module {
  target          = module.memory
  override_during = plan
  outputs = {
    memory_id   = "acme_memory-abc123"
    memory_arn  = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/acme_memory-abc123"
    memory_name = "acme_memory"
  }
}

override_module {
  target          = module.state
  override_during = plan
  outputs = {
    table_name = "dev-acme-state"
    table_arn  = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-acme-state"
  }
}

variables {
  project_name            = "acme"
  environment             = "dev"
  agent_source_dir        = "../blueprints/minimal"
  handlers_dir            = "../blueprints/minimal/handlers"
  guardrail               = "none"
  enable_scheduler_lambda = true
  enable_state_table      = true

  # modules/iam inputs, for the module runs
  memory_arn              = "arn:aws:bedrock-agentcore:us-east-1:123456789012:memory/acme_memory-abc123"
  state_table_arn         = "arn:aws:dynamodb:us-east-1:123456789012:table/dev-acme-state"
  media_bucket_arn        = "arn:aws:s3:::dev-acme-media"
  s3_bucket_arns          = ["arn:aws:s3:::shared-media"]
  s3_key_prefix           = "acme"
  recipient_grant_key_arn = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"
  phone_number_id         = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"

  # modules/iam and modules/lambdas: the secret with the runtime session key
  runtime_session_key_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:dev-acme-runtime-session-key-AbCdEf"  # pragma: allowlist secret
}

run "webhook_dlq_exact" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.lambda_custom.policy).Statement : s.Resource if s.Sid == "DLQSendMessage"
    ] == ["arn:aws:sqs:us-east-1:123456789012:dev-acme-webhook-dlq"]
    error_message = "The webhook role may send only to its own function's DLQ."
  }
}

run "event_dlq_exact" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.event_handler.policy).Statement : s.Resource if s.Sid == "DLQSendMessage"
      ] == [[
        "arn:aws:sqs:us-east-1:123456789012:dev-acme-event-dlq",
        "arn:aws:sqs:us-east-1:123456789012:dev-acme-scheduler-dlq",
    ]]
    error_message = "The event role (event and scheduler functions) may send only to those two DLQs."
  }

  assert {
    condition = alltrue(flatten([
      for policy in [aws_iam_role_policy.lambda_custom.policy, aws_iam_role_policy.notification_service.policy, aws_iam_role_policy.event_handler.policy] : [
        for s in jsondecode(policy).Statement : [
          for r in flatten([s.Resource]) : !strcontains(r, "*")
        ] if contains(flatten([s.Action]), "sqs:SendMessage")
      ]
    ]))
    error_message = "No sqs:SendMessage grant of the three Lambda roles may use a wildcard."
  }
}

run "list_bucket_prefix_delimited" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.lambda_custom.policy).Statement : s.Condition.StringLike["s3:prefix"] if s.Sid == "S3ListBucket"
    ] == [["acme/*"]]
    error_message = "ListBucket on a shared bucket may list only keys under acme/."
  }
}

run "stack_runtime_arns_exact" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = local.stack_runtime_arns == [
      "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/dev_acme_runtime-*",
      "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/dev_acme_runtime-*/runtime-endpoint/*",
    ]
    error_message = "The stack's runtime ARNs are its runtime name followed by -* (the generated id)."
  }
}

run "webhook_memory_create_only" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.lambda_custom.policy).Statement : s.Action if s.Sid == "MemoryWrite"
    ] == [["bedrock-agentcore:CreateEvent"]]
    error_message = "The webhook role may only create Memory events."
  }
}

run "phone_scoped_arn_form" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = merge([
      for role, policy in {
        webhook      = aws_iam_role_policy.lambda_custom.policy
        notification = aws_iam_role_policy.notification_service.policy
        event        = aws_iam_role_policy.event_handler.policy
        } : {
        for s in jsondecode(policy).Statement : "${role}/${s.Sid}" => s.Resource
        if length([for a in flatten([s.Action]) : a if startswith(a, "social-messaging:")]) > 0
      }
      ]...) == {
      "webhook/EUMSocialSend"                           = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "webhook/EUMSocialTemplateStatusPhoneNumber"      = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "webhook/EUMSocialTemplateStatusWaba"             = "arn:aws:social-messaging:us-east-1:123456789012:waba/*"
      "notification/EUMSocialSendMessage"               = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "notification/EUMSocialTemplateStatusPhoneNumber" = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "notification/EUMSocialTemplateStatusWaba"        = "arn:aws:social-messaging:us-east-1:123456789012:waba/*"
      "notification/EUMSocialUploadMedia"               = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "event/EUMSocialSendMessage"                      = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "event/EUMSocialTemplateStatusPhoneNumber"        = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "event/EUMSocialTemplateStatusWaba"               = "arn:aws:social-messaging:us-east-1:123456789012:waba/*"
    }
    error_message = "Every social-messaging statement of the webhook, notification and event roles must name only the stack's number, or for the template listing the WABAs of this account and Region when waba_id is empty."
  }
}

run "phone_scoped_bare_form" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  variables {
    phone_number_id = "phone-number-id-0123456789abcdef"
  }

  assert {
    condition = merge([
      for role, policy in {
        webhook      = aws_iam_role_policy.lambda_custom.policy
        notification = aws_iam_role_policy.notification_service.policy
        event        = aws_iam_role_policy.event_handler.policy
        } : {
        for s in jsondecode(policy).Statement : "${role}/${s.Sid}" => s.Resource
        if length([for a in flatten([s.Action]) : a if startswith(a, "social-messaging:")]) > 0
      }
      ]...) == {
      "webhook/EUMSocialSend"                           = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "webhook/EUMSocialTemplateStatusPhoneNumber"      = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "webhook/EUMSocialTemplateStatusWaba"             = "arn:aws:social-messaging:us-east-1:123456789012:waba/*"
      "notification/EUMSocialSendMessage"               = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "notification/EUMSocialTemplateStatusPhoneNumber" = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "notification/EUMSocialTemplateStatusWaba"        = "arn:aws:social-messaging:us-east-1:123456789012:waba/*"
      "notification/EUMSocialUploadMedia"               = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "event/EUMSocialSendMessage"                      = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "event/EUMSocialTemplateStatusPhoneNumber"        = "arn:aws:social-messaging:us-east-1:123456789012:phone-number-id/0123456789abcdef"
      "event/EUMSocialTemplateStatusWaba"               = "arn:aws:social-messaging:us-east-1:123456789012:waba/*"
    }
    error_message = "A phone-number-id-<id> id must become the ARN ending in phone-number-id/<id>."
  }
}

run "waba_empty_this_account_and_region" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  variables {
    waba_id = ""
  }

  assert {
    condition = flatten([
      for policy in [aws_iam_role_policy.lambda_custom.policy, aws_iam_role_policy.notification_service.policy, aws_iam_role_policy.event_handler.policy] : [
        for s in jsondecode(policy).Statement : s.Resource
        if contains(flatten([s.Action]), "social-messaging:ListWhatsAppMessageTemplates")
      ]
      ]) == [
      "arn:aws:social-messaging:us-east-1:123456789012:waba/*",
      "arn:aws:social-messaging:us-east-1:123456789012:waba/*",
      "arn:aws:social-messaging:us-east-1:123456789012:waba/*",
    ]
    error_message = "With waba_id empty, the webhook, notification and event roles list templates on the WABAs of this account in this Region only."
  }
}

run "waba_scoped_bare_form" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  variables {
    waba_id = "waba-0123456789abcdef"
  }

  assert {
    condition = flatten([
      for policy in [aws_iam_role_policy.lambda_custom.policy, aws_iam_role_policy.notification_service.policy, aws_iam_role_policy.event_handler.policy] : [
        for s in jsondecode(policy).Statement : s.Resource
        if contains(flatten([s.Action]), "social-messaging:ListWhatsAppMessageTemplates")
      ]
      ]) == [
      "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef",
      "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef",
      "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef",
    ]
    error_message = "A waba-<id> id must become the ARN ending in waba/<id>, the only WABA the three roles list templates on."
  }
}

run "waba_scoped_arn_form" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  variables {
    waba_id = "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef"
  }

  assert {
    condition = flatten([
      for policy in [aws_iam_role_policy.lambda_custom.policy, aws_iam_role_policy.notification_service.policy, aws_iam_role_policy.event_handler.policy] : [
        for s in jsondecode(policy).Statement : s.Resource
        if contains(flatten([s.Action]), "social-messaging:ListWhatsAppMessageTemplates")
      ]
      ]) == [
      "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef",
      "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef",
      "arn:aws:social-messaging:us-east-1:123456789012:waba/0123456789abcdef",
    ]
    error_message = "A WABA ARN must be the only WABA the three roles list templates on."
  }
}

run "phone_empty_no_send_grant" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  variables {
    phone_number_id = ""
  }

  assert {
    condition = length(flatten([
      for policy in [aws_iam_role_policy.lambda_custom.policy, aws_iam_role_policy.notification_service.policy, aws_iam_role_policy.event_handler.policy] : [
        for s in jsondecode(policy).Statement : [
          for a in flatten([s.Action]) : a if startswith(a, "social-messaging:")
        ]
      ]
    ])) == 0
    error_message = "A stack with no phone number gets no social-messaging grant."
  }
}

run "root_phone_empty_plans" {
  command = plan

  variables {
    phone_number_id = ""
  }

  assert {
    condition     = var.phone_number_id == ""
    error_message = "An empty phone_number_id must plan."
  }
}

run "root_phone_malformed_fails" {
  command = plan

  variables {
    phone_number_id = "not-an-id"
  }

  expect_failures = [var.phone_number_id]
}

run "lambda_logs_exact" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.lambda_custom.policy).Statement : [s.Action, s.Resource] if s.Sid == "LambdaLogs"
      ] == [[
        ["logs:CreateLogStream", "logs:PutLogEvents"],
        ["arn:aws:logs:us-east-1:123456789012:log-group:/aws/lambda/dev-acme-webhook:*"],
    ]]
    error_message = "The webhook role may create streams and put events only in the webhook function's log group."
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.notification_service.policy).Statement : [s.Action, s.Resource] if s.Sid == "LambdaLogs"
      ] == [[
        ["logs:CreateLogStream", "logs:PutLogEvents"],
        ["arn:aws:logs:us-east-1:123456789012:log-group:/aws/lambda/dev-acme-notification:*"],
    ]]
    error_message = "The notification role may create streams and put events only in the notification function's log group."
  }

  assert {
    condition = [
      for s in jsondecode(aws_iam_role_policy.event_handler.policy).Statement : [s.Action, s.Resource] if s.Sid == "LambdaLogs"
      ] == [[
        ["logs:CreateLogStream", "logs:PutLogEvents"],
        [
          "arn:aws:logs:us-east-1:123456789012:log-group:/aws/lambda/dev-acme-event:*",
          "arn:aws:logs:us-east-1:123456789012:log-group:/aws/lambda/dev-acme-scheduler:*",
        ],
    ]]
    error_message = "The event role may create streams and put events only in the event and scheduler functions' log groups."
  }

  assert {
    condition = length(flatten([
      for policy in [aws_iam_role_policy.lambda_custom.policy, aws_iam_role_policy.notification_service.policy, aws_iam_role_policy.event_handler.policy] : [
        for s in jsondecode(policy).Statement : [
          for a in flatten([s.Action]) : a if a == "logs:CreateLogGroup" || a == "logs:*" || a == "*"
        ]
      ]
    ])) == 0
    error_message = "No Lambda role may create log groups: modules/lambdas creates each function's group with its retention."
  }
}

run "no_lambda_basic_execution_role" {
  command = plan
  module {
    source = "./modules/iam"
  }

  # PassSchedulerRole names the scheduler role's ARN.
  override_resource {
    target          = aws_iam_role.scheduler
    override_during = plan
    values = {
      arn = "arn:aws:iam::123456789012:role/dev-acme-scheduler"
    }
  }

  assert {
    condition = toset([
      aws_iam_role_policy_attachment.lambda_xray.policy_arn,
      aws_iam_role_policy_attachment.notification_xray.policy_arn,
      aws_iam_role_policy_attachment.event_handler_xray.policy_arn,
    ]) == toset(["arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"])
    error_message = "The Lambda roles attach only AWSXRayDaemonWriteAccess; their log grants are the inline LambdaLogs statements."
  }
}

run "lambda_log_groups_before_functions" {
  command = plan
  module {
    source = "./modules/lambdas"
  }

  variables {
    layer_arn             = "arn:aws:lambda:us-east-1:123456789012:layer:dev-acme-socialagent:1"
    webhook_zip_path      = "webhook.zip"
    webhook_zip_hash      = "webhook-hash"
    notification_zip_path = "notification.zip"
    notification_zip_hash = "notification-hash"
    event_zip_path        = "event.zip"
    event_zip_hash        = "event-hash"
    scheduler_zip_path    = "scheduler.zip"
    scheduler_zip_hash    = "scheduler-hash"
    webhook_role_arn      = "arn:aws:iam::123456789012:role/dev-acme-lambda-execution"
    notification_role_arn = "arn:aws:iam::123456789012:role/dev-acme-notification-service"
    event_role_arn        = "arn:aws:iam::123456789012:role/dev-acme-event-handler"
    sns_topic_arn         = "arn:aws:sns:us-east-1:123456789012:dev-acme-whatsapp"
    memory_id             = "acme_memory-abc123"
  }

  assert {
    condition = {
      for function_name, group in aws_cloudwatch_log_group.lambda_logs : function_name => [group.name, group.retention_in_days]
      } == {
      "dev-acme-webhook"      = ["/aws/lambda/dev-acme-webhook", 30]
      "dev-acme-notification" = ["/aws/lambda/dev-acme-notification", 30]
      "dev-acme-event"        = ["/aws/lambda/dev-acme-event", 30]
      "dev-acme-scheduler"    = ["/aws/lambda/dev-acme-scheduler", 30]
    }
    error_message = "modules/lambdas must plan one 30-day log group per function, the scheduler's included when it is on."
  }

  assert {
    condition = output.log_group_names == {
      "dev-acme-webhook"      = "/aws/lambda/dev-acme-webhook"
      "dev-acme-notification" = "/aws/lambda/dev-acme-notification"
      "dev-acme-event"        = "/aws/lambda/dev-acme-event"
      "dev-acme-scheduler"    = "/aws/lambda/dev-acme-scheduler"
    }
    error_message = "log_group_names must name each function's group, for the data protection policies in modules/monitoring."
  }
}

run "lambda_log_groups_before_functions_no_scheduler" {
  command = plan
  module {
    source = "./modules/lambdas"
  }

  variables {
    enable_scheduler_lambda = false
    layer_arn               = "arn:aws:lambda:us-east-1:123456789012:layer:dev-acme-socialagent:1"
    webhook_zip_path        = "webhook.zip"
    webhook_zip_hash        = "webhook-hash"
    notification_zip_path   = "notification.zip"
    notification_zip_hash   = "notification-hash"
    event_zip_path          = "event.zip"
    event_zip_hash          = "event-hash"
    webhook_role_arn        = "arn:aws:iam::123456789012:role/dev-acme-lambda-execution"
    notification_role_arn   = "arn:aws:iam::123456789012:role/dev-acme-notification-service"
    event_role_arn          = "arn:aws:iam::123456789012:role/dev-acme-event-handler"
    sns_topic_arn           = "arn:aws:sns:us-east-1:123456789012:dev-acme-whatsapp"
    memory_id               = "acme_memory-abc123"
  }

  assert {
    condition = {
      for function_name, group in aws_cloudwatch_log_group.lambda_logs : function_name => [group.name, group.retention_in_days]
      } == {
      "dev-acme-webhook"      = ["/aws/lambda/dev-acme-webhook", 30]
      "dev-acme-notification" = ["/aws/lambda/dev-acme-notification", 30]
      "dev-acme-event"        = ["/aws/lambda/dev-acme-event", 30]
    }
    error_message = "Without the scheduler Lambda, modules/lambdas must plan the three other functions' 30-day log groups."
  }
}

run "root_lambda_log_groups_reach_monitoring" {
  command = plan

  assert {
    condition = module.lambdas.log_group_names == {
      "dev-acme-webhook"      = "/aws/lambda/dev-acme-webhook"
      "dev-acme-notification" = "/aws/lambda/dev-acme-notification"
      "dev-acme-event"        = "/aws/lambda/dev-acme-event"
      "dev-acme-scheduler"    = "/aws/lambda/dev-acme-scheduler"
    }
    error_message = "The stack root must plan the four functions' log groups in module.lambdas."
  }
}

run "root_lambda_log_groups_no_scheduler" {
  command = plan

  variables {
    enable_scheduler_lambda = false
  }

  assert {
    condition = module.lambdas.log_group_names == {
      "dev-acme-webhook"      = "/aws/lambda/dev-acme-webhook"
      "dev-acme-notification" = "/aws/lambda/dev-acme-notification"
      "dev-acme-event"        = "/aws/lambda/dev-acme-event"
    }
    error_message = "Without the scheduler Lambda, the stack root must plan the three other functions' log groups."
  }
}

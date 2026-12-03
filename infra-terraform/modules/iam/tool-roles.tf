# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# IAM Roles for Tool Lambdas + Scheduler

# =============================================================================
# NOTIFICATION SERVICE ROLE
# =============================================================================

resource "aws_iam_role" "notification_service" {
  name = "${local.prefix}-notification-service"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "notification_xray" {
  role       = aws_iam_role.notification_service.name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

resource "aws_iam_role_policy" "notification_service" {
  name = "${local.prefix}-notification-service-policy"
  role = aws_iam_role.notification_service.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      # The notification function's own log group, created before the function
      # in modules/lambdas, as for the webhook role: no logs:CreateLogGroup.
      [{
        Sid      = "LambdaLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = ["arn:aws:logs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/${local.prefix}-notification:*"]
      }],
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialSendMessage"
        Effect   = "Allow"
        Action   = ["social-messaging:SendWhatsAppMessage"]
        Resource = local.phone_number_arn
      }] : [],
      # A template send first checks that Meta approved the template (see the
      # webhook role's EUMSocialTemplateStatus* statements in main.tf).
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialTemplateStatusPhoneNumber"
        Effect   = "Allow"
        Action   = ["social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber"]
        Resource = local.phone_number_arn
      }] : [],
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialTemplateStatusWaba"
        Effect   = "Allow"
        Action   = ["social-messaging:ListWhatsAppMessageTemplates"]
        Resource = local.waba_arn
      }] : [],
      # notify.upload_media (voice replies, generated images) runs here: upload
      # an object from this stack's media prefix to WhatsApp.
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialUploadMedia"
        Effect   = "Allow"
        Action   = ["social-messaging:PostWhatsAppMessageMedia"]
        Resource = local.phone_number_arn
      }] : [],
      # PostWhatsAppMessageMedia needs s3:GetObject on the source object. Only
      # the media bucket, and only the roots the agent runtime writes media to
      # (local.agent_media_roots: voice-reply, generate-image), which are the
      # roots upload_media_from_s3 accepts: s3_bucket_arns also holds the
      # audit-trails bucket (CloudTrail and Bedrock invocation logs), and the
      # rest of conversation-logs is conversation data, not media.
      var.media_bucket_arn != "" ? [{
        Sid    = "MediaUploadSourceRead"
        Effect = "Allow"
        Action = ["s3:GetObject"]
        Resource = [
          for root in local.agent_media_roots :
          var.s3_key_prefix != "" ? "${var.media_bucket_arn}/${var.s3_key_prefix}/${root}/*" : "${var.media_bucket_arn}/${root}/*"
        ]
      }] : [],
      [{
        Sid      = "AgentCoreMemoryWrite"
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:CreateEvent"]
        Resource = var.memory_arn
      }],
      # Sends through the runtime alias carry a grant, checked here.
      [{
        Sid      = "RecipientGrantVerify"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = var.recipient_grant_key_arn
        Condition = {
          StringEquals = { "kms:EncryptionContext:socialagent:purpose" = "recipient-grant" }
        }
      }],
      # The schedule op (handlers/notification.py) creates the agent's
      # schedules: it counts the user's with ListSchedules, which IAM cannot
      # scope, reads one with GetSchedule, and upserts (UpdateSchedule when
      # CreateSchedule finds the name taken).
      [{
        Sid      = "SchedulerCreate"
        Effect   = "Allow"
        Action   = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:GetSchedule"]
        Resource = "arn:aws:scheduler:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:schedule/default/${local.prefix}-*"
      }],
      # ListSchedules takes no resource type, so "*" is its only form. It
      # returns each schedule's name, state and target ARN, not its input.
      [{
        Sid      = "SchedulerList"
        Effect   = "Allow"
        Action   = ["scheduler:ListSchedules"]
        Resource = "*"
      }],
      [{
        Sid       = "PassSchedulerRole"
        Effect    = "Allow"
        Action    = ["iam:PassRole"]
        Resource  = aws_iam_role.scheduler.arn
        Condition = { StringEquals = { "iam:PassedToService" = "scheduler.amazonaws.com" } }
      }],
      # The schedule op's per-user cap lease, taken and released with
      # conditional writes on _schedlock# keys (state/table.py). A statement of
      # its own so DeleteItem never reaches the _schedule# firing records.
      var.enable_state_table && var.state_table_arn != "" ? [{
        Sid      = "ScheduleCapLease"
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:DeleteItem"]
        Resource = var.state_table_arn
        Condition = {
          "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["_schedlock#*"] }
          Null                      = { "dynamodb:LeadingKeys" = "false" }
        }
      }] : [],
      # The firing record of a scheduled send. Without the scheduler Lambda a
      # schedule's send_text, send_template or send_message targets this
      # Lambda, which writes the record with one conditional put before it
      # sends (handlers/notification.py). Only that action, and only on the
      # _schedule# partition keys the record uses (firing_record_key in
      # handlers/scheduled.py), so this role reads no user's state.
      var.enable_state_table && var.state_table_arn != "" ? [{
        Sid      = "ScheduleFiringRecord"
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem"]
        Resource = var.state_table_arn
        Condition = {
          "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["_schedule#*"] }
        }
      }] : [],
      # No S3 write. The notification Lambda writes nothing to S3: it sends,
      # logs to AgentCore Memory, and reads media for PostWhatsAppMessageMedia.
      # An "AuditLogging" s3:PutObject on every s3_bucket_arns/* used to sit
      # here with no caller, and let this role overwrite the audit trails and,
      # in shared-bucket mode, any stack's objects.
      [{
        Sid      = "DLQSendMessage"
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = "arn:aws:sqs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:${local.prefix}-notification-dlq"
      }],
    )
  })
}

# =============================================================================
# EVENT HANDLER ROLE
# =============================================================================

resource "aws_iam_role" "event_handler" {
  name = "${local.prefix}-event-handler"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "event_handler_xray" {
  role       = aws_iam_role.event_handler.name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

resource "aws_iam_role_policy" "event_handler" {
  name = "${local.prefix}-event-handler-policy"
  role = aws_iam_role.event_handler.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      # The event and scheduler functions' log groups, created before the
      # functions in modules/lambdas: no logs:CreateLogGroup. The scheduler
      # group exists only with the scheduler Lambda, and a grant on its name
      # reaches nothing without it.
      [{
        Sid    = "LambdaLogs"
        Effect = "Allow"
        Action = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = [
          "arn:aws:logs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/${local.prefix}-event:*",
          "arn:aws:logs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/${local.prefix}-scheduler:*",
        ]
      }],
      [{
        Sid      = "InvokeNotificationService"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-notification"
      }],
      # Scoped to this stack's runtime ARN rather than account-wide runtime/*.
      [{
        Sid      = "InvokeAgentCoreRuntime"
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:InvokeAgentRuntime"]
        Resource = local.stack_runtime_arns
      }],
      [{
        Sid      = "AgentCoreMemoryWrite"
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:CreateEvent"]
        Resource = var.memory_arn
      }],
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialSendMessage"
        Effect   = "Allow"
        Action   = ["social-messaging:SendWhatsAppMessage"]
        Resource = local.phone_number_arn
      }] : [],
      # The scheduler Lambda runs as this role and mints a grant for each
      # scheduled agent turn it starts (invoke_runtime), as can a project
      # event handler.
      [{
        Sid      = "RecipientGrantMint"
        Effect   = "Allow"
        Action   = ["kms:Encrypt"]
        Resource = var.recipient_grant_key_arn
        Condition = {
          StringEquals = { "kms:EncryptionContext:socialagent:purpose" = "recipient-grant" }
        }
      }],
      # The scheduler Lambda builds a runtime session id for each scheduled
      # agent turn (socialagent.runtime_session). The event Lambda shares this
      # role and builds none, so the grant holds only for calls from the
      # scheduler function's code. Without a scheduler Lambda it names a
      # function that does not exist, as LambdaLogs does.
      [{
        Sid      = "RuntimeSessionKey"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = var.runtime_session_key_secret_arn
        Condition = {
          ArnEquals = { "lambda:SourceFunctionArn" = "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-scheduler" }
        }
      }],
      # EventContext.send_template first checks that Meta approved the
      # template (see the webhook role's EUMSocialTemplateStatus* statements in
      # main.tf).
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialTemplateStatusPhoneNumber"
        Effect   = "Allow"
        Action   = ["social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber"]
        Resource = local.phone_number_arn
      }] : [],
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialTemplateStatusWaba"
        Effect   = "Allow"
        Action   = ["social-messaging:ListWhatsAppMessageTemplates"]
        Resource = local.waba_arn
      }] : [],
      # Shared by the event and scheduler Lambdas (EventContext.schedule). The
      # SDK upserts: it calls UpdateSchedule when CreateSchedule finds the name
      # taken, so re-scheduling an explicit schedule_id needs both.
      [{
        Sid      = "SchedulerManage"
        Effect   = "Allow"
        Action   = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule", "scheduler:GetSchedule"]
        Resource = "arn:aws:scheduler:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:schedule/default/${local.prefix}-*"
      }],
      [{
        Sid       = "PassSchedulerRole"
        Effect    = "Allow"
        Action    = ["iam:PassRole"]
        Resource  = aws_iam_role.scheduler.arn
        Condition = { StringEquals = { "iam:PassedToService" = "scheduler.amazonaws.com" } }
      }],
      var.enable_state_table && var.state_table_arn != "" ? [{
        Sid    = "DynamoDBStateAccess"
        Effect = "Allow"
        # GetItem/PutItem/DeleteItem: per-key state (get/put/delete).
        # Query: list_keys (memory list_remembered), delete_prefix, list_items.
        # UpdateItem: atomic_increment / compare_and_set concurrency primitives.
        # BatchWriteItem: delete_prefix batch delete (forget-all).
        Action = [
          "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem",
          "dynamodb:UpdateItem", "dynamodb:Query", "dynamodb:BatchWriteItem",
        ]
        Resource = var.state_table_arn
      }] : [],
      # The event and scheduler functions' dead_letter_config targets
      # (modules/lambdas); the scheduler queue exists only with the scheduler
      # Lambda, and a grant on its name reaches nothing without it.
      [{
        Sid    = "DLQSendMessage"
        Effect = "Allow"
        Action = ["sqs:SendMessage"]
        Resource = [
          "arn:aws:sqs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:${local.prefix}-event-dlq",
          "arn:aws:sqs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:${local.prefix}-scheduler-dlq",
        ]
      }],
    )
  })
}

# =============================================================================
# SCHEDULER EXECUTION ROLE (EventBridge Scheduler → Lambda)
# =============================================================================

resource "aws_iam_role" "scheduler" {
  name = "${local.prefix}-scheduler"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler_invoke_lambda" {
  name = "${local.prefix}-scheduler-invoke-lambda"
  role = aws_iam_role.scheduler.id

  # Scoped to the two functions EventBridge Scheduler actually targets:
  # the scheduler Lambda (SCHEDULER_LAMBDA_ARN) and the notification Lambda
  # (fallback target), rather than every ${prefix}-* function in the stack.
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = ["lambda:InvokeFunction"]
      Resource = [
        "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-scheduler",
        "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-notification",
      ]
    }]
  })
}

# =============================================================================
# EVENTBRIDGE ROLE (for EventBridge Rules → Lambda)
# =============================================================================

resource "aws_iam_role" "eventbridge" {
  name = "${local.prefix}-eventbridge"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "events.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "eventbridge_lambda" {
  name = "${local.prefix}-eventbridge-lambda"
  role = aws_iam_role.eventbridge.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["lambda:InvokeFunction"]
      Resource = "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-notification"
    }]
  })
}

# =============================================================================
# OUTPUTS
# =============================================================================

output "notification_service_role_arn" {
  value = aws_iam_role.notification_service.arn
}

output "event_handler_role_name" {
  value = aws_iam_role.event_handler.name
}

output "event_handler_role_arn" {
  value = aws_iam_role.event_handler.arn
}

output "scheduler_role_arn" {
  value = aws_iam_role.scheduler.arn
}

output "eventbridge_role_arn" {
  value = aws_iam_role.eventbridge.arn
}

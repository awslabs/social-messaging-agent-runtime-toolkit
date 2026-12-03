# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

# IAM Module — All roles and policies for SMART stack

variable "project_name" {
  type = string
}

variable "environment" {
  type = string
}

variable "shared_sns_topic_arn" {
  description = "ARN of the shared inbound SNS topic, or empty when the stack creates its own. The runtime role may not publish to it."
  type        = string
  default     = ""
}

variable "s3_bucket_arns" {
  description = "S3 bucket ARNs for Lambda read/write access."
  type        = list(string)
  default     = []
}

variable "s3_key_prefix" {
  description = "When using a shared bucket, restrict this stack's access to this key prefix. Empty = full bucket access."
  type        = string
  default     = ""
}

variable "media_bucket_arn" {
  description = "Media bucket: the agent runtime writes voice/ and images/ under s3_key_prefix, and the notification Lambda uploads to WhatsApp from those. Empty = no media grant to either role."
  type        = string
  default     = ""
}

variable "enable_inbound_attachments" {
  description = "Grant the agent runtime read access to <s3_key_prefix>/media/inbound/* in the media bucket, where the webhook stages inbound images and documents."
  type        = bool
  default     = false
}

variable "phone_number_id" {
  description = "The stack's EUM Social phone number, as its ARN or its phone-number-id-<id> id (the root validates the form). The webhook, notification and event roles send from and look up only this number; empty gives them no social-messaging grant."
  type        = string
  default     = ""
}

variable "waba_id" {
  description = "The WABA of the stack's phone number, as its ARN or its waba-<id> id (the root validates the form). The webhook, notification and event roles list templates only on it; empty lets them list the templates of every WABA of this account in this Region."
  type        = string
  default     = ""
}

variable "memory_arn" {
  description = "AgentCore Memory ARN for memory write permissions."
  type        = string
}

variable "enable_state_table" {
  type    = bool
  default = false
}

variable "state_table_arn" {
  description = "DynamoDB state table ARN (when enabled)."
  type        = string
  default     = ""
}

variable "guardrail_arn" {
  description = "ARN of the Bedrock guardrail the webhook applies to its image and PDF calls, the agent's: the stack's, or the one terraform.guardrail names (local.effective_guardrail_arn in the root). Empty when there is none."
  type        = string
  default     = ""
}

variable "enable_transcription" {
  description = "Whether to add Transcribe + S3 permissions for audio transcription."
  type        = bool
  default     = false
}

variable "transcription_bucket_arn" {
  description = "S3 bucket ARN for transcription temp files."
  type        = string
  default     = ""
}

variable "recipient_grant_key_arn" {
  description = "ARN of the stack's KMS key for recipient grants: the webhook and the event handler role mint with it, the notification role verifies, and the runtime role is denied every use of it."
  type        = string
}

variable "runtime_session_key_secret_arn" {
  description = "ARN of the Secrets Manager secret with the key of the HMAC that names each user's AgentCore Runtime session. The webhook and the scheduler Lambda may read it, nothing else."
  type        = string
}

variable "message_buffering_enabled" {
  description = "Grant the webhook role DynamoDB + SQS access for inbound message buffering."
  type        = bool
  default     = false
}

locals {
  prefix = "${var.environment}-${var.project_name}"

  # The ARNs of the stack's phone number and its WABA. EUM Social ids are
  # "<type>-<id>" and the resource ARN ends in "<type>/<id>"; an empty waba_id
  # is every WABA of this account in this Region. modules/templates derives
  # both the same way, and a test keeps the two copies equal.
  phone_number_arn = startswith(var.phone_number_id, "arn:") ? var.phone_number_id : "arn:aws:social-messaging:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:phone-number-id/${trimprefix(var.phone_number_id, "phone-number-id-")}"
  waba_arn = (
    var.waba_id == "" ? "arn:aws:social-messaging:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:waba/*" :
    startswith(var.waba_id, "arn:") ? var.waba_id :
    "arn:aws:social-messaging:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:waba/${trimprefix(var.waba_id, "waba-")}"
  )

  # Deterministic AgentCore Runtime ARNs for this stack. The runtime is
  # named "${env}_${project}_runtime" (see modules/runtime), and AgentCore
  # appends a generated suffix to the runtime id — hence the trailing "-*".
  # Runtime names allow no "-", so the "-*" starts right after this stack's
  # runtime name and matches only its generated id.
  # Constructed by name (not module.runtime.runtime_arn) to avoid a dependency
  # cycle: the runtime consumes these execution roles, so it is created after.
  #
  # InvokeAgentRuntime authorizes against both the `runtime` resource and its
  # `runtime-endpoint` sub-resource (arn:...:runtime/{id}/runtime-endpoint/{name}),
  # per the AWS Service Reference — so both ARN shapes are granted, otherwise an
  # endpoint-qualified invoke (e.g. the DEFAULT endpoint) would be denied.
  runtime_name_prefix = "${var.environment}_${replace(var.project_name, "-", "_")}_runtime"
  stack_runtime_arns = [
    "arn:aws:bedrock-agentcore:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:runtime/${local.runtime_name_prefix}-*",
    "arn:aws:bedrock-agentcore:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:runtime/${local.runtime_name_prefix}-*/runtime-endpoint/*",
  ]

  # Key roots the agent runtime writes under MEDIA_PREFIX in the media bucket:
  # voice/ (voice-reply) and images/ (generate-image), the same keys the
  # recipes and the personal-assistant tools build. A project tool that stores
  # objects anywhere else needs its root added here (there is no IAM extension
  # variable; see AGENTS.md).
  agent_media_roots = ["voice", "images"]

  # Every SMART stack names its functions <env>-<project>-<name> and its runtime
  # <env>_<project>_runtime, and environment is dev, test or prod in
  # this root (variables.tf) and staging in the admin console's, so these patterns match every SMART stack and admin console
  # in the account, in any Region, and few names a project would choose for its
  # own functions or runtimes. The runtime role's Denies use them.
  #
  # A notification function is denied unqualified only. An invoke through an
  # alias that names $LATEST is authorized against the function's :$LATEST
  # ARN, so a Deny there, or at :*, refuses the runtime alias too. The handler
  # checks a grant on every qualified invocation, $LATEST included
  # (handlers/notification.py), so the unqualified function, the one
  # invocation that skips the grant, is what the role must not invoke.
  #
  # staging is in the list because the admin console's root accepts it
  # (socialagent-admin-console/infra-terraform/variables.tf) next to the stack
  # root's dev, test and prod; tests/test_terraform_hardening.py keeps the
  # list equal to the union of the two roots' validations.
  smart_environments = ["dev", "test", "staging", "prod"]
  smart_function_arns = flatten([
    for env in local.smart_environments : [
      [
        for name in ["webhook", "event", "scheduler", "event-authorizer", "api"] : [
          "arn:aws:lambda:*:${data.aws_caller_identity.current.account_id}:function:${env}-*-${name}",
          "arn:aws:lambda:*:${data.aws_caller_identity.current.account_id}:function:${env}-*-${name}:*",
        ]
      ],
      "arn:aws:lambda:*:${data.aws_caller_identity.current.account_id}:function:${env}-*-notification",
    ]
  ])

  # Roles and topics any SMART stack names <env>-<project>-...: the runtime may
  # pass none of the roles to a service and publish to none of the topics, the
  # inbound <prefix>-whatsapp topic and a shared one included, so the runtime
  # publishes none of the inbound messages the webhook answers.
  smart_role_arns = [
    for env in local.smart_environments :
    "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${env}-*"
  ]
  smart_topic_arns = concat(
    [
      for env in local.smart_environments :
      "arn:aws:sns:*:${data.aws_caller_identity.current.account_id}:${env}-*"
    ],
    var.shared_sns_topic_arn == "" ? [] : [var.shared_sns_topic_arn],
  )

  # This stack's own functions (every alias) and IAM resources: the runtime may
  # change none of them, whatever a project Allow grants, so every other Deny
  # here and the notification Lambda's grant check stay as Terraform set them.
  stack_function_arns = [
    "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-*",
    "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-*:*",
  ]
  # The policy ARN is here so the runtime cannot publish a new default version
  # of agentcore_stack_denies with no statements.
  stack_iam_arns = [
    "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/${local.prefix}-*",
    "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/${local.prefix}-*",
  ]

  # The alias the runtime invokes the notification Lambda through
  # (aws_lambda_alias.notification_runtime in modules/lambdas), built by name
  # because the Lambdas are created after this role.
  notification_runtime_alias_arn = "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-notification:runtime"
  smart_runtime_arns = flatten([
    for env in local.smart_environments : [
      "arn:aws:bedrock-agentcore:*:${data.aws_caller_identity.current.account_id}:runtime/${env}_*_runtime-*",
      "arn:aws:bedrock-agentcore:*:${data.aws_caller_identity.current.account_id}:runtime/${env}_*_runtime-*/runtime-endpoint/*",
    ]
  ])
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

# =============================================================================
# LAMBDA EXECUTION ROLE (webhook handler — invokes AgentCore Runtime)
# =============================================================================

resource "aws_iam_role" "lambda_execution" {
  name = "${local.prefix}-lambda-execution"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "lambda_xray" {
  role       = aws_iam_role.lambda_execution.name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

resource "aws_iam_role_policy" "lambda_custom" {
  name = "${local.prefix}-lambda-custom"
  role = aws_iam_role.lambda_execution.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      # The webhook function's own log group, which modules/lambdas creates
      # before the function with its retention: Lambda writes the function's
      # streams with these two actions. No logs:CreateLogGroup, so Lambda
      # never creates a group without that retention.
      [{
        Sid      = "LambdaLogs"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = ["arn:aws:logs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/${local.prefix}-webhook:*"]
      }],
      # S3 access for conversation logs. When s3_key_prefix is set (shared bucket),
      # scope IAM to that prefix. Otherwise grant full bucket access (per-stack bucket).
      length(var.s3_bucket_arns) > 0 ? [
        {
          Sid    = "S3Access"
          Effect = "Allow"
          Action = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
          Resource = var.s3_key_prefix != "" ? [
            for arn in var.s3_bucket_arns : "${arn}/${var.s3_key_prefix}/*"
            ] : [
            for arn in var.s3_bucket_arns : "${arn}/*"
          ]
          Condition = {}
        },
        {
          Sid      = "S3ListBucket"
          Effect   = "Allow"
          Action   = ["s3:ListBucket"]
          Resource = var.s3_bucket_arns
          Condition = var.s3_key_prefix != "" ? {
            StringLike = {
              "s3:prefix" = ["${var.s3_key_prefix}/*"]
            }
          } : {}
        }
      ] : [],
      # Invoke AgentCore Runtime. Scoped to this stack's runtime ARN rather
      # than account-wide runtime/*, blocking cross-stack agent invocation.
      [{
        Sid      = "InvokeAgentCoreRuntime"
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:InvokeAgentRuntime"]
        Resource = local.stack_runtime_arns
      }],
      # Memory write (webhook writes rich message memory text). Scoped to this
      # stack's memory ARN rather than account-wide memory/*. The Lambda layer
      # only creates events (memory/writer.py).
      [{
        Sid      = "MemoryWrite"
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:CreateEvent"]
        Resource = var.memory_arn
      }],
      # Bedrock model invocation (image vision in webhook)
      [{
        Sid    = "BedrockInvokeModel"
        Effect = "Allow"
        Action = ["bedrock:InvokeModel"]
        # The same three resource kinds as the agent role's BedrockModelInvocation:
        # one MODEL_ID moves both, so an application inference profile that works
        # for the agent must work for the webhook's image and PDF calls too.
        Resource = [
          "arn:aws:bedrock:*::foundation-model/*",
          "arn:aws:bedrock:*:${data.aws_caller_identity.current.account_id}:inference-profile/*",
          "arn:aws:bedrock:*:${data.aws_caller_identity.current.account_id}:application-inference-profile/*",
        ]
      }],
      # The guardrail on those calls: Converse with a guardrailConfig needs
      # ApplyGuardrail on it. The webhook names only the guardrail the root
      # gives it, the agent's, so the grant is on that ARN alone, and absent
      # when there is none.
      var.guardrail_arn != "" ? [{
        Sid      = "BedrockApplyGuardrail"
        Effect   = "Allow"
        Action   = ["bedrock:ApplyGuardrail"]
        Resource = var.guardrail_arn
      }] : [],
      # EUM Social send, from this stack's number only
      var.phone_number_id != "" ? [{
        Sid      = "EUMSocialSend"
        Effect   = "Allow"
        Action   = ["social-messaging:SendWhatsAppMessage", "social-messaging:GetWhatsAppMessageMedia", "social-messaging:PostWhatsAppMessageMedia"]
        Resource = local.phone_number_arn
      }] : [],
      # Grants for the agent turns this Lambda starts (invoke_runtime).
      [{
        Sid      = "RecipientGrantMint"
        Effect   = "Allow"
        Action   = ["kms:Encrypt"]
        Resource = var.recipient_grant_key_arn
        Condition = {
          StringEquals = { "kms:EncryptionContext:socialagent:purpose" = "recipient-grant" }
        }
      }],
      # The key that names each user's runtime session
      # (socialagent.runtime_session), read once per cold start.
      [{
        Sid      = "RuntimeSessionKey"
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = var.runtime_session_key_secret_arn
      }],
      # The webhook sends the templates an agent turn queues. Every template
      # send first checks that Meta approved the template (EUMSocialProvider
      # .send_template), as EUM Social accepts one that is not and WhatsApp
      # drops it later: the number's WABA, then the WABA's templates. Each
      # action is authorized on one resource type, so each gets a statement on
      # that type alone: the stack's number, and the WABA in whatsapp.waba_id
      # (every WABA of this account in this Region when it is empty). A
      # waba_id that is not the number's WABA denies the listing, and the
      # check then lets the send out unchecked.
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
      # Invoke notification Lambda
      [{
        Sid      = "InvokeNotificationService"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = "arn:aws:lambda:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:function:${local.prefix}-notification"
      }],
      # Transcription (conditional)
      var.enable_transcription ? [
        {
          Sid    = "TranscribeAccess"
          Effect = "Allow"
          Action = [
            "transcribe:StartTranscriptionJob",
            "transcribe:GetTranscriptionJob",
            "transcribe:DeleteTranscriptionJob",
          ]
          Resource = "*"
        },
        {
          Sid      = "TranscriptionS3"
          Effect   = "Allow"
          Action   = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
          Resource = var.s3_key_prefix != "" ? "${var.transcription_bucket_arn}/${var.s3_key_prefix}/*" : "${var.transcription_bucket_arn}/*"
        },
      ] : [],
      # DLQ: the webhook function's dead_letter_config target (modules/lambdas)
      [{
        Sid      = "DLQSendMessage"
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = "arn:aws:sqs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:${local.prefix}-webhook-dlq"
      }],
      # State-table access for the webhook Lambda. Required whenever the state
      # table is enabled — NOT gated on buffering — because the per-user rate
      # limiter (UpdateItem/PutItem atomic counter) runs here independently of
      # debounce. The message buffer reuses the same actions (atomic counter,
      # append, query, clear) when enabled.
      var.enable_state_table && var.state_table_arn != "" ? [{
        Sid    = "DynamoDBStateAccess"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
          "dynamodb:Query", "dynamodb:BatchWriteItem",
        ]
        Resource = var.state_table_arn
      }] : [],
      # Message buffer: SQS queue (enqueue delayed flush + consume it)
      var.message_buffering_enabled && var.enable_state_table ? [{
        Sid    = "MessageBufferQueue"
        Effect = "Allow"
        Action = [
          "sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes",
        ]
        Resource = "arn:aws:sqs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:${local.prefix}-message-buffer"
      }] : [],
    )
  })
}

# =============================================================================
# AGENTCORE RUNTIME ROLE
# =============================================================================

resource "aws_iam_role" "agentcore_runtime" {
  name = "${local.prefix}-agentcore-runtime"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AssumeRolePolicy"
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:bedrock-agentcore:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:*" }
      }
    }]
  })
}

# What AgentCore itself needs from the execution role: a workload access token
# for this stack's runtime identity. Everything else the runtime does is granted
# by name in agentcore_custom below, Memory included, so agent code (and every
# package it imports) gets no bedrock-agentcore wildcard.
#
# The Denies hold even when a project adds a broad Allow to agentcore_custom:
# no EUM Social call (sends go through the notification Lambda), no invoke of
# any SMART stack's webhook, event, scheduler, authorizer or admin console
# function, nor of a notification function unqualified, where a send needs no
# grant, no invoke of any SMART runtime, this one included, and no use of the
# recipient grant key. aws_iam_policy.agentcore_stack_denies adds the
# Denies of direct schedules, passing a role, publishing to a SMART stack's
# topic and changing this stack's own Lambdas and IAM roles. A project's own Lambda or runtime stays reachable
# through its own Allow unless its name matches local.smart_function_arns or
# local.smart_runtime_arns (<env>-*-{webhook,event,scheduler,event-authorizer,
# api,notification}, <env>_*_runtime-*).
resource "aws_iam_role_policy" "agentcore_platform" {
  name = "${local.prefix}-agentcore-platform"
  role = aws_iam_role.agentcore_runtime.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "WorkloadAccessToken"
        Effect = "Allow"
        Action = [
          "bedrock-agentcore:GetWorkloadAccessToken",
          "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
        ]
        Resource = [
          "arn:aws:bedrock-agentcore:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:workload-identity-directory/default",
          "arn:aws:bedrock-agentcore:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:workload-identity-directory/default/workload-identity/${local.runtime_name_prefix}-*",
        ]
      },
      # The runtime never acts for a specific end user, so it gets no
      # GetWorkloadAccessTokenForUserId.
      {
        Sid      = "DenyWorkloadTokenForUser"
        Effect   = "Deny"
        Action   = ["bedrock-agentcore:GetWorkloadAccessTokenForUserId"]
        Resource = "*"
      },
      {
        Sid      = "DenyInvokeSmartRuntimes"
        Effect   = "Deny"
        Action   = ["bedrock-agentcore:InvokeAgentRuntime*"]
        Resource = local.smart_runtime_arns
      },
      {
        Sid      = "DenySocialMessaging"
        Effect   = "Deny"
        Action   = ["social-messaging:*"]
        Resource = "*"
      },
      {
        Sid      = "DenyInvokeSmartLambdas"
        Effect   = "Deny"
        Action   = ["lambda:InvokeFunction", "lambda:InvokeAsync"]
        Resource = local.smart_function_arns
      },
      # The runtime carries the grant of its turn and never mints one.
      {
        Sid      = "DenyRecipientGrantKey"
        Effect   = "Deny"
        Action   = ["kms:*"]
        Resource = var.recipient_grant_key_arn
      },
    ]
  })
}

# The Denies that hold the runtime to the notification Lambda's grant check and
# keep that check as Terraform set it: no direct schedule, no SMART stack's role
# passed to a service, no publish to a SMART stack's topic, and no change to
# this stack's own Lambdas or IAM roles. They are a managed policy because the
# inline policies of a role share a 10,240-character limit that
# agentcore_platform and a project's agentcore_custom already use; a managed
# policy has its own 6,144, and a Deny in it holds over any Allow in the inline
# ones.
resource "aws_iam_policy" "agentcore_stack_denies" {
  name = "${local.prefix}-agentcore-stack-denies"
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      # The notification Lambda's schedule op creates every agent schedule (it
      # checks the cap and the recipient's grant), so the runtime creates none
      # itself and passes no SMART stack's role to a service, whatever a
      # project Allow grants.
      {
        Sid      = "DenyDirectSchedules"
        Effect   = "Deny"
        Action   = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule"]
        Resource = "*"
      },
      {
        Sid      = "DenyPassSmartRoles"
        Effect   = "Deny"
        Action   = ["iam:PassRole"]
        Resource = local.smart_role_arns
      },
      # No publish to a SMART topic, so the runtime publishes none of the
      # inbound messages the webhook answers.
      {
        Sid      = "DenyPublishSmartTopics"
        Effect   = "Deny"
        Action   = ["sns:Publish"]
        Resource = local.smart_topic_arns
      },
      {
        Sid    = "DenyManageStackLambdas"
        Effect = "Deny"
        # Everything but invoking and reading: a list of the write verbs would
        # cost policy characters the 10,240 limit leaves little room for. The
        # runtime invokes the notification alias, which an Allow, not this
        # Deny's NotAction, grants.
        NotAction = ["lambda:Get*", "lambda:InvokeFunction", "lambda:List*"]
        Resource  = local.stack_function_arns
      },
      {
        Sid       = "DenyWriteStackIam"
        Effect    = "Deny"
        NotAction = ["iam:Get*", "iam:List*"]
        Resource  = local.stack_iam_arns
      },
    ]
  })
}

resource "aws_iam_role_policy_attachment" "agentcore_stack_denies" {
  role       = aws_iam_role.agentcore_runtime.name
  policy_arn = aws_iam_policy.agentcore_stack_denies.arn
}

resource "aws_iam_role_policy" "agentcore_custom" {
  name = "${local.prefix}-agentcore-custom"
  role = aws_iam_role.agentcore_runtime.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      # ECR access
      [{
        Sid    = "ECRImageAccess"
        Effect = "Allow"
        Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"]
        # The exact repository name modules/runtime creates.
        Resource = "arn:aws:ecr:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:repository/${local.prefix}-agent"
      }],
      [{
        Sid      = "ECRTokenAccess"
        Effect   = "Allow"
        Action   = ["ecr:GetAuthorizationToken"]
        Resource = "*"
      }],
      # S3 agent code access (zip mode)
      [{
        Sid    = "S3AgentCodeAccess"
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:GetBucketLocation"]
        Resource = [
          "arn:aws:s3:::${local.prefix}-agent-code-${data.aws_caller_identity.current.account_id}",
          "arn:aws:s3:::${local.prefix}-agent-code-${data.aws_caller_identity.current.account_id}/*",
        ]
      }],
      # Bedrock model invocation. Scoped to foundation models + inference profiles:
      # the account-wide `:*` previously also covered custom models, agents,
      # and knowledge bases in the account, which the runtime never invokes.
      [{
        Sid    = "BedrockModelInvocation"
        Effect = "Allow"
        Action = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
        Resource = [
          "arn:aws:bedrock:*::foundation-model/*",
          "arn:aws:bedrock:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:inference-profile/*",
          "arn:aws:bedrock:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:application-inference-profile/*",
        ]
      }],
      # Polly TTS (voice reply tool)
      [{
        Sid      = "PollyTTS"
        Effect   = "Allow"
        Action   = ["polly:SynthesizeSpeech"]
        Resource = "*"
      }],
      # Agent-generated media. Only the media bucket, and only the roots the
      # agent tools write. s3_bucket_arns holds the audit-trails bucket too, and
      # in shared-bucket mode it is the account-wide bucket, so `${arn}/*` let a
      # prompt-injected agent read and overwrite every stack's objects and this
      # stack's audit trails. The prefix alone would not close that: shared-mode
      # audit trails live under it, at <prefix>/audit-trails/. GetObject backs
      # generate-image's presigned-URL fallback.
      var.media_bucket_arn != "" ? [{
        Sid    = "S3MediaAccess"
        Effect = "Allow"
        Action = ["s3:PutObject", "s3:GetObject"]
        Resource = [
          for root in local.agent_media_roots :
          var.s3_key_prefix != "" ? "${var.media_bucket_arn}/${var.s3_key_prefix}/${root}/*" : "${var.media_bucket_arn}/${root}/*"
        ]
      }] : [],
      # Inbound attachments the webhook staged for this turn: read only, one
      # prefix, and only when the feature is on. The agent never writes here.
      var.media_bucket_arn != "" && var.enable_inbound_attachments ? [{
        Sid      = "S3InboundAttachments"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = var.s3_key_prefix != "" ? "${var.media_bucket_arn}/${var.s3_key_prefix}/media/inbound/*" : "${var.media_bucket_arn}/media/inbound/*"
      }] : [],
      # CloudWatch logs: this runtime's log groups, <runtime id>-<endpoint>.
      [{
        Sid    = "CloudWatchLogs"
        Effect = "Allow"
        Action = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
        Resource = [
          "arn:aws:logs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/runtimes/${local.runtime_name_prefix}-*",
          "arn:aws:logs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/runtimes/${local.runtime_name_prefix}-*:log-stream:*",
        ]
      }],
      # DescribeLogGroups lists groups, so it cannot be scoped to one prefix the
      # way the writes are; it keeps the AgentCore runtimes path.
      [{
        Sid      = "CloudWatchDescribeLogGroups"
        Effect   = "Allow"
        Action   = ["logs:DescribeLogGroups"]
        Resource = "arn:aws:logs:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*"
      }],
      # X-Ray
      [{
        Sid      = "XRayTracing"
        Effect   = "Allow"
        Action   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"]
        Resource = "*"
      }],
      # CloudWatch metrics
      [{
        Sid       = "CloudWatchMetrics"
        Effect    = "Allow"
        Action    = ["cloudwatch:PutMetricData"]
        Resource  = "*"
        Condition = { StringEquals = { "cloudwatch:namespace" = "bedrock-agentcore" } }
      }],
      # Memory access. DeleteEvent: the Strands session manager deletes an
      # event when it migrates a legacy session and when a guardrail redacts a
      # stored message.
      [{
        Sid    = "MemoryAccess"
        Effect = "Allow"
        Action = [
          "bedrock-agentcore:CreateEvent", "bedrock-agentcore:GetEvent",
          "bedrock-agentcore:ListEvents", "bedrock-agentcore:DeleteEvent",
          "bedrock-agentcore:GetLastKTurns",
          "bedrock-agentcore:SearchMemory", "bedrock-agentcore:RetrieveMemoryRecords",
        ]
        Resource = [var.memory_arn]
      }],
      # Invoke notification Lambda (from agent tools), only through its runtime
      # alias, where every send needs the turn's grant.
      [{
        Sid      = "InvokeNotificationLambda"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = local.notification_runtime_alias_arn
      }],
      # Scheduler (from agent tools): list, read and cancel. scheduler.schedule
      # asks the notification Lambda's schedule op, which creates the schedule
      # with its own role. ListSchedules takes no resource type, so "*" is its
      # only form. It returns each schedule's name, state and target ARN, not
      # its input, which GetSchedule reads on this stack's names only.
      [{
        Sid      = "SchedulerManage"
        Effect   = "Allow"
        Action   = ["scheduler:DeleteSchedule", "scheduler:GetSchedule"]
        Resource = "arn:aws:scheduler:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:schedule/default/${local.prefix}-*"
        },
        {
          Sid      = "SchedulerList"
          Effect   = "Allow"
          Action   = ["scheduler:ListSchedules"]
          Resource = "*"
      }],
      # Every guardrail in the stack's account and Region, not only the one
      # the root sets in the runtime's BEDROCK_GUARDRAIL_ID (the stack's, or
      # the one terraform.guardrail names): agent code can name a guardrail
      # itself, and scoped to that one, every model call of such an agent would
      # be denied. The webhook names only that one, so its grant is narrower.
      [{
        Sid      = "BedrockGuardrails"
        Effect   = "Allow"
        Action   = ["bedrock:ApplyGuardrail"]
        Resource = "arn:aws:bedrock:${data.aws_region.current.id}:${data.aws_caller_identity.current.account_id}:guardrail/*"
      }],
      # State table (conditional)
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
        # Only user partitions, whose key is the E.164 phone: the message
        # buffer (buf#), the schedule firing records (_schedule#) and the rate
        # limiter (_ratelimit#) belong to the Lambdas. ForAllValues is true when
        # a request has no key, so Null keeps one without a key out.
        Condition = {
          "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["+*"] }
          Null                      = { "dynamodb:LeadingKeys" = "false" }
        }
      }] : [],
      # The same boundary as Denies, so a project's broad dynamodb Allow in
      # this policy cannot widen it. ForAnyValue: one non-user key in a batch
      # (LeadingKeys holds every item's) or in a transaction (each item is
      # authorized as its own action) is enough. Null: a request with no
      # partition key at all, such as Scan or an unkeyed PartiQL statement.
      var.enable_state_table && var.state_table_arn != "" ? [{
        Sid       = "DenyStateNonUserPartitions"
        Effect    = "Deny"
        Action    = ["dynamodb:*"]
        Resource  = [var.state_table_arn, "${var.state_table_arn}/index/*"]
        Condition = { "ForAnyValue:StringNotLike" = { "dynamodb:LeadingKeys" = ["+*"] } }
      }] : [],
      var.enable_state_table && var.state_table_arn != "" ? [{
        Sid       = "DenyStateWithoutPartitionKey"
        Effect    = "Deny"
        Action    = ["dynamodb:*"]
        Resource  = [var.state_table_arn, "${var.state_table_arn}/index/*"]
        Condition = { Null = { "dynamodb:LeadingKeys" = "true" } }
      }] : [],
    )
  })
}

# =============================================================================
# Outputs
# =============================================================================

output "lambda_execution_role_arn" {
  value = aws_iam_role.lambda_execution.arn
}

output "lambda_execution_role_id" {
  value = aws_iam_role.lambda_execution.name
}

output "agentcore_runtime_role_arn" {
  value = aws_iam_role.agentcore_runtime.arn
}

output "agentcore_runtime_role_id" {
  value = aws_iam_role.agentcore_runtime.name
}

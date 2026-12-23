# Comprehensive Threat Model Report

## Table of Contents

1. [Executive Summary](#executive-summary)
2. [Business Context](#business-context)
3. [System Architecture](#system-architecture)
4. [Threat Actors](#threat-actors)
5. [Trust Boundaries](#trust-boundaries)
6. [Assets and Flows](#assets-and-flows)
7. [Threats](#threats)
8. [Mitigations](#mitigations)
9. [Assumptions](#assumptions)

## Executive Summary

Social Messaging Agent Runtime Toolkit (SMART) is a Python SDK/framework that connects WhatsApp messaging to AI agents hosted on Amazon Bedrock AgentCore Runtime. It provides a two-layer architecture: a Lambda control layer (4 functions: webhook, notification, event, scheduler) that handles WhatsApp message ingestion via AWS End User Messaging Social, and an Agent Runtime package that runs inside AgentCore containers alongside developer agent code. The system supports inbound/outbound messaging, media transcription (Amazon Transcribe), voice synthesis (Amazon Polly), scheduled messages (EventBridge), external event ingestion (API Gateway), per-user state (DynamoDB), conversation memory (AgentCore Memory), and content safety (Bedrock Guardrails). An admin console (React/Amplify/Cognito) provides management capabilities. The toolkit is designed as a reusable open-source toolkit for deployers building conversational AI on WhatsApp.

### Key Statistics

- **Total Threats**: 20
- **Total Mitigations**: 36
- **Total Assumptions**: 31
- **System Components**: 39
- **Assets**: 23
- **Threat Actors**: 13

## Business Context

**Description**: Social Messaging Agent Runtime Toolkit (SMART) is a Python SDK/framework that connects WhatsApp messaging to AI agents hosted on Amazon Bedrock AgentCore Runtime. It provides a two-layer architecture: a Lambda control layer (4 functions: webhook, notification, event, scheduler) that handles WhatsApp message ingestion via AWS End User Messaging Social, and an Agent Runtime package that runs inside AgentCore containers alongside developer agent code. The system supports inbound/outbound messaging, media transcription (Amazon Transcribe), voice synthesis (Amazon Polly), scheduled messages (EventBridge), external event ingestion (API Gateway), per-user state (DynamoDB), conversation memory (AgentCore Memory), and content safety (Bedrock Guardrails). An admin console (React/Amplify/Cognito) provides management capabilities. The toolkit is designed as a reusable open-source toolkit for deployers building conversational AI on WhatsApp.

### Business Features

- **Industry Sector**: Technology
- **Geographic Scope**: Global
- **Data sensitivity and regulatory requirements**: Deployers must assess their own data-sensitivity and regulatory requirements. This project makes no compliance claims.
- **System Criticality**: High
- **Financial Impact**: High
- **Authentication Requirement**: MFA
- **Deployment Environment**: Cloud-Public
- **Integration Complexity**: Complex

## System Architecture

### Components

| ID | Name | Type | Service Provider | Description |
|---|---|---|---|---|
| C001 | AWS End User Messaging Social | Network | AWS | AWS managed service bridging Meta WhatsApp API to SNS topics for inbound/outbound messaging |
| C002 | Inbound SNS Topic | Network | AWS | SNS topic receiving inbound WhatsApp messages from EUM Social (TLS in transit; unencrypted at rest by default, because EUM Social cannot use the AWS-managed SNS key; `sns_kms_key_arn` encrypts it with a customer-managed CMK — accepted risk until it is set) |
| C003 | Webhook Lambda | Compute | AWS | Parses inbound WhatsApp messages, validates SNS signatures, invokes AgentCore Runtime, sends responses via EUM Social; with message buffering on, also consumes the buffer queue (C035); before each agent turn, mints a recipient grant for the sender's phone and passes it in the payload as `socialagent.grant` (M36) |
| C004 | Notification Lambda | Compute | AWS | Sends outbound WhatsApp messages (templates, text, media) via EUM Social, and creates the agent's schedules (`schedule` op, M7, M24). EventBridge Scheduler and the admin console invoke the function itself, unqualified, as the webhook and event handler roles may. The agent runtime invokes its `runtime` alias, where, as on any qualified invoke, every send, typing indicator and schedule request needs a recipient grant for its phone (M36); `upload_media` and `health_check` need none |
| C005 | Event Lambda | Compute | AWS | Handles external system events (CRM, e-commerce webhooks) and triggers agent or notification responses; its role, which the scheduler Lambda shares, may mint recipient grants for a project handler that starts an agent turn (`invoke_runtime`, M36), and the SDK's own event handling starts none |
| C006 | Scheduler Lambda | Compute | AWS | Executes scheduled/recurring message delivery triggered by EventBridge Scheduler; mints a recipient grant for each agent turn a schedule handler starts, with the source the handler passes as `grant_source`, by default `scheduled` for a session id that starts `scheduled-task-` (personal-assistant's `invoke_agent` turns) and `conversation` otherwise (M7, M36) |
| C007 | Amazon Bedrock AgentCore Runtime | Compute | AWS | Hosts AI agent containers (Docker/zip), processes prompts, returns structured responses with outbound messages; reaches the Notification Lambda through its `runtime` alias, carrying the recipient grant of the turn it serves (`record_turn`, which `create_session_manager` and `create_memory_client` call; a custom agent that uses neither calls it once per turn). Its role is denied EUM Social, the SMART Lambdas but a notification function at a qualifier, where a send needs a grant, every SMART runtime and the grant key (M13) |
| C008 | Amazon Bedrock Guardrails | Security | AWS | Content safety filtering: hate, violence, PII blocking, prompt attack detection, and the topic denials a project configures (none by default). Content, prompt-attack and topic filters (Classic tier) and the profanity filter support English, French and Spanish only, PII filters 17 languages; ineffective in any other language (M8) |
| C009 | Amazon Bedrock AgentCore Memory | Storage | AWS | Managed conversation history persistence with configurable expiry (default 7 days) |
| C010 | API Gateway (Events) | Network | AWS | Regional REST API endpoint at POST /events for external system webhook ingestion, protected by API key and custom authorizer |
| C011 | Event API Authorizer Lambda | Security | AWS | Custom authorizer validating x-webhook-secret header using constant-time comparison against Secrets Manager value |
| C012 | Events SNS Topic | Network | AWS | SNS topic encrypted with the AWS-managed SNS key, decoupling API Gateway from Event Lambda |
| C013 | S3 Conversation Logs | Storage | AWS | Stores inbound media (EUM Social's download copies, and with `enable_inbound_attachments` the images and documents staged for the agent under `media/inbound/`), transcription temp files and the agent's outbound voice notes and images; versioned, objects expire after 90 days and deleted or expired versions are removed 30 days later, both after 1 day under `media/inbound/` (M14), SSE-S3, server access logging configured, public access blocked |
| C014 | S3 Audit Trails | Storage | AWS | Versioned bucket for CloudTrail logs, Bedrock invocation logs (metadata only) and the per-stack media bucket's S3 server access logs (M14), SSE-S3, denies insecure transport |
| C015 | DynamoDB State Table | Storage | AWS | Optional per-user key-value state store partitioned by phone number with TTL, encrypted with the AWS-managed DynamoDB key; also holds the rate limiter's counters (`_ratelimit#`), the firing records of scheduled runs (`_schedule#`), the notification Lambda's 90-second per-user schedule-cap leases (`_schedlock#`, TTL) and, with buffering on, buffered message text (`buf#`). The runtime role reaches only user partitions, whose key is the E.164 phone, and every user's (M13) |
| C016 | AWS KMS | Security | AWS | AWS-managed keys encrypting DynamoDB, Secrets Manager and the events SNS topic, plus the admin console's own CMK, and the stack's recipient grant key (`aws_kms_key.recipient_grant`, M36). The grant key is a customer-managed symmetric key (`SYMMETRIC_DEFAULT`, `ENCRYPT_DECRYPT`). It seals recipient grants and encrypts no stored data. The webhook and event handler roles may `kms:Encrypt` with it and the notification role `kms:Decrypt`, each only with the encryption context `socialagent:purpose = recipient-grant`, and the runtime role is denied every KMS action on it. Whatever IAM allows, its key policy denies `Encrypt`, `ReEncrypt*` and `GenerateDataKey*` to every principal but those two minting roles and any in `recipient_grant_test_minter_arns`, `Decrypt` to every principal but the notification role, and `CreateGrant` to every principal, since the stack uses no KMS grants on the key; every other action, key management included, it leaves to IAM through the account root. The key rotates automatically, which keeps its ARN, and has a 30-day deletion window. S3 (SSE-S3), SQS (SSE-SQS) and stack CloudWatch Logs (service default) use no KMS key, and the inbound and alarm SNS topics (C002, C039) no server-side encryption unless `sns_kms_key_arn` is set; a customer-managed key for data at rest is deferred to prod (accepted risk) |
| C017 | AWS Secrets Manager | Security | AWS | Stores event API webhook secrets and other sensitive config, KMS-encrypted with 7-day recovery window |
| C018 | Amazon Cognito | Security | AWS | User pool for Admin Console authentication with email login, TOTP MFA required, min 12-char password, sign-up disabled |
| C019 | SQS Dead Letter Queues | Network | AWS | DLQs for each Lambda function with 14-day retention for failed message inspection, SSE-SQS |
| C020 | Amazon ECR | Storage | AWS | Container registry for agent Docker images, scan-on-push enabled, lifecycle policy keeps last 5 images |
| C021 | Amazon Bedrock Foundation Model | Compute | AWS | Foundation model invoked by agent for natural language understanding and generation |
| C022 | EventBridge Scheduler | Serverless | AWS | Manages one-shot and recurring schedules that invoke the Scheduler/Notification Lambda. The notification Lambda's `schedule` op creates the agent's (M7, M24), and event and scheduler handlers create their own (`EventContext.schedule`); the agent runtime lists, reads and cancels schedules, which the SDK limits to the turn's user (M24) and the role does not, and creates none: a Deny of `scheduler:CreateSchedule`, `UpdateSchedule` and `iam:PassRole` holds against any project Allow (M13) |
| C023 | Amazon Transcribe | Compute | AWS | Transcribes voice notes/audio messages to text with auto language detection |
| C024 | Amazon Polly | Compute | AWS | Text-to-speech synthesis for voice reply agent tool |
| C025 | Admin Console (React) | Compute | AWS | React/TypeScript frontend using Cloudscape Design System for managing stacks, conversations, events, schedules, templates, state; renders end-user message text HTML-escaped and never puts it unencoded in a request path (M35) |
| C026 | CloudWatch | Analytics | AWS | Logs (30-day retention for the Lambda and API Gateway logs and for the agent runtime's log group, which AgentCore creates and the stack sets the retention of), metrics, alarms (Lambda errors, webhook P95 duration, agent runtime errors and throttles, guardrail interventions) that notify through the alarm topic (C039), dashboards |
| C027 | AWS X-Ray | Analytics | AWS | Distributed tracing in Active mode on all Lambda functions, and the agent runtime's spans; with `enable_transaction_search` (default `true`) the stack sends every X-Ray span in the account and Region to CloudWatch Logs, and a destroy leaves that setting on |
| C028 | AWS CloudTrail | Analytics | AWS | Data events for the stack's Bedrock model invocations in its Region, with log file validation enabled |
| C029 | AWS CodeBuild | Compute | AWS | Builds ARM64 Docker images and pushes to ECR for AgentCore Runtime deployment |
| C030 | WhatsApp User | Other | Other | End user communicating via WhatsApp mobile/web client (Meta platform) |
| C031 | Meta WhatsApp Cloud API | Other | Other | Meta's WhatsApp Business Platform that routes messages to/from AWS EUM Social |
| C032 | External Systems (CRM/E-commerce) | Other | Other | External business systems sending webhook events to the Event API for triggering agent interactions |
| C033 | Deployment Metrics Marker Stack | Other | AWS | CloudFormation stack whose only purpose is to carry the opaque tracking code in its description; holds one free SSM Standard parameter and nothing else, and no other resource depends on it (opt out with `enable_deployment_metrics = false`) |
| C034 | AWS Deployment Metrics | Analytics | AWS | AWS-side consumer that counts deployments by reading tracking codes out of CloudFormation stack descriptions; outside the deploying account and never contacted by it |
| C035 | Message Buffer Queue | Network | AWS | Optional (`message_buffering_enabled`) SQS queue with a DLQ, SSE-SQS: the webhook sends it a delayed flush (`{phone, seq}`) and it delivers the flush back to the webhook; the buffered text waits in the state table |
| C036 | SMART CLI | Other | Other | `socialagent` on the deployer's workstation: `bootstrap`, `deploy` and `destroy` run Terraform and `secrets set` writes secret values, all with the deployer's own AWS credentials; with a current vendored runtime, `dev` keeps its local state, inbox and conversation sessions in an owner-only directory under the temp dir (0700, files 0600) and refuses one that is a symlink or belongs to another user; `deploy` and `dev` also warn when the vendored runtime creates schedules itself, because the stack refuses that copy's schedules and direct sends (M36) |
| C037 | Terraform State Backend | Storage | AWS | Per-stage S3 bucket (versioned, SSE-S3, public access blocked) and DynamoDB lock table created by `socialagent bootstrap` |
| C038 | Admin Console API | Compute | AWS | API Gateway HTTP API with a Cognito JWT authorizer in front of one backend Lambda that authorizes every route by Cognito group (M30), reads the stack registry in S3, keeps settings in a DynamoDB table encrypted with the console's CMK, and acts on registered stacks |
| C039 | Alarm SNS Topic | Network | AWS | SNS topic the stack's CloudWatch alarms publish to, delivered by email to the optional `alarm_email` subscription once it is confirmed. Carries alarm metadata only (alarm name, state, reason, metric and dimensions such as a function name or the runtime's ARN), no message text or phone numbers. Unencrypted at rest by default, like C002, because CloudWatch cannot use the AWS-managed SNS key; `sns_kms_key_arn` encrypts it and C002 with one customer-managed CMK — accepted risk until it is set |

### Connections

| ID | Source | Destination | Protocol | Port | Encrypted | Description |
|---|---|---|---|---|---|---|
| CN001 | C030 | C031 | HTTPS | 443 | Yes | User sends/receives WhatsApp messages through Meta platform |
| CN002 | C031 | C001 | HTTPS | 443 | Yes | Meta WhatsApp Cloud API forwards messages to AWS EUM Social |
| CN003 | C001 | C002 | HTTPS | 443 | Yes | EUM Social publishes inbound messages to SNS topic over TLS (topic unencrypted at rest by default) |
| CN004 | C002 | C003 | HTTPS | 443 | Yes | SNS triggers Webhook Lambda with message payload |
| CN005 | C003 | C007 | HTTPS | 443 | Yes | Webhook Lambda invokes AgentCore Runtime with prompt, metadata and a recipient grant for the sender's phone (M36) |
| CN006 | C007 | C021 | HTTPS | 443 | Yes | AgentCore Runtime invokes Bedrock Foundation Model for AI inference |
| CN007 | C007 | C009 | HTTPS | 443 | Yes | AgentCore Runtime reads/writes conversation history to AgentCore Memory |
| CN008 | C007 | C008 | HTTPS | 443 | Yes | AgentCore Runtime optionally applies Bedrock Guardrails for content safety |
| CN009 | C003 | C001 | HTTPS | 443 | Yes | Webhook Lambda sends response messages back through EUM Social |
| CN010 | C007 | C004 | HTTPS | 443 | Yes | AgentCore Runtime invokes the Notification Lambda's `runtime` alias for out-of-band and `immediate=True` sends, typing indicators and schedule requests, each with the turn's recipient grant (M36), and for `upload_media`, which carries none |
| CN011 | C003 | C023 | HTTPS | 443 | Yes | Webhook Lambda sends audio to Transcribe for voice message transcription |
| CN012 | C003 | C013 | HTTPS | 443 | Yes | Webhook Lambda stores media files in S3 Conversation Logs |
| CN013 | C032 | C010 | HTTPS | 443 | Yes | External systems send webhooks to API Gateway Events endpoint |
| CN014 | C010 | C011 | HTTPS | 443 | Yes | API Gateway invokes custom authorizer Lambda to validate webhook secret |
| CN015 | C010 | C012 | HTTPS | 443 | Yes | Authorized events published to KMS-encrypted Events SNS topic |
| CN016 | C012 | C005 | HTTPS | 443 | Yes | Events SNS topic triggers Event Lambda |
| CN017 | C005 | C001 | HTTPS | 443 | Yes | Event Lambda sends messages through EUM Social (`EventContext`) |
| CN018 | C022 | C006 | HTTPS | 443 | Yes | EventBridge Scheduler triggers the Scheduler Lambda on schedule (the Notification Lambda when the Scheduler Lambda is off) |
| CN019 | C006 | C001 | HTTPS | 443 | Yes | Scheduler Lambda sends scheduled messages through EUM Social |
| CN020 | C004 | C001 | HTTPS | 443 | Yes | Notification Lambda sends outbound messages via EUM Social |
| CN021 | C011 | C017 | HTTPS | 443 | Yes | Authorizer Lambda retrieves webhook secret from Secrets Manager |
| CN022 | C007 | C015 | HTTPS | 443 | Yes | AgentCore Runtime reads/writes per-user state in DynamoDB, in user partitions only (M13) |
| CN023 | C007 | C024 | HTTPS | 443 | Yes | AgentCore Runtime uses Polly for text-to-speech voice replies |
| CN024 | C025 | C038 | HTTPS | 443 | Yes | Admin Console SPA calls the admin API with the user's Cognito JWT |
| CN025 | C025 | C018 | HTTPS | 443 | Yes | Admin Console authenticates users via Amazon Cognito |
| CN026 | C029 | C020 | HTTPS | 443 | Yes | CodeBuild pushes Docker images to ECR for agent deployment |
| CN027 | C033 | C034 | AWS control plane | N/A | Yes | AWS reads the tracking code only from the marker stack's description, in its own CloudFormation control plane; the deploying account never calls this consumer (see M25) |
| CN028 | C003 | C035 | HTTPS | 443 | Yes | Webhook sends a delayed flush for a buffered text message |
| CN029 | C035 | C003 | HTTPS | 443 | Yes | SQS event source delivers the flush to the webhook, which invokes the agent once per burst |
| CN030 | C036 | C037 | HTTPS | 443 | Yes | CLI runs Terraform with the deployer's credentials, reading and writing the stack's state |
| CN031 | C036 | C017 | HTTPS | 443 | Yes | `socialagent secrets set` writes secret values with the deployer's credentials |
| CN032 | C038 | C010 | HTTPS | 443 | Yes | `trigger-event` posts a test event with the stack's event API key and webhook secret, only to an `execute-api` host (M31) |
| CN033 | C038 | C001 | HTTPS | 443 | Yes | Bind and SNS-destination changes re-point a WABA's event destination, with the WABA and topic derived server-side (M31) |
| CN034 | C038 | C007 | HTTPS | 443 | Yes | Admin backend reads the stack's runtime status, and restarts or reconfigures the runtime |
| CN035 | C038 | C009 | HTTPS | 443 | Yes | Admin backend reads and deletes the stack's conversations in AgentCore Memory |
| CN036 | C026 | C039 | HTTPS | 443 | Yes | CloudWatch alarm actions publish each state change to the alarm topic (topic unencrypted at rest by default) |
| CN037 | C003 | C021 | HTTPS | 443 | Yes | Webhook Lambda (personal-assistant blueprint) sends inbound images and PDFs to the `MODEL_ID` model through Converse for a description, applying the agent's guardrail when there is one (M8) |
| CN038 | C007 | C013 | HTTPS | 443 | Yes | AgentCore Runtime writes the agent's voice notes and images under `voice/` and `images/` and, with `enable_inbound_attachments`, reads the images and documents the webhook staged under `media/inbound/` (M13) |
| CN039 | C006 | C007 | HTTPS | 443 | Yes | Scheduler Lambda (personal-assistant blueprint) invokes the agent with the prompt stored in an `invoke_agent` schedule and a recipient grant with source `scheduled` for the schedule's phone (M36), and sends the reply to the schedule's phone |
| CN040 | C003 | C008 | HTTPS | 443 | Yes | Webhook Lambda (personal-assistant blueprint) applies the agent's guardrail, the stack's or the one the project names, to its image and PDF description calls; whether it evaluates a PDF summary is untested (M8) |
| CN041 | C003 | C016 | HTTPS | 443 | Yes | Webhook Lambda mints a recipient grant for the sender's phone before each agent turn (`kms:Encrypt`, M36) |
| CN042 | C006 | C016 | HTTPS | 443 | Yes | Scheduler Lambda mints a recipient grant for each agent turn a schedule handler starts (`kms:Encrypt`, M36), with the source the handler passes as `grant_source`, by default `scheduled` for a session id that starts `scheduled-task-` (personal-assistant's `invoke_agent` turns) and `conversation` otherwise (M7); it runs with the event handler role, which also lets a project event handler mint a grant (CN047) |
| CN043 | C004 | C016 | HTTPS | 443 | Yes | Notification Lambda verifies the recipient grant of each send, typing indicator and schedule request that reaches its `runtime` alias (`kms:Decrypt`, M36) |
| CN044 | C004 | C022 | HTTPS | 443 | Yes | Notification Lambda's `schedule` op counts the user's schedules, then creates or updates the agent's schedule, passing the scheduler role (M7, M24) |
| CN045 | C004 | C015 | HTTPS | 443 | Yes | Notification Lambda takes and releases a user's schedule-cap lease (`_schedlock#`) and writes the firing record of a scheduled send (`_schedule#`) (M7, M15) |
| CN046 | C007 | C022 | HTTPS | 443 | Yes | AgentCore Runtime lists, reads and cancels schedules, which the SDK limits to the turn's user (M24) and the role does not, and creates none: a Deny of `scheduler:CreateSchedule`, `UpdateSchedule` and `iam:PassRole` holds against any project Allow (M13) |
| CN047 | C005 | C016 | HTTPS | 443 | Yes | Event Lambda mints a recipient grant when a project event handler starts an agent turn (`invoke_runtime`, `kms:Encrypt`, M36), with the source the handler passes as `grant_source`, by default `conversation` unless its session id starts `scheduled-task-`; the SDK's own event handling starts none |

### Data Stores

| ID | Name | Type | Classification | Encrypted at Rest | Description |
|---|---|---|---|---|---|
| D001 | AgentCore Memory (Conversation History) | NoSQL | Confidential | Yes | Managed conversation history with configurable expiry (default 7 days), stores user messages, with the bytes of any image or document an agent passes with `attachments.build_prompt`, and agent responses |
| D002 | DynamoDB State Table | NoSQL | Confidential | Yes | Per-user key-value state store partitioned by phone number with TTL, encrypted with the AWS-managed DynamoDB key; also rate-limit counters (`_ratelimit#`), scheduler firing records (`_schedule#`), schedule-cap leases (`_schedlock#`) and, with buffering on, buffered message text (`buf#`) |
| D003 | S3 Conversation Logs Bucket | Object Storage | Confidential | Yes | Inbound media (EUM Social's download copies, and with `enable_inbound_attachments` the images and documents staged for the agent under `media/inbound/`), transcription temp files and the agent's outbound voice notes and images; versioned, objects expire after 90 days and deleted or expired versions are removed 30 days later, both after 1 day under `media/inbound/`, so a download copy is kept about 30 days after it is read, a staged attachment about 2 days and outbound media about 120 days (M14), SSE-S3, server access logging configured, public access blocked |
| D004 | S3 Audit Trails Bucket | Object Storage | Internal | Yes | Versioned bucket for CloudTrail logs, Bedrock invocation metadata (no prompt, response, image or video data; M32) and the per-stack media bucket's S3 server access logs (requester, source IP and object key of each request; M14), SSE-S3, denies insecure transport |
| D005 | Secrets Manager Store | Other | Restricted | Yes | Webhook secrets, API keys, sensitive configuration with 7-day recovery window, KMS-encrypted |
| D006 | CloudWatch Logs | Other | Internal | Yes | Lambda execution logs, API Gateway access logs and the agent runtime's logs with 30-day retention, CloudWatch Logs default encryption (admin console backend log group: console CMK) |
| D007 | ECR Image Repository | Other | Internal | Yes | Docker images for AgentCore Runtime agent, scan-on-push enabled, lifecycle keeps last 5 images |
| D008 | SSM Deployment Marker Parameter | Other | Public | No | Standard-tier String holding only the opaque tracking code `uksb-pool7fymvx`. Deliberately unencrypted and readable: the value is public by design so a deployer can verify the disclosure. Nothing in the repository reads it back |
| D009 | Terraform State | Object Storage | Restricted | Yes | Stack state in the backend bucket (C037): holds the generated event API webhook secret and any secret seed values in plaintext, so read access to it is read access to those secrets; `socialagent deploy` also writes them, in its saved plan, to `.socialagent/terraform/<workspace>/deploy.tfplan` on the deployer's workstation, deleted when the deploy ends |
| D010 | Admin Console Registry and Settings | Object Storage | Internal | Yes | One `socialagent.yaml` per registered stack in S3 (SSE-S3), naming the resources, topics and event API URL the console acts on; console settings in DynamoDB (console CMK) |

## Threat Actors

### Insider

- **Type**: Insider
- **Capability Level**: Medium
- **Motivations**: Financial, Revenge
- **Resources**: Limited
- **Relevant**: Yes
- **Priority**: 6/10
- **Description**: An employee or contractor with legitimate access to the system

### External Attacker

- **Type**: External
- **Capability Level**: Medium
- **Motivations**: Financial
- **Resources**: Moderate
- **Relevant**: Yes
- **Priority**: 2/10
- **Description**: An external individual or group attempting to gain unauthorized access

### Nation-state Actor

- **Type**: Nation-state
- **Capability Level**: High
- **Motivations**: Espionage, Political
- **Resources**: Extensive
- **Relevant**: No
- **Priority**: 1/10
- **Description**: A government-sponsored group with advanced capabilities

### Hacktivist

- **Type**: Hacktivist
- **Capability Level**: Medium
- **Motivations**: Ideology, Political
- **Resources**: Moderate
- **Relevant**: No
- **Priority**: 6/10
- **Description**: An individual or group motivated by ideological or political beliefs

### Organized Crime

- **Type**: Organized Crime
- **Capability Level**: High
- **Motivations**: Financial
- **Resources**: Extensive
- **Relevant**: Yes
- **Priority**: 4/10
- **Description**: A criminal organization with significant resources

### Competitor

- **Type**: Competitor
- **Capability Level**: Medium
- **Motivations**: Financial, Espionage
- **Resources**: Moderate
- **Relevant**: No
- **Priority**: 7/10
- **Description**: A business competitor seeking competitive advantage

### Script Kiddie

- **Type**: Script Kiddie
- **Capability Level**: Low
- **Motivations**: Curiosity, Reputation
- **Resources**: Limited
- **Relevant**: Yes
- **Priority**: 9/10
- **Description**: An inexperienced attacker using pre-made tools

### Disgruntled Employee

- **Type**: Disgruntled Employee
- **Capability Level**: Medium
- **Motivations**: Revenge
- **Resources**: Limited
- **Relevant**: Yes
- **Priority**: 4/10
- **Description**: A current or former employee with a grievance

### Privileged User

- **Type**: Privileged User
- **Capability Level**: High
- **Motivations**: Financial, Accidental
- **Resources**: Moderate
- **Relevant**: Yes
- **Priority**: 8/10
- **Description**: A user with elevated privileges who may abuse them or make mistakes

### Third Party

- **Type**: Third Party
- **Capability Level**: Medium
- **Motivations**: Financial, Accidental
- **Resources**: Moderate
- **Relevant**: Yes
- **Priority**: 7/10
- **Description**: A vendor, partner, or service provider with access to the system

### Malicious Agent Developer

- **Type**: Insider
- **Capability Level**: High
- **Motivations**: Financial, Espionage
- **Resources**: Moderate
- **Relevant**: Yes
- **Priority**: 3/10
- **Description**: Developer using the SMART framework who writes malicious agent code to exfiltrate data, escalate privileges, or abuse AWS resources from within AgentCore Runtime

### Compromised External System

- **Type**: External
- **Capability Level**: Medium
- **Motivations**: Financial
- **Resources**: Moderate
- **Relevant**: Yes
- **Priority**: 5/10
- **Description**: CRM or e-commerce system whose webhook credentials have been compromised, used to inject malicious events into the Event API

### Malicious WhatsApp User

- **Type**: External
- **Capability Level**: Low
- **Motivations**: Financial, Curiosity
- **Resources**: Limited
- **Relevant**: Yes
- **Priority**: 1/10
- **Description**: End user attempting prompt injection, social engineering the AI agent, extracting PII of other users, or abusing the system for spam/scam purposes via WhatsApp messages

## Trust Boundaries

### Trust Zones

#### Internet

- **Trust Level**: Untrusted
- **Description**: The public internet, considered untrusted

#### DMZ

- **Trust Level**: Low
- **Description**: Demilitarized zone for public-facing services

#### Application

- **Trust Level**: Medium
- **Description**: Zone containing application servers and services

#### Data

- **Trust Level**: High
- **Description**: Zone containing databases and data storage

#### Admin

- **Trust Level**: Full
- **Description**: Administrative zone with highest privileges

#### External/Untrusted (Internet)

- **Trust Level**: Untrusted
- **Description**: WhatsApp users, Meta platform, external CRM/e-commerce systems - all outside AWS account boundary

#### AWS Managed Services (Network Edge)

- **Trust Level**: Low
- **Description**: AWS services at the edge: EUM Social, API Gateway, SNS topics - managed by AWS but receiving untrusted input

#### Lambda Compute Layer

- **Trust Level**: Medium
- **Description**: Lambda functions (webhook, notification, event, scheduler) with IAM roles - trusted code processing validated inputs; the Lambdas that start agent turns mint recipient grants and the notification Lambda checks them (M36)

#### AgentCore Runtime (Agent Execution)

- **Trust Level**: Medium
- **Description**: Bedrock AgentCore Runtime hosting deployer-written agent code - semi-trusted due to developer-supplied code; carries the recipient grant of the turn it serves and cannot mint one (M36)

#### Data Layer (Storage & Secrets)

- **Trust Level**: High
- **Description**: DynamoDB, S3 buckets, Secrets Manager, AgentCore Memory - high-trust stores, encrypted at rest and under IAM access control

#### Admin/Management Plane

- **Trust Level**: High
- **Description**: Admin Console, Cognito authentication, CloudWatch, CloudTrail - management interfaces with elevated access

### Trust Boundaries

#### Internet Boundary

- **Type**: Network
- **Controls**: Web Application Firewall, DDoS Protection, TLS Encryption
- **Description**: Boundary between the internet and internal systems

#### DMZ Boundary

- **Type**: Network
- **Controls**: Network Firewall, Intrusion Detection System, API Gateway
- **Description**: Boundary between public-facing services and internal applications

#### Data Boundary

- **Type**: Network
- **Controls**: Database Firewall, Encryption, Access Control Lists
- **Description**: Boundary protecting data storage systems

#### Admin Boundary

- **Type**: Network
- **Controls**: Privileged Access Management, Multi-Factor Authentication, Audit Logging
- **Description**: Boundary for administrative access

#### Internet to AWS Boundary (Inbound Messaging)

- **Type**: Network
- **Controls**: SNS Signature Verification (PKCS1v15+SHA1, certificate fetched only from an anchored `sns.<region>.amazonaws.com` (or `.com.cn`) host), Phone Number ID Filtering (fail-closed), TLS 1.2+ encryption in transit (inbound SNS topic unencrypted at rest unless `sns_kms_key_arn` sets a CMK — accepted risk)
- **Description**: Boundary where untrusted WhatsApp messages enter the AWS account via EUM Social and SNS

#### Internet to AWS Boundary (Event API)

- **Type**: Network
- **Controls**: API Key requirement (usage plan), Custom Lambda authorizer (constant-time secret comparison), Rate limiting (5 req/s, burst 10), API Gateway access logging, Authorizer TTL=0 (no auth caching)
- **Description**: Boundary where external system webhooks enter via API Gateway REST endpoint

#### AWS Managed Services to Lambda Compute

- **Type**: Process
- **Controls**: IAM execution roles (least privilege), SNS subscription filtering, Dead Letter Queues for failed invocations, X-Ray tracing, CloudWatch error alarms
- **Description**: Boundary between AWS managed messaging services and Lambda compute layer

#### Lambda to AgentCore Runtime

- **Type**: Container
- **Controls**: IAM role-based invocation, Session ID scoping (phone number), Bedrock Guardrails (optional), AgentCore container isolation, OIDC JWT authorizer (optional), recipient and envelope pinning on outbound sends (M28), media-root upload allowlist (M29), caller-scoped schedules (M24), recipient grants on every runtime call to the notification Lambda's `runtime` alias that names a recipient (M36), schedules created and checked again by the notification Lambda (M7, M24), runtime role Denies on EUM Social, the SMART Lambdas and runtimes and the grant key (M13)
- **Description**: Boundary between trusted Lambda code and semi-trusted developer agent code in AgentCore, crossed both ways: the Lambdas invoke the runtime, and the runtime invokes the notification Lambda's `runtime` alias

#### Compute to Data Layer

- **Type**: Account
- **Controls**: IAM policy scoped to specific resources (runtime and notification S3 access limited to the media roots; runtime state table access limited to user partitions, whose key is the E.164 phone, by condition and by Deny; the notification role's limited to `_schedule#` and `_schedlock#` keys), encryption at rest (AWS-managed KMS keys, SSE-S3, SSE-SQS), DynamoDB TTL enforcement, S3 bucket policies (block public access), S3 deny insecure transport, Secrets Manager 7-day recovery window
- **Description**: Boundary protecting persistent data stores from compute layer access

#### Admin Console to Backend

- **Type**: Process
- **Controls**: Cognito authentication (email, 12-char min password), Required MFA (TOTP), Sign-up disabled, JWT token validation, Identity Pool role that denies all actions, deny-by-default group authorization on every route against live Cognito membership (M30), server-side WABA, topic and event-API host checks and generic error responses (M31), conversation text escaped before rendering and kept inside one API path segment (M35)
- **Description**: Boundary between admin management interface and backend services

#### Deployer Workstation to AWS

- **Type**: Account
- **Controls**: Deployer's own AWS credentials (a starting template to scope and complete before use: `infra-terraform/minimal-deploy-policy.json`), Terraform state in a versioned SSE-S3 bucket with public access blocked, secret values set with `socialagent secrets set` rather than kept in project files, agent-source archive filters (M33)
- **Description**: Boundary where the `socialagent` CLI provisions, changes and destroys a stack and writes its secrets

## Assets and Flows

### Assets

| ID | Name | Type | Classification | Sensitivity | Criticality | Owner |
|---|---|---|---|---|---|---|
| AS001 | User Credentials | Credential | Confidential | 5 | 5 | N/A |
| AS002 | Personal Identifiable Information | Data | Confidential | 4 | 4 | N/A |
| AS003 | Session Token | Token | Confidential | 5 | 5 | N/A |
| AS004 | Configuration Data | Configuration | Internal | 3 | 4 | N/A |
| AS005 | Encryption Keys | Cryptographic Key | Restricted | 5 | 5 | N/A |
| AS006 | Public Content | Data | Public | 1 | 2 | N/A |
| AS007 | Audit Logs | Data | Internal | 3 | 4 | N/A |
| AS008 | User WhatsApp Messages | Data | Confidential | 4 | 4 | End User |
| AS009 | Conversation History | Data | Confidential | 4 | 3 | Platform |
| AS010 | AI Agent Responses | Data | Internal | 3 | 4 | Platform |
| AS011 | User Phone Numbers | Data | Confidential | 4 | 5 | End User |
| AS012 | Per-User State Data | Data | Confidential | 4 | 3 | Platform |
| AS013 | Event API Webhook Secret | Credential | Restricted | 5 | 5 | Platform Admin |
| AS014 | IAM Role Credentials | Credential | Restricted | 5 | 5 | AWS |
| AS015 | Cognito JWT Tokens | Credential | Restricted | 5 | 4 | Admin Users |
| AS016 | KMS Encryption Key | Credential | Restricted | 5 | 5 | Platform Admin |
| AS017 | Media Files (Audio/Images/Documents) | Data | Confidential | 4 | 3 | End User |
| AS018 | Agent Source Code | Data | Internal | 3 | 4 | Developer |
| AS019 | Bedrock Model Invocation Logs | Data | Internal | 3 | 2 | Platform |
| AS020 | Deployment Tracking Code | Data | Public | 1 | 1 | AWS |
| AS021 | Terraform State | Credential | Restricted | 5 | 4 | Deployer |
| AS022 | Recipient Grant Key | Cryptographic Key | Restricted | 5 | 5 | Platform |
| AS023 | Recipient Grant Token | Token | Confidential | 4 | 3 | Platform |

### Asset Flows

| ID | Asset | Source | Destination | Protocol | Encrypted | Risk Level |
|---|---|---|---|---|---|---|
| F001 | User WhatsApp Messages | C001 | C002 | HTTPS | Yes | 4 |
| F002 | Conversation History | C007 | C009 | HTTPS | Yes | 3 |
| F003 | User Phone Numbers | C003 | C007 | HTTPS | Yes | 3 |
| F004 | Audit Logs | C028 | C014 | HTTPS | Yes | 2 |
| F005 | Deployment Tracking Code | C033 | C034 | AWS control plane | Yes | 1 |
| F006 | Terraform State | C036 | C037 | HTTPS | Yes | 4 |
| F007 | Recipient Grant Token | C003 | C007 | HTTPS | Yes | 3 |
| F008 | Recipient Grant Token | C006 | C007 | HTTPS | Yes | 3 |
| F009 | Recipient Grant Token | C007 | C004 | HTTPS | Yes | 3 |

## Threats

### Resolved Threats

#### T4: External Attacker

**Statement**: A External Attacker with network access to intercept SNS notifications can replay or forge SNS messages with manipulated payloads to bypass signature verification, which leads to injection of malicious messages into the processing pipeline

- **Prerequisites**: with network access to intercept SNS notifications
- **Action**: replay or forge SNS messages with manipulated payloads to bypass signature verification
- **Impact**: injection of malicious messages into the processing pipeline
- **Impacted Assets**: AS008
- **Tags**: STRIDE-S, SNS-Replay, Message-Forgery

#### T8: External Attacker

**Statement**: A External Attacker with access to stolen or leaked Cognito credentials can access Admin Console to view conversations, modify schedules, or change system configuration, which leads to unauthorized access to all user data, system manipulation, service disruption

- **Prerequisites**: with access to stolen or leaked Cognito credentials
- **Action**: access Admin Console to view conversations, modify schedules, or change system configuration
- **Impact**: unauthorized access to all user data, system manipulation, service disruption
- **Impacted Assets**: AS015, AS009
- **Tags**: STRIDE-S, Admin-Takeover, Credential-Theft

#### T9: External Attacker

**Statement**: A External Attacker with knowledge of the system architecture and access to public endpoints can exploit missing rate limits or input validation to cause Lambda timeout cascades and DLQ overflow, which leads to message processing delays, lost messages, degraded service availability

- **Prerequisites**: with knowledge of the system architecture and access to public endpoints
- **Action**: exploit missing rate limits or input validation to cause Lambda timeout cascades and DLQ overflow
- **Impact**: message processing delays, lost messages, degraded service availability
- **Impacted Assets**: AS008
- **Tags**: STRIDE-D, Resource-Exhaustion, Lambda-Timeout

#### T11: AI Foundation Model

**Statement**: A AI Foundation Model when guardrails are disabled or misconfigured can generate harmful, biased, PII-leaking, or policy-violating content in responses to users, which leads to user harm, privacy violations, regulatory non-compliance, brand damage

- **Prerequisites**: when guardrails are disabled or misconfigured
- **Action**: generate harmful, biased, PII-leaking, or policy-violating content in responses to users
- **Impact**: user harm, privacy violations, regulatory non-compliance, brand damage
- **Impacted Assets**: AS010, AS009
- **Tags**: STRIDE-I, AI-Safety, Content-Harm

#### T12: External Attacker

**Statement**: A External Attacker with ability to enumerate or guess phone numbers can attempt cross-user data access by manipulating session identifiers in requests, which leads to exposure of another users conversation history or state data

- **Prerequisites**: with ability to enumerate or guess phone numbers
- **Action**: attempt cross-user data access by manipulating session identifiers in requests
- **Impact**: exposure of another users conversation history or state data
- **Impacted Assets**: AS009, AS011, AS012
- **Tags**: STRIDE-I, Session-Hijack, Cross-User

#### T13: External Attacker

**Statement**: A External Attacker who discovers unprotected S3 bucket policy or misconfigured access can access conversation logs or media files containing user PII and sensitive content, which leads to mass data breach of user messages, media, and metadata

- **Prerequisites**: who discovers unprotected S3 bucket policy or misconfigured access
- **Action**: access conversation logs or media files containing user PII and sensitive content
- **Impact**: mass data breach of user messages, media, and metadata
- **Impacted Assets**: AS008, AS017
- **Tags**: STRIDE-I, S3-Exposure, Data-Breach

#### T14: External Attacker

**Statement**: A External Attacker with ability to intercept or modify CloudWatch log streams can access Lambda execution logs containing user messages or phone numbers logged during processing, which leads to disclosure of PII through operational logs, compliance violation

- **Prerequisites**: with ability to intercept or modify CloudWatch log streams
- **Action**: access Lambda execution logs containing user messages or phone numbers logged during processing
- **Impact**: disclosure of PII through operational logs, compliance violation
- **Impacted Assets**: AS008, AS011
- **Tags**: STRIDE-I, Log-Leakage, PII-in-Logs

#### T15: Malicious WhatsApp User

**Statement**: A Malicious WhatsApp User with knowledge of the AI agents capabilities and tool access can manipulate agent into creating excessive EventBridge schedules or triggering notification spam, which leads to resource exhaustion, cost overrun, spam delivery to other users

- **Prerequisites**: with knowledge of the AI agents capabilities and tool access
- **Action**: manipulate agent into creating excessive EventBridge schedules or triggering notification spam
- **Impact**: resource exhaustion, cost overrun, spam delivery to other users
- **Impacted Assets**: AS010
- **Tags**: STRIDE-E, Tool-Abuse, Schedule-Spam

#### T16: Malicious WhatsApp User

**Statement**: A Malicious WhatsApp User with normal bot access can ask the agent to list or cancel schedules to read other users' phone numbers and reminder/task text or delete their schedules by name (broken object-level authorization / BOLA), which leads to disclosure of other users' phone numbers and reminder/task text; deletion of other users' schedules

- **Prerequisites**: with normal bot access (any end user of the deployed agent)
- **Action**: ask the agent to list or cancel schedules to read other users' phone numbers and reminder/task text or delete their schedules by name (broken object-level authorization / BOLA)
- **Impact**: disclosure of other users' phone numbers and reminder/task text; deletion of other users' schedules
- **Impacted Assets**: AS011, AS010
- **Tags**: STRIDE-I, STRIDE-D, BOLA, Object-Level-Authz

#### T17: Insider

**Statement**: An Insider with read access to the deploying AWS account can read the deployment-metrics stack description or its SSM parameter and learn that this solution is deployed and which solution it is, which leads to disclosure of the deployment's existence and identity to a principal who can already enumerate every other resource in the same account

- **Prerequisites**: with read access to the deploying AWS account (`cloudformation:DescribeStacks` or `ssm:GetParameter`)
- **Action**: read the deployment-metrics stack description or its SSM parameter
- **Impact**: confirmation that this solution is deployed and which solution it is: the stack description names it and its version in plain text, and the parameter's value is the tracking code this repository publishes
- **Impacted Assets**: AS020
- **Tags**: STRIDE-I, Deployment-Metrics, Fingerprinting

#### T19: Malicious WhatsApp User

**Statement**: A Malicious WhatsApp User with normal bot access can send text, or steer the agent into a reply, that the admin console's conversation viewer renders as markup or turns into an admin API request when an operator opens the conversation, which leads to script execution in the operator's session, attacker-chosen GET requests to the admin API with the operator's token, or a conversation view that fails to render

- **Prerequisites**: with normal bot access (any end user of the deployed agent)
- **Action**: send text, or steer the agent into a reply, that the admin console's conversation viewer renders as markup or turns into an admin API request when an operator opens the conversation
- **Impact**: script execution in the operator's session, attacker-chosen GET requests to the admin API with the operator's token, or a conversation view that fails to render
- **Impacted Assets**: AS009, AS015
- **Tags**: STRIDE-T, STRIDE-E, STRIDE-D, Stored-XSS, Request-Forgery

### Identified Threats

#### T1: Malicious WhatsApp User

**Statement**: A Malicious WhatsApp User with a WhatsApp account and knowledge of prompt injection techniques can send crafted messages to manipulate AI agent into revealing system prompts, other users' data, or performing unauthorized actions, which leads to information disclosure of PII, unauthorized actions, reputation damage

- **Prerequisites**: with a WhatsApp account and knowledge of prompt injection techniques
- **Action**: send crafted messages to manipulate AI agent into revealing system prompts, other users' data, or performing unauthorized actions
- **Impact**: information disclosure of PII, unauthorized actions, reputation damage
- **Impacted Assets**: AS008, AS009
- **Tags**: STRIDE-T, Prompt-Injection, AI-Safety

#### T2: Malicious WhatsApp User

**Statement**: A Malicious WhatsApp User with ability to send high-volume messages via WhatsApp can flood the system with messages to exhaust Lambda concurrency, Bedrock tokens, or trigger cost overruns, which leads to denial of service for legitimate users, unexpected AWS cost escalation

- **Prerequisites**: with ability to send high-volume messages via WhatsApp
- **Action**: flood the system with messages to exhaust Lambda concurrency, Bedrock tokens, or trigger cost overruns
- **Impact**: denial of service for legitimate users, unexpected AWS cost escalation
- **Impacted Assets**: AS008
- **Tags**: STRIDE-D, Cost-Attack, Rate-Limiting

#### T3: External Attacker

**Statement**: A External Attacker who has obtained or brute-forced the event API webhook secret can send forged events to the Event API to trigger unauthorized messages to WhatsApp users, which leads to phishing messages sent to users, spam delivery, reputation damage

- **Prerequisites**: who has obtained or brute-forced the event API webhook secret
- **Action**: send forged events to the Event API to trigger unauthorized messages to WhatsApp users
- **Impact**: phishing messages sent to users, spam delivery, reputation damage
- **Impacted Assets**: AS013
- **Tags**: STRIDE-S, Event-API, Credential-Compromise

#### T5: Malicious Agent Developer

**Statement**: A Malicious Agent Developer with access to deploy agent code to AgentCore Runtime can write agent code that exfiltrates conversation data, user PII, or AWS credentials to external endpoints, which leads to mass data breach of user conversations, credential theft enabling lateral movement

- **Prerequisites**: with access to deploy agent code to AgentCore Runtime
- **Action**: write agent code that exfiltrates conversation data, user PII, or AWS credentials to external endpoints
- **Impact**: mass data breach of user conversations, credential theft enabling lateral movement
- **Impacted Assets**: AS008, AS009, AS011, AS014
- **Tags**: STRIDE-I, Insider-Threat, Data-Exfiltration

#### T6: Malicious Agent Developer

**Statement**: A Malicious Agent Developer with access to deploy agent code to AgentCore Runtime can abuse IAM role permissions to access other users state, invoke services, or escalate privileges, which leads to unauthorized access to other tenants data, privilege escalation within AWS account

- **Prerequisites**: with access to deploy agent code to AgentCore Runtime
- **Action**: abuse IAM role permissions to access other users state, invoke services, or escalate privileges
- **Impact**: unauthorized access to other tenants data, privilege escalation within AWS account
- **Impacted Assets**: AS012, AS014
- **Tags**: STRIDE-E, Privilege-Escalation, IAM-Abuse

#### T7: Compromised External System

**Statement**: A Compromised External System with valid webhook secret after CRM/e-commerce system is breached can inject malicious event payloads to trigger mass messaging or extract user interaction data, which leads to spam/phishing delivery to users, data extraction via agent responses

- **Prerequisites**: with valid webhook secret after CRM/e-commerce system is breached
- **Action**: inject malicious event payloads to trigger mass messaging or extract user interaction data
- **Impact**: spam/phishing delivery to users, data extraction via agent responses
- **Impacted Assets**: AS013, AS008
- **Tags**: STRIDE-T, Supply-Chain, Event-Injection

#### T10: Insider (AWS Account Admin)

**Statement**: A Insider (AWS Account Admin) with IAM admin access to the AWS account hosting SMART can access KMS key, decrypt secrets, read S3 data, or modify Lambda code to intercept messages, which leads to full compromise of all user data, conversation history, and system secrets

- **Prerequisites**: with IAM admin access to the AWS account hosting SMART
- **Action**: access KMS key, decrypt secrets, read S3 data, or modify Lambda code to intercept messages
- **Impact**: full compromise of all user data, conversation history, and system secrets
- **Impacted Assets**: AS008, AS009, AS013, AS016, AS022
- **Tags**: STRIDE-I, Insider-Admin, Full-Compromise

#### T18: Insider

**Statement**: An Insider with write access to the deploying AWS account can alter the deployment-metrics stack description, delete the stack, or overwrite its SSM parameter outside CloudFormation, which leads to an understated or misattributed deployment count on AWS's side if the description changes or disappears, or to a parameter that no longer matches what AWS reads if only the parameter changes, and no impact on the deployment itself, since nothing in the deployment depends on or reads either

- **Prerequisites**: with write access to the deploying AWS account (`cloudformation:UpdateStack` or `cloudformation:DeleteStack` on the marker stack, or `ssm:PutParameter` on its parameter)
- **Action**: alter the deployment-metrics stack description, delete the stack, or overwrite its SSM parameter outside CloudFormation
- **Impact**: a changed description or deleted stack understates or misattributes AWS's deployment count for this solution; an overwritten parameter changes no count, because only the description is ingested, but no longer matches what AWS reads; no effect on the deployment itself
- **Impacted Assets**: AS020
- **Tags**: STRIDE-T, Deployment-Metrics, Telemetry-Integrity

#### T20: Malicious Agent Developer

**Statement**: A Malicious Agent Developer whose code, or a dependency's, runs in the AgentCore Runtime can keep the recipient grants of the turns its sessions serve and present them to the notification Lambda from any session, or from wherever the runtime role's credentials are used, until they expire, which leads to messages in any number to every user who had a turn in the last 15 minutes, and schedules up to the cap, which outlive the grant, for those whose turn was a conversation, not only the user of the current turn

- **Prerequisites**: whose code, or a dependency's, runs in the AgentCore Runtime
- **Action**: keep the recipient grants of the turns its sessions serve and present them to the notification Lambda from any session, or from wherever the runtime role's credentials are used, until they expire
- **Impact**: messages in any number to every user who had a turn in the last 15 minutes, and schedules up to the cap, which outlive the grant, for those whose turn was a conversation, not only the user of the current turn
- **Impacted Assets**: AS011, AS023
- **Tags**: STRIDE-S, STRIDE-E, Grant-Replay

## Mitigations

### Resolved Mitigations

#### M1: Deploy Bedrock Guardrails by default (`guardrail: stack`)

**Addresses Threats**: T11

#### M5: Enforce MFA as required (not optional) for Admin Console Cognito authentication

**Addresses Threats**: T8

#### M7: Implement EventBridge schedule creation limits per user to prevent schedule spam

**Addresses Threats**: T15

- **Status**: Implemented. A per-user active-schedule cap (`MAX_SCHEDULES_PER_USER`, default 10) bounds creation, and the notification Lambda enforces it. The runtime role has no Allow to create or update a schedule or to pass the scheduler role, and a Deny of `scheduler:CreateSchedule`, `UpdateSchedule` and `iam:PassRole` holds over any project Allow (M13), so the notification Lambda's `schedule` op makes every agent schedule. It counts the user's schedules and creates the new one under a per-user lease in the state table: a `lease#cap` item under a `_schedlock#<hash>` key, held 90 seconds, longer than the function's 60-second timeout, taken with a conditional put and released only by its holder. A request that finds the lease held tries 3 times, 0.5 seconds apart, then gets `busy`. The lease spans processes and sessions, so concurrent requests for one user cannot pass the cap on the same count while the holder holds it. The runtime keeps its per-process lock and its own count, so that the tool calls of one model message, which Strands runs concurrently, queue instead of meeting `busy`. Both counts fail closed. When listing schedules errors, the runtime raises `ScheduleLimitExceeded` and sends no request; the Lambda answers a listing or lease error with `cap_unavailable`, which the runtime raises as `ScheduleRefused`. At the cap, a `GetSchedule` error counts the request as a new schedule in either layer. Without the state table the Lambda counts with no lease and logs one WARNING per execution environment, so concurrent requests for one user can pass the cap together (A007). The cap is `agent.environment.SOCIALAGENT_MAX_SCHEDULES_PER_USER`, which reaches both layers and which the Terraform plan requires to be a positive integer. Terraform sets the schedule prefix and target of both layers and refuses them in `agent.environment`, with `NOTIFICATION_LAMBDA_ARN` and `RECIPIENT_GRANT_KEY_ARN`, and a plan test keeps the prefix and the target equal in the two, so the Lambda counts and creates schedules under the names the runtime lists and cancels. Recurring schedules also enforce a minimum recurrence interval (`MIN_CRON_INTERVAL_MINUTES`, 15 min): the cron minute field is expanded into the minutes it fires at, so every-minute and sub-interval expressions are rejected in any form (`*/5`, EventBridge's start/step `0/5`, comma mixtures such as `*/1,*/15`). The Lambda checks the floor again and accepts only exactly `cron(...)` or `at(...)`, never `rate(...)`; a parity test keeps its rules equal to the runtime's, except that expression check, the owner rule's comparison of normalized phones (M24) and the notice below, which differ on purpose. The Lambda refuses every schedule request whose recipient grant has the source `scheduled`, the grant of a scheduled agent turn (M36), so a scheduled task cannot schedule itself again, whatever tool asks. The Lambda also gives every agent schedule of an operation in `AGENT_TURN_OPERATIONS` (personal-assistant's `invoke_agent`, the one shipped handler that starts a turn) 15 minutes' notice, whatever tool or code asks. It refuses a one-shot that fires less than `MIN_CRON_INTERVAL_MINUTES` from its own clock, less 60 seconds for the request's trip (`too_soon`). It reads a naive `at()` in the request's zone, or in UTC without one, as EventBridge does, takes a repeated local time at its first occurrence, the earlier of the two, and refuses one whose zone it cannot read. It creates or updates a recurring one with a `StartDate` 15 minutes ahead, so a cron cannot fire next minute and be cancelled or re-pointed to free its slot. The layer ships `tzdata`, so every zone reads whatever the Lambda image holds. The `invoke_agent` handler also gets the same spacing from the blueprint's tools, an earlier check than the Lambda's: `schedule_task` refuses a one-shot task due in under `MIN_CRON_INTERVAL_MINUTES`, and `schedule_reminder`, `schedule_task` and `schedule_recurring` create nothing inside a scheduled task, which they recognise by the AgentCore session id the handler runs it in (`scheduled-task-…`, read with `BedrockAgentCoreContext.get_session_id()`). Tests pin both checks, the session check against the id the handler sends. So an agent turn that agent code schedules starts at least 14 minutes after the request, and a cron's first turn comes after the grant of the turn that created it has expired. A conversation turn's 15-minute grant can therefore refill the slots its one-shots free at most once: at most twice the cap (20 at the default) of agent turns per grant. Without a new message from the user, once the recipient grant of the user's last turn has expired, a user's schedules fire at most 40 times an hour at the default cap (10 recurring schedules at the floor) while the cap holds, each an agent turn or a reminder with a business-initiated template, which no rate limit counts (M2 covers only the webhook), until the user cancels them; the recipient stays the user's own phone (M28, M36). The cap counts only the schedules the caller owns, and operation names are restricted (M24), so one user cannot spend another's cap. Not covered: a project handler that starts a turn under an operation name outside `AGENT_TURN_OPERATIONS` gets no notice; a repo test keeps the set equal to the shipped blueprints' turn-starting handlers. Reminders and other message-only one-shots keep any delay, so a turn can recycle them, sending no more than its grant already lets it send to the same user. A naive `at()` in a daylight-saving gap is read with the offset before the change, so it can fire up to the gap (one hour) sooner if EventBridge reads it the other way, once per zone transition. The Lambda's tz data and EventBridge's can differ in version. `socialagent dev` runs no Lambda check. A project handler that starts a turn with a session id outside `scheduled-task-`, and without `grant_source="scheduled"`, gives it a `conversation` grant, so that turn can schedule. The lease outlasts the Lambda's 60-second timeout, so a request that runs to the timeout still holds it; one the timeout kills leaves the lease until it expires, and a retry for the same user gets `busy` meanwhile. A vendored `socialagent_runtime/scheduler.py` that calls EventBridge itself creates nothing and has its schedules refused until `socialagent runtime update` replaces it, whatever the project grants the runtime role, because the role's Deny of `scheduler:CreateSchedule` and `UpdateSchedule` holds (M13). The blueprint's task checks reach an existing project only once it takes the blueprint's `src/tools/__init__.py`, which is project-owned.

#### M8: Deploy Bedrock Guardrails with prompt attack detection, PII blocking, content filters, and configurable topic denials

**Addresses Threats**: T1, T11

- **Status**: Implemented. The two model-backed blueprints (`personal-assistant` and `appointment-scheduler`) apply the configured guardrail to every agent model call via `BedrockModel(guardrail_id=…, guardrail_version=…)`, sourced from `AgentConfig`; one Terraform variable, `guardrail`, chooses the guardrail, the stack's (`stack`, the default), none (`none`) or one of the project's own by id or ARN, and Terraform plumbs it as `BEDROCK_GUARDRAIL_ID/_VERSION` to the runtime and the webhook Lambda, keys `agent.environment` may not set (docs/configuration.md, Guardrails). The stack's guardrail is always used at a numbered version, which Terraform publishes again whenever the policy changes, so a policy change reaches both on the next deploy; a guardrail of the project's own carries the project's own policy, at `guardrail_version` or its draft. A project sets the blocked messages, the denied topics and the filter strength with the `guardrail_*` Terraform variables; the defaults are English messages and no denied topic, so topic denials apply only once a project lists the topics its bot must refuse. Not covered: `guardrail: none` turns the guardrail off for every call; the stack's guardrail uses the Classic tier, and AWS documents its content filters, prompt-attack detection and denied topics, like its profanity word filter, for English, French and Spanish only, and its PII (sensitive-information) filters for 17 languages (Arabic, Chinese, Dutch, English, Finnish, French, German, Hindi, Italian, Japanese, Korean, Norwegian, Polish, Portuguese, Spanish, Swedish and Vietnamese); AWS states that guardrails are ineffective in a language they do not support, so in another of those 17 languages only the PII filters can be effective, and in any other language, Turkish or Thai for example, none of the guardrail is; on the personal-assistant webhook's image and PDF description calls it evaluates only the text, the instruction and the description, not the image or the PDF (a description it blocks or masks is dropped, and the agent gets `[User sent an image]` or the document's file name, with any caption; a PDF summary comes back in `citationsContent` blocks, which AWS does not list among the fields a guardrail evaluates, `text` and `guardContent`, so whether it is guarded is untested and it is treated as unguarded), the `generate-image` prompt invokes its model without it, the image and document blocks `attachments.build_prompt` adds to the agent call are not evaluated (no content filter enables the image modality, and a guardrail has no document modality), a custom agent must pass the guardrail itself, and the prompt-attack filter does not evaluate tool results (A020).

#### M9: Implement SNS signature verification with certificate URL validation on all inbound webhook messages

**Addresses Threats**: T4

- **Status**: Implemented. The webhook verifies each SNS envelope's PKCS1v15+SHA1 signature and fails closed on a missing field, a rejected URL, a fetch or decode error, or a mismatch. The `SigningCertURL` is parsed rather than string-matched: https only, no user info, port 443, a host that fully matches `sns.<region>.amazonaws.com(.cn)` and a `.pem` path. The certificate is fetched from a URL rebuilt from those parts, with a 5-second timeout and no redirects, and its public key is cached per URL (a failed fetch is not cached). `TopicArn` is not pinned (A008).

#### M10: Phone number ID filtering with fail-closed behavior on webhook Lambda

**Addresses Threats**: T4

#### M11: Event API custom Lambda authorizer with constant-time secret comparison and rate limiting

**Addresses Threats**: T3, T7

#### M12: Encryption at rest with AWS-managed and service-owned keys; customer-managed key for data at rest deferred to prod

**Addresses Threats**: T3, T10, T13, T14

- **Status**: Implemented. DynamoDB tables (state, Terraform locks), Secrets Manager and the events SNS topic use AWS-managed KMS keys. Every S3 bucket uses SSE-S3 (Amazon S3 managed keys), SQS queues use SSE-SQS, and the stack's CloudWatch log groups use CloudWatch Logs' default encryption. The admin console's settings table and backend log group use the console's own CMK. The one customer-managed key the stack creates, the recipient grant key (C016, M36), encrypts no stored data: it is a symmetric key that seals only recipient grants, short-lived tokens whose claims also travel in clear, so the baseline has no customer-managed key for data at rest. The inbound WhatsApp SNS topic (C002) and the alarm topic (C039) are unencrypted at rest by default: the service that publishes to each, EUM Social or CloudWatch, cannot use the AWS-managed SNS key, whose key policy cannot be changed to allow it. SNS still stores their messages with disk encryption, and the `sns_kms_key_arn` Terraform variable encrypts both topics with one CMK, whose key policy must grant both publishing services; its validation rejects any alias, `alias/aws/sns` included, but cannot tell an AWS-managed key's ARN from a customer-managed one or check the key policy. With `shared_sns_topic_arn` set the inbound topic belongs to another stack, and the key encrypts the alarm topic only. Until a key is set, Security Hub's SNS.1 control reports both topics; docs/configuration.md (Encrypting the SNS topics with a customer-managed key) gives the key policy and the check that an ARN names a customer-managed key.

#### M13: Least-privilege IAM roles with resource-scoped policies for each Lambda and AgentCore Runtime

**Addresses Threats**: T5, T6, T10, T12, T20

- **Status**: Implemented. The webhook, notification and event Lambdas, the API Gateway authorizer and the AgentCore Runtime each have their own role; the opt-in scheduler Lambda runs with the event handler's role. The runtime role's S3 access is `PutObject`/`GetObject` on the media bucket under `voice/` and `images/`, plus `GetObject` under `media/inbound/` with `enable_inbound_attachments` (under the stack prefix in shared-bucket mode), and the notification role's is `GetObject` on `voice/` and `images/`, the roots it uploads from (M29), so neither can read or write audit trails or another stack's objects. The runtime role's platform policy grants only a workload access token for this stack's runtime identity (`GetWorkloadAccessToken` and `GetWorkloadAccessTokenForJWT`) and denies `GetWorkloadAccessTokenForUserId`; it has no `bedrock-agentcore` wildcard, and Memory is granted by name on the stack's memory (`CreateEvent`, `GetEvent`, `ListEvents`, `DeleteEvent`, `GetLastKTurns`, `SearchMemory`, `RetrieveMemoryRecords`). Its Denies hold over any Allow a project adds: every `social-messaging:` action; `lambda:InvokeFunction` and `lambda:InvokeAsync` on every `<env>-*-{webhook,event,scheduler,event-authorizer,api}` function at any qualifier, and on every `<env>-*-notification` function unqualified, in any Region of the account; `bedrock-agentcore:InvokeAgentRuntime*` on every `<env>_*_runtime-*` runtime, its own included; and every KMS action on the recipient grant key. So the agent makes its direct sends and uploads through the notification Lambda's `runtime` alias, the one qualifier its role's Allow names, where M36 pins the recipient, and a project Allow of `$LATEST` or a version reaches the same grant check; its queued messages, S3 links included, go out through the webhook (M28, M29). The Deny leaves every notification function's qualifiers open, its `runtime` alias and `$LATEST` included, another stack's too: a project Allow could reach one, where its sends are refused, since another stack's key does not verify this stack's grants, but `upload_media` and `health_check`, which need no grant, run. Its schedule access is `GetSchedule` and `DeleteSchedule` on `schedule/default/<prefix>-*` (`<prefix>` is `<env>-<project>`) and `ListSchedules` on `*`, with no Allow for `CreateSchedule`, `UpdateSchedule` or `iam:PassRole`, and a Deny of `scheduler:CreateSchedule` and `scheduler:UpdateSchedule` on `*` and of `iam:PassRole` on `role/<env>-*` for each SMART environment, so the notification Lambda's `schedule` op creates every agent schedule whatever a project Allows (M7, M24). So the `schedule` op builds each agent schedule, whose firings need no grant and go on after the session and the grant end, with the target and Input it chooses, for the phone of a valid grant. A vendored runtime that still creates schedules itself has them refused until `socialagent runtime update` replaces it (M7). Its state table Allow holds only when a request has a partition key and every one matches `+*`, a user partition, whose key is the E.164 phone, and Denies on the table and its indexes refuse a request with any other partition key or with none (`Scan`, an unkeyed PartiQL statement), so it cannot reach the rate limiter's counters, the firing records, the cap leases or the buffered messages (M2, M7, M15). The ECR repository (`<prefix>-agent`) and the agent-code bucket (`<prefix>-agent-code-<account>`) are named exactly and its log writes go only to its own runtime's log groups, so a longer project name matches none of them, and it has no Lambda log read. The notification role's state table access is `dynamodb:PutItem` on `_schedule#` partition keys, for the firing record of a scheduled send, and `PutItem` and `DeleteItem` on `_schedlock#` keys, for the `schedule` op's cap lease (each a `dynamodb:LeadingKeys` condition), so it reads and writes no user's state. It may also `kms:Decrypt` with the grant key under the grant encryption context (M36) and, for the `schedule` op, create, update and read schedules under `<prefix>-*`, list schedules on `*` and pass the scheduler role to EventBridge Scheduler. The webhook and event handler roles may `kms:Encrypt` with the grant key under the same context, and the key policy refuses `kms:Decrypt` to every principal but the notification role, `kms:Encrypt` to every principal but these two roles and any in `recipient_grant_test_minter_arns`, and `kms:CreateGrant` to every principal (C016). The webhook, notification and event roles send only from the stack's number (`whatsapp.phone_number_id`, its ARN or its `phone-number-id-<id>` id, which the plan validates), the webhook and notification roles upload media and the webhook role downloads inbound media only through that number, and the three get no `social-messaging` grant when it is empty, so they cannot send from another number in the account. So that a template send can check that Meta approved the template, they may look up that number's WABA (`GetLinkedWhatsAppBusinessAccountPhoneNumber` on the number) and list templates only on the WABA in `whatsapp.waba_id` (`ListWhatsAppMessageTemplates`), or on every WABA of the account in the stack's Region when it is unset, each action in a statement on the one resource type it is authorized on. The listing returns template names, languages, categories, statuses and quality scores, not bodies. A `waba_id` that is not the number's WABA denies the listing, and the check then lets every template send out unchecked, with a WARNING. Each of the three writes log streams only to its own functions' log groups (the event role's include the scheduler Lambda's), which `modules/lambdas` creates before the functions with a 30-day retention, so the roles need neither `logs:CreateLogGroup` nor `AWSLambdaBasicExecutionRole`, and each role's DLQ grant names only its own functions' DLQs, exactly. The webhook role's only other queue is the message buffer: with message buffering and the state table on, it may `sqs:SendMessage`, `ReceiveMessage`, `DeleteMessage` and `GetQueueAttributes` on `<prefix>-message-buffer`. The template sync role (CodeBuild) looks up only the stack's number, to find its WABA, and lists and creates templates on the WABA in `whatsapp.waba_id`, or on every WABA of the account in the stack's Region when that is empty. Residual: the runtime role reads and writes every user's state partition and the stack's whole memory, every user's conversation included, `DeleteEvent` too. It reads and deletes every schedule under `<prefix>-*`, whose Input holds a phone and the reminder or task text, and that pattern also matches the schedules of a project in the same account, Region and environment whose name is this one's, a hyphen and more (`shop` and `shop-mx`). It lists schedule names, which carry phone digits, across the account and Region. The notification role also lists schedule names across the account and Region (`ListSchedules` on `*`), and its create, update and read on `<prefix>-*` match the same longer project names, so its `schedule` op can upsert a schedule of the grant's user in such a project: a `schedule_id` of `x-reminder-<digits>` becomes `<prefix>-x-reminder-<digits>`, which the owner rule accepts, and the upsert replaces that schedule's target and Input. The Deny patterns match `dev`, `test`, `staging` and `prod`: the stack's environments and the one the admin console adds, and a test keeps the list equal to both roots' validations. A project's own function or runtime whose name matches a pattern is denied too. The webhook role keeps `PutObject`/`GetObject`/`DeleteObject` on every stack bucket in per-stack mode, and on the whole stack prefix in shared-bucket mode, audit trails included; versioning and CloudTrail log-file validation expose tampering but do not prevent it. The Denies also refuse every action but `Get*`, `List*` and invoke on this stack's own Lambdas and their qualifiers, and every action but `Get*` and `List*` on `role/<prefix>-*` and `policy/<prefix>-*`, so a project Allow cannot let runtime code publish a version, change an alias or a function's code or configuration, or write IAM on the stack's roles to delete the Denies. The notification Lambda checks a grant on an invocation with any qualifier, `$LATEST` and a numbered version included, so only an unqualified invocation skips it, and that is the one the Deny refuses: an invoke through an alias that names `$LATEST`, as the `runtime` alias does, is authorized against the function's `:$LATEST` ARN, so a Deny there, or at `:*`, would refuse the alias too. `sns:Publish` is denied on the `<env>-*` topics of each SMART environment and on `shared_sns_topic_arn` when it is set, the inbound `<prefix>-whatsapp` topic and the events topic included, so runtime code publishes none of the inbound messages the webhook answers and none of the events the project's event handlers run. That rests on the Deny alone: the inbound topic's policy allows EUM Social and denies no other principal, the events topic's allows the account, and SNS signs every message it delivers, whoever published it. Residual: these Denies name this stack's resources and the `<env>-*` topics, not a topic or function a project names outside those patterns. They deny no other write a broad project Allow could grant: `sns:Subscribe`, `SetTopicAttributes` and `AddPermission` on the SMART topics, `sqs` receive, purge and send on the stack's queues, `iam:CreateRole` for a role outside `<prefix>-*`, a Lambda Function URL on another SMART stack's notification function, writes to the stack's buckets other than `voice/` and `images/`, log, alarm and CodeBuild changes, and the webhook secret. A project that grants the runtime role broad IAM, SNS, SQS, S3 or CodeBuild actions accepts them (A019).

#### M14: S3 bucket hardening: block public access, deny insecure transport, access logging, lifecycle policies

**Addresses Threats**: T13

- **Status**: Implemented. Lifecycle of the per-stack media bucket (C013; the default, with `shared_runtime_bucket` unset), which is versioned: current objects expire 90 days after they are written, and the data of a deleted or expired object, kept as a noncurrent version, is removed 30 days after it becomes noncurrent; under `media/inbound/`, where the webhook stages inbound images and documents for the agent when `enable_inbound_attachments` is on, both happen after 1 day, S3 honouring the shorter of two overlapping expirations; delete markers with no version left are removed, and multipart uploads left incomplete are aborted after 7 days. The SDK deletes, once it has read them, EUM Social's copy of each inbound voice note, image or document (`media/<media_id>.<ext>`, read by `download_media`) and transcription uploads (`socialagent-transcribe/`), so those are kept about 30 days; nothing deletes a staged attachment, kept about 2 days, or the agent's `voice/` and `images/` files and a copy whose delete failed, kept about 120 days. So staging an attachment leaves its transit copy under `media/` for about 30 days, long after the staged copy is gone; staging straight under `ATTACHMENTS_PREFIX` (`media/inbound/`), with no transit copy, remains to be done. In shared-bucket mode the shared runtime bucket's `stacks/` rule (bootstrap) applies the same 90 and 30 days, staged attachments included: it has no `media/inbound/` rule unless the deployer adds one. S3 runs lifecycle actions asynchronously, so removal can trail these dates. S3 applies the lifecycle to the objects already in the bucket, so on a per-stack bucket deployed before it had the noncurrent rule, the first deploy with the rule makes S3 permanently remove every version already noncurrent for more than 30 days, the backlog of media deleted or expired since versioning was turned on; the plan shows only an in-place update, and a deployer who needs that media copies it out first (`docs/media.md`). The per-stack audit-trails bucket (C014) has no lifecycle rule: its logs, and the version left when one is deleted or overwritten, are kept until the deployer removes them; in shared-bucket mode they sit under `stacks/` and follow its rule. Server access logging is configured on the per-stack media bucket, delivering to the audit-trails bucket under `s3-access-logs/conversation-logs/`, whose policy grants `logging.s3.amazonaws.com` `s3:PutObject` on that prefix, held to the media bucket and the account: S3 needs that grant to deliver to a bucket with ACLs disabled. Those logs are kept with the rest of the audit-trails bucket. The audit-trails bucket, the log destination, does not log its own access: it has no other bucket to log to, and AWS advises against a bucket logging to itself, as S3 logs each delivery as one more access and the bucket would write logs about its own log deliveries forever. So nothing logs object-level access to it; the stack's CloudTrail trail records Bedrock data events only. The admin console's own registry bucket (created only when the console's `shared_runtime_bucket` is empty) does log to itself, under `s3-access-logs/`, as the console has no log bucket; those logs include S3's logs of its own log deliveries, so a lifecycle rule expires them after 90 days and their noncurrent versions a day later, and leaves the stack registrations at the bucket root alone. Delivery has not been checked on a deployed stack. In shared-bucket mode none is configured (A015).

#### M15: Dead Letter Queues for all Lambda functions with 14-day retention for failed message inspection

**Addresses Threats**: T9

- **Status**: Implemented. Lambda does not retry the webhook's SNS invocations or the scheduler Lambda's EventBridge Scheduler invocations (`maximum_retry_attempts = 0`), because a retry runs the handler again, the agent turn and its sends included, so a failed or timed-out event goes straight to the function's DLQ. The webhook and personal-assistant's scheduled task call AgentCore Runtime with botocore retries off, a 5 s connect timeout and a read timeout of at most 100 s that ends 15 s before the Lambda's 120 s timeout, and start no turn with under 10 s left to wait, so a slow turn ends in an error message (the webhook's `timeout` text, the task's fallback) rather than a Lambda timeout. Only a throttled call or one that never connected, neither of which ran a turn, is tried again, up to three tries in all. EventBridge Scheduler delivers at least once and Lambda's async queue can hand one event over twice, so with the state table on, the scheduler Lambda writes a record of each firing (the schedule id and the time it was due, in one conditional put, kept 48 hours) before it runs a built-in send or an `@app.on_schedule` handler, runs nothing for a firing already recorded, and keeps the record when the run fails, so each firing runs at most once; a DynamoDB error writing it runs the firing anyway. On a stack without the scheduler Lambda, a schedule's built-in send (`send_text`, `send_template`, `send_message`) goes to the notification Lambda, which writes the same record before it sends, for a payload with a top-level `schedule_id` only, so `notify`'s sends never touch the state table. Lambda still retries the notification Lambda's async invocations, which `notify`'s sends rely on; for a scheduled send the kept record turns each retry into a duplicate, so the send tries a transient failure again in the handler, and one that still fails reaches no DLQ. Its trace is an ERROR log line naming the schedule, with its phone number cut to the last four digits, and the time it was due; one such error does not set off the error alarm (M16), which needs more than 5 errors in each of two 5-minute periods. Without the state table, or for a schedule created before its Input carried the due time, a firing delivered twice runs twice, and the Lambda that runs it logs one WARNING per cold start for each case. Through the notification Lambda's `runtime` alias the event is read as `operation`, `data` and `grant` only, so a call from the agent runtime is never taken for a schedule's firing and writes no firing record; a refusal there is an answer, not an error, so it reaches no DLQ (M36).

#### M16: CloudWatch alarms on Lambda error rates, P95 duration, throttling, and guardrail interventions

**Addresses Threats**: T2, T7, T9

- **Status**: Implemented. The webhook, notification and event Lambdas, and the opt-in scheduler Lambda, each have an error alarm and the webhook a P95 duration alarm, on the metrics Lambda publishes; the event API's authorizer has none. The agent error-rate and throttling alarms count the `Errors` and `Throttles` metrics AgentCore Runtime publishes for the stack's runtime, by the dimension set it publishes them with (`Resource`, `Operation`, `Name`), so they need no log group; `Errors` is system plus user errors, and an exception in the agent's code counts as a user error. A Bedrock throttle inside the agent is not a runtime throttle and counts only when it fails the turn, as an error. The guardrail intervention alarm, created with the stack's guardrail (`guardrail: stack`, the default), counts `InvocationsIntervened` for that guardrail at the version the stack publishes, the one the runtime and the webhook use, with the `GuardrailArn` and `GuardrailVersion` dimensions, the only per-guardrail set Bedrock publishes; there is no alarm with `guardrail: none`, and a guardrail of the project's own is the project's to alarm on. Every alarm action publishes to the alarm topic (C039), which is unencrypted at rest by default because CloudWatch cannot use the AWS-managed SNS key (`alias/aws/sns`): under that key every alarm action failed and the `alarm_email` subscription received nothing. A notification reaches a person only once `alarm_email` is set and its subscription is confirmed from the email SNS sends.

#### M17: CloudTrail data events for Bedrock model invocations with log file validation

**Addresses Threats**: T10

- **Status**: Implemented. Bedrock records each `Converse` and `ConverseStream` call, and a stream's completion event, as a management event and also as a data event on `AWS::Bedrock::Model`, which the trail selects; a dev stack's trail holds both kinds of call. Not covered: other Regions. The trail and the invocation logging (M32) cover the stack's Region only, and the `generate-image` recipe calls `us-west-2` by default (`IMAGE_MODEL_REGION`).

#### M18: X-Ray active tracing on all Lambda functions for distributed request tracing

#### M19: Cognito authentication with sign-up disabled, 12-char min password, required TOTP MFA for Admin Console

**Addresses Threats**: T8

#### M20: AgentCore Runtime container isolation limiting blast radius of malicious agent code

**Addresses Threats**: T1, T5, T6, T15

#### M21: ECR image scanning on push and lifecycle policy retaining only last 5 images

- **Status**: Implemented. When the stack creates its ECR repository, the repository scans each image on push and a lifecycle rule expires all but the five most recent images; a repository the deployer brings keeps its own settings.

#### M22: Template parameter sanitization for outbound WhatsApp messages

- **Status**: Implemented. Every template parameter is coerced to a string with line breaks replaced by spaces (`sanitize_template_param`) before the send, so an event or agent value cannot carry the newlines for which Meta silently drops a template message.

#### M23: Session binding prevents cross-user data access via phone number manipulation

**Addresses Threats**: T12

- **Status**: Implemented. The webhook derives the AgentCore session and actor ids from the sender's phone in the signature-verified SNS envelope (`whatsapp-session-conversation-<digits>`), never from message content, so a user cannot address another user's session or memory (A009).

#### M24: Object-level authorization on scheduler schedule/list/cancel — scoped to the calling user

**Addresses Threats**: T16

- **Status**: Implemented. `socialagent_runtime.scheduler` reads a schedule's owner from one field of its name, after the configured prefix: the leading digits (`{digits}-…`, as every auto-generated id starts) or the trailing digits after a letters-only label (`{label}-{digits}`). A name outside the prefix, or with the digits anywhere else, belongs to nobody. `list_schedules(phone)` returns only the caller's schedules, and nothing for an empty phone; `cancel(schedule_id, phone)` raises without a phone and refuses a name the phone does not own; `schedule()` needs a phone outside dev mode, refuses an explicit `schedule_id` the phone does not own, and accepts only operation names matching `^[a-z][a-z_]{0,31}$`, so an operation cannot plant another user's digits in a name. Every shipped scheduling tool passes `tool_context.invocation_state["phone"]` and returns an error without one, which tests pin. The notification Lambda's `schedule` op, which makes every agent schedule (M7, M13), applies the same owner rule (`socialagent.scheduler.rules`, a copy that compares normalized phones, held equal to the runtime's by a parity test) to the request's schedule id against the phone of the turn's recipient grant (M36), and refuses a name that phone does not own (`owner`). It builds the schedule's Input itself: `data.phone` is the grant's phone and `schedule_id` the request's, and either key in the request's data is dropped. The scheduler Lambda gives a handler the Input's top-level `schedule_id` over one inside its data. Not covered: `list_schedules` and `cancel` run in the runtime, so their owner checks are runtime code, and the runtime role may read and delete every schedule under the stack's prefix and list schedule names account-wide (M13, A019). A project whose vendored `socialagent_runtime/` predates the list and cancel checks keeps them unchecked until `socialagent runtime update` replaces it (`socialagent deploy` and `dev` warn when the copy differs from the CLI's, and never block); the Lambda checks schedule creation whatever the copy. A schedule keeps the Input it was created with, and a firing sends to that Input's `data.phone`, so a schedule whose Input names a phone other than its owner's keeps sending there; `scripts/audit_schedules.py` lists each schedule's owner and `data.phone`, read-only, and flags `ownerless`, `mismatch` and `unreadable`. The handler-side `EventContext.schedule`, which only project code calls, outside the agent turn, is not covered either.

#### M25: Deployment metrics carry no end-user data and use no separate telemetry channel

**Addresses Threats**: T17

- **Status**: Implemented. The CloudFormation stack created by `infra-terraform/metrics.tf` contains exactly one `AWS::SSM::Parameter` whose value is the opaque vended code `uksb-pool7fymvx`; the same code is repeated in the stack description, which is the only field AWS ingests. No message content, conversation data, usage data, phone number or account identifier is included. The description reaches AWS only through the deployer's own CloudFormation `CreateStack`/`UpdateStack` calls that provision the marker stack in their own account, and AWS reads it from its own CloudFormation control plane; there is no separate telemetry endpoint, no third-party call and no runtime call. The same code is also the `TrackingId` default tag on every taggable resource the deployment creates, so it accompanies those resources' create and tag requests too; the tags are not an ingestion path, and the opt-out does not remove them.

#### M26: Documented single-flag opt-out with no dependants

**Addresses Threats**: T17, T18

- **Status**: Implemented. `enable_deployment_metrics = false` removes the stack, its description and its parameter entirely and plans as one clean destroy; no other resource references either, so nothing else changes. It does not remove the `TrackingId` default tag on every taggable resource the deployment creates, and because this repository publishes the code, those tags still identify the solution to anyone who can read them. The disclosure is where a deployer will actually read it: a callout at the top of the root `README.md` with the opt-out and a table of what is emitted, the Quick Start, the Operational Metrics Collection section of `infra-terraform/README.md` (contents, what is and is not collected, and the extra IAM permissions required), the header comment of `metrics.tf`, and a line that `socialagent deploy` prints while the marker is on. The resource chosen is an SSM Standard parameter rather than a CloudFormation `WaitConditionHandle` specifically so the deployer can read the value back and verify the disclosure instead of taking it on trust.

#### M27: Least-privilege IAM for the marker, and a plan-time guard on its name

- **Status**: Implemented. `infra-terraform/minimal-deploy-policy.json` grants what the marker needs in two statements restricted by resource name rather than `Resource *`: `DeploymentMetricsStack` (create, update, delete and describe the stack, and read its events and template) on stacks named `*-deployment-metrics`, and `DeploymentMetricsParameter` (put, get, delete and tag the parameter; tagging is required because CloudFormation propagates stack tags to it) on parameters named `*/deployment-metrics/tracking-code`. A `lifecycle` precondition on the composed parameter name fails the plan before anything is created if the name could ever begin with the SSM-reserved `aws` or `ssm` prefix, which guards the invariant rather than restricting the adopter's project name. It is linked to neither T17 nor T18 on purpose: it bounds what the deployer may do, not who can read or alter the marker.

#### M28: Outbound recipient and envelope pinning

**Addresses Threats**: T1, T15

- **Status**: Implemented. The webhook sends every message queued inside `socialagent_notify_context()` to the conversation's sender, and logs and drops a different agent-supplied phone. `EUMSocialProvider.send_message`, the only place a payload is spread into a WhatsApp send, drops `messaging_product`, `to`, `type` and `recipient_type` from the payload with a warning, so on the drain, notification and scheduler paths the recipient is always the caller's argument. On the notification Lambda's `runtime` alias, the one qualifier the runtime role's Allow names (M13), and on any other qualifier, every send and typing indicator also needs a recipient grant for its phone (M36), so agent code's direct sends (`immediate=True` and out-of-band) reach only a user whose grant it holds: the user of the turn, unless the code keeps grants (T20). Not covered: on the event and scheduler handlers' paths, and the admin console's, the recipient is whatever the caller passes; a handler is project code, and the console needs an operator (M30).

#### M29: Agent-supplied S3 media uploads limited to the stack's media roots

**Addresses Threats**: T1

- **Status**: Implemented. `upload_media_from_s3` accepts only the stack's media bucket and keys under `voice/` or `images/` (beneath `MEDIA_PREFIX` in shared-bucket mode), the roots the runtime role writes (`local.agent_media_roots`), with no `..`, and fails closed when no bucket is configured, both for `notify.upload_media` and for S3 links in queued messages. The notification role's IAM grants the same two roots, and a test keeps the provider's roots equal to that list. Users' inbound media under `media/` (EUM Social's download copies, and the attachments staged under `media/inbound/`) is not an upload root. On the webhook-drain path the code check is the only control, because the webhook role can read the whole stack prefix (M13). Residual: `upload_media` through the `runtime` alias needs no recipient grant, so code in the runtime can upload to WhatsApp any object under the stack's `voice/` and `images/` roots, which it can already read and write, and each upload is a `PostWhatsAppMessageMedia` call that counts against the account's EUM Social request quotas in the stack's Region. That includes another user's media: the code can read it from the stack's memory or, with `enable_inbound_attachments` and given its key, from `media/inbound/`, write a copy under `voice/` or `images/` and upload the copy with no grant. The media id still reaches only a grant-checked recipient or, through the webhook's drain, the conversation's sender, as any text the code reads can (A019).

#### M30: Admin console authorization: one deny-by-default group check per route, against live Cognito membership

**Addresses Threats**: T8

- **Status**: Implemented. The backend's only authorization layer is `require_group`, applied directly under the route decorator on all 34 routes; a unit test fails on a route that lacks it, has it in the wrong order, or changes level, and every DELETE route needs `admin`. Groups come from a live `AdminGetUser` and `AdminListGroupsForUser` lookup cached for 60 seconds per container: a deleted or disabled user gets no groups, the signed `cognito:groups` claim is used only when Cognito throttles, returns a 5xx or cannot be reached, and any other error denies without caching. Deleting a user signs them out globally first. Residual: a deleted or disabled user keeps access for up to the cache TTL on a container that already cached them, and for the token's life with `AUTH_LIVE_GROUP_CHECK=false`. The groups are global across stacks (A022). The console UI also disables admin-only actions from the `cognito:groups` claim in the ID token; that is presentation only, not a control.

#### M31: Admin console derives sensitive targets server-side and keeps backend exceptions out of responses

**Addresses Threats**: T3, T8

- **Status**: Implemented. `update-sns-destination` needs `admin`, takes the WABA from the stack's bound phone and defaults the topic to the stack's own; a named topic must be an SNS topic ARN in the stack's region published by this stack or by a registered stack on the same WABA, and a shared WABA needs `force: true`. `phone-numbers/bind` (operator) takes the WABA from the phone's EUM Social record and, when no other registered stack shares that WABA, points it at the target stack's own topic; replacing a destination that is no registered stack's topic needs `admin`, since it takes the WABA's events from whatever reads that destination. Both fail closed. While a registered stack that may be on the WABA cannot be checked, because its registry entry or its phone's EUM Social record could not be read, they refuse the change, `force` or not. So a failed lookup never makes a shared WABA look unshared. They read every page of the registry listing, so a stack past the first 1000 is checked too. A shared bind also refuses when it cannot record a sibling's Meta phone number id in the sibling's registry entry. `trigger-event` attaches the stack's event API key and webhook secret only when the registry's `event_api_url` host is an `execute-api` endpoint in the stack's region whose API the registry's `event_api_key_id` is bound to by a usage plan (`GetUsagePlans`), checked before either is read, so the credentials never reach another account's API or an API that key is not bound to; an entry without a key id is refused before any read, and the request follows no redirects. `restart-lambda` accepts only the stack's own Lambda names (`_lambda_suffixes`). Error responses name what failed and give the API Gateway request id; the exception is logged server-side. The exception is send-message, which returns the notification Lambda's error type and message with ARNs and 12-digit account ids masked, so the operator sees the reason (for example a template Meta rejected). `GET /api/settings` (operator) returns a stored Slack webhook URL as a fixed mask. `GET /api/phone-numbers` (operator) lists every number on every WABA linked in the console's region (`GetLinkedWhatsAppBusinessAccount`, granted on this account's `waba/*` resources only), not only the numbers registered stacks hold. send-message has the notification Lambda write the operator's reply to the conversation's AgentCore Memory (`memory_text` for text, `log_to_memory` for templates), so console replies become part of the agent's context.

#### M32: Bedrock model invocation logging carries metadata only

**Addresses Threats**: T13

- **Status**: Implemented. The invocation logging configuration sets text, image, embedding and video data delivery to false, so the logs in the audit-trails bucket hold request metadata (model, caller identity, token counts) and no prompt, completion or image (AS019). The provider exposes no audio flag; the stack invokes no Bedrock audio model. The configuration is one per account and region, so applying the stack sets it for every Bedrock caller in the account, and payloads logged before this setting stay in the bucket until removed. The agent's own Bedrock instrumentation would write each call's whole request to the runtime's log group instead; the stack turns that off (`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false`), and Strands' record of each turn, prompts and replies included, stays there, readable but for the identifiers M6's data protection policy masks when `enable_pii_log_protection` is on.

#### M33: Agent-source archives exclude credentials, state and caches at any depth

- **Status**: Implemented. The archives Terraform uploads for the agent image or zip build drop, at any depth, `.env` and `.env.*` (except `*.example`), `*.pem`, `*.key`, `*.log`, `*.tfstate`, `*.tfstate.backup`, `*.tfvars`, virtualenvs named `.venv` or `venv`, `node_modules`, `.terraform`, tool caches and bytecode, and the CLI's `.socialagent/` directory, so these never reach S3, the image or the zip package. Credential files with other names still ship; secrets belong in Secrets Manager (`socialagent secrets set`).

#### M34: CI supply chain: actions pinned to commit SHAs, dependency updates on a cooldown

- **Status**: Implemented. Every GitHub Actions step names a full 40-character release commit SHA, with the tag in a trailing comment that Dependabot moves with it. Every Dependabot entry waits 7 days before proposing a release, and the uv, pip and npm entries wait 30 days for a major version; security updates are not delayed. CodeQL runs through GitHub's code scanning default setup (Python, JavaScript/TypeScript and the workflows) on pull requests from branches of this repository (a fork's change is first scanned once it merges), pushes to main and weekly. An ASH scan, gitleaks and workflow-lint (actionlint with shellcheck and zizmor) run on every pull request, and every checkout sets `persist-credentials: false`. Not covered: when a deploy rebuilds the Lambda layer (`pip install .` in a checkout; with no checkout above the Terraform root, the layer and the template sync install the SDK from a `smart-socialagent` wheel the CLI uploads: the published wheel of the CLI's version, checked against the sha256 PyPI lists, which catches a file that changed after PyPI recorded it but not a compromised index or a release published by someone with access to the PyPI project or the `pypi` environment, since its trusted-publishing attestation is not verified, an accepted risk, A031)) or the agent image (`requirements.txt`), CodeBuild installs from PyPI the newest versions their ranges allow (the exact `aws-opentelemetry-distro` pin aside), with no lock file, hashes or cooldown, and the blueprint Dockerfiles build on the floating `python:3.12-slim` tag. The blueprint requirements are bounded on purpose: each range caps its major version, and a scaffolded project keeps its `requirements.txt` after `socialagent init`, so a committed exact pin would hold every project on the versions of its release day, while a range takes fixed releases whenever the image is rebuilt, which a deploy does when the project's source changes. The exception is `aws-opentelemetry-distro`, pinned at `==0.24.0`: a project stays on that version until its own `requirements.txt` changes, and a later blueprint change reaches only projects scaffolded after it. That pin requires `opentelemetry-api==1.45.2`, which fixes GHSA-xcq7-p3pf-p88h (`TraceState.from_header` parses a `tracestate` header in quadratic time) and GHSA-mf5v-w3w3-f6cg (parsing a `traceparent` header takes quadratic time). A project scaffolded before it keeps `==0.21.0` or `==0.20.0`, which require `1.44.0`, affected by both, until it changes the pin in its own `requirements.txt`; the runtime reads those headers only from `InvokeAgentRuntime`, which caps `traceState` at 512 characters, and SMART's callers set neither. Dependency scanning of the repository sees those ranges, not the versions an image resolves, and the agent repository's scan on push is ECR basic scanning, which covers OS packages only: a production deployer turns on ECR enhanced scanning (Amazon Inspector) to scan the image's Python packages, or builds from a constraints file it keeps current. The pull-request ASH scan runs in precommit mode (bandit, checkov, cdk-nag, detect-secrets and npm audit), with no Python dependency scanner, so a vulnerable version pinned in `uv.lock` fails no pull-request check.

#### M35: Admin console keeps conversation text out of markup and API paths

**Addresses Threats**: T19

- **Status**: Implemented. The conversation viewer HTML-escapes message text, template names and template bodies before it applies WhatsApp formatting, and only that output reaches the console's one `dangerouslySetInnerHTML` sink; the console's CSP allows `script-src 'self'` only. Every dynamic segment of an admin API path goes through `encodeURIComponent`, and an empty segment, `.` and `..`, which encoding leaves for the URL parser to resolve, are refused before any request is sent. A `[Template: <name>]` line is looked up, and badged as a template, only when the name is a Meta template name (`^[a-z0-9_]{1,512}$`); any other such line is shown as ordinary message text. The template-detail route refuses any other name with a 400 before it reads the registry. The viewer keeps template details in a `Map`, so a name such as `constructor` reads as absent rather than as an `Object.prototype` member, and only for the open conversation: they are fetched each time a conversation opens and dropped when it closes, so a body is never another stack's template of the same name or one fetched before the template changed or the operator signed out. The reply composer starts empty for each conversation too, and lists the templates of that conversation's stack, so a draft, a template picked in one conversation or its preview never carries over to another. One open of a conversation fetches the bodies of at most 10 distinct template names (`MAX_TEMPLATE_LOOKUPS`), the newest first; a line past that shows a placeholder instead of a body, and a line whose lookup failed or found no template says its body could not be loaded. Residual: each lookup is a template-detail request, which costs the admin API up to four EUM Social calls whether or not the name is a template, so an end user who fills a conversation with template lines can make each open of it spend up to 40 calls of the account's EUM Social request quotas in the stack's Region, which AWS sets per operation.

#### M36: Recipient grants: direct sends from agent code go only to a phone named by a current grant

**Addresses Threats**: T1, T6, T15, T20

- **Status**: Implemented. Before each agent turn, the Lambda that starts it mints a recipient grant for the turn's phone and passes it in the payload as `socialagent.grant`: the webhook for a message, the scheduler Lambda for personal-assistant's `invoke_agent` task, and any project handler that calls `invoke_runtime`. The token is `v2.<claims>.<ciphertext>`. Its claims are the E.164 phone, the purpose `send`, the source (the `grant_source` the caller passes, or by default `scheduled` for a session id that starts `scheduled-task-` and `conversation` otherwise) and an expiry 15 minutes ahead, as compact JSON. The ciphertext is `kms:Encrypt` of the same bytes under the stack's grant key (C016, AS022), with the encryption context `socialagent:purpose = recipient-grant` and nothing else; CloudTrail records the context in clear, so it names no phone. The runtime records the turn's grant (`record_turn`, which `create_session_manager` and `create_memory_client` call; a custom agent that uses neither calls it once per turn) and adds it to every notification Lambda call that names a recipient. Through the `runtime` alias the handler reads only `operation`, `data` and `grant`. `send_text`, `send_template`, `send_message`, `send_typing` and `schedule` go ahead only when the grant is well formed, unexpired, expires at most 15 minutes 30 seconds ahead, has the purpose `send` and names `data.phone`, compared after normalizing both. These local checks read the clear claims and run first, so a malformed or stale token costs no KMS call. Then `kms:Decrypt` runs with the same context and with the key's ARN as `KeyId`, which refuses a ciphertext sealed under any other key, and must return exactly the clear claims' bytes, so the send is decided on what KMS decrypted. `upload_media` and `health_check` need no grant, and any other operation is a 400. A refusal is a 403 with one WARNING naming the reason and the masked phone. A transient KMS error is tried once more after 0.5 seconds, then refused with an ERROR. A refusal raises nothing, so Lambda does not retry the send, nothing reaches the DLQ, the error alarm (M16) does not count it, and no direct send or typing indicator learns of it, since the runtime invokes them all asynchronously; a schedule request, which waits for the answer, gets the refusal as `ScheduleRefused`. A failed mint is logged with an ERROR and the turn runs without a grant: its reply still goes out through the Lambda that started it (for a webhook turn, with its queued messages, M28), but its direct sends, typing indicators and schedule requests are refused. KMS calls use 2-second connect and read timeouts and up to three attempts (botocore's `max_attempts` of 2 counts retries), and the whole seconds a mint takes come off the runtime call's read timeout (M15). The runtime role is denied every KMS action on the key, and the notification function unqualified, the one invocation that skips the grant: the notification Lambda checks a grant on an invocation with any qualifier, `$LATEST` included (M13). Only the webhook and event handler roles may `kms:Encrypt` with the key and only the notification role `kms:Decrypt`, each with that context, and the key policy denies those actions to every other principal whatever its IAM policies allow (C016). `recipient_grant_test_minter_arns` adds roles that may encrypt, such as the one `scripts/e2e_test.py` runs as on a test stack. The key policy also denies `kms:CreateGrant` to every principal: the stack uses no KMS grants on the key, and a KMS grant is an allow that neither the key policy nor IAM shows. The key policy still leaves every other KMS action to IAM through the account root, so a principal allowed `kms:PutKeyPolicy` on the key, an administrator for example, can rewrite the policy and then mint a grant for any phone, as can one that can change a minting Lambda's code or assume a test minter role (A011). botocore and urllib3 stay at INFO (M6), so their DEBUG output, which prints request bodies, logs no grant unless code lowers their level afterwards; project code that logs a payload holding a grant is not covered. An architecture test keeps every KMS client and KMS cryptographic call in `src/` and `packages/` inside `socialagent.grants` (blueprint handlers and scripts are not scanned), and Terraform plan tests check the key, the alias, the environments and the policies. Not covered: a grant names a phone and an expiry, not a session or a turn, so code in the runtime that keeps grants can use each one from any session, or from wherever the runtime role's credentials are used, until it expires (T20, A019). The claims also travel in clear beside the ciphertext, so whoever holds a token can read its phone (AS023). The key rotates automatically, yearly by default: KMS keeps the earlier key material to decrypt with and the ARN does not change, so a rotation refuses no grant. Replacing the key changes its ARN in the Lambdas' environment and the IAM policies, and refuses every grant minted in the 15 minutes before. KMS records `Encrypt` and `Decrypt`, with their encryption context, as management events, which the stack's trail, Bedrock data events only (M17), does not select, so they appear only in the account's CloudTrail event history or in a trail of the deployer's own. Dev mode checks no grant. Each agent turn makes one KMS `Encrypt` to mint, and each direct send, typing indicator or schedule request through the `runtime` alias one `Decrypt` to check, and up to six when KMS throttles (two handler tries of three attempts each). That includes a well-formed forged grant, whose claims are in clear and pass the local checks. KMS request quotas are shared by every caller in the account and Region, and the notification function has no reserved concurrency, so a flood of turns (T2, A021), or runtime code that invokes the alias in a loop, can throttle KMS for every workload there. Then turns run without a grant and their direct sends, typing indicators and schedule requests are refused, but no message goes to another phone. A vendored runtime that predates the grant has its direct sends, typing indicators and schedules refused until `socialagent runtime update` replaces it (`socialagent deploy` and `dev` warn). A runtime session keeps the code and environment it started with, so a session started before the stack first had grants has its uploads, direct sends, typing indicators and schedule requests fail until it ends.

### Identified Mitigations

> **Not fully implemented in the baseline.** These are tracked as accepted risks for the non-production default baseline (see A012/A013/A021) and must be implemented by production deployers before processing sensitive data.

#### M2: Implement per-user rate limiting at webhook Lambda level to prevent single-user DoS

**Addresses Threats**: T2

- **Status**: Partially implemented. The webhook limiter (`rate_limit_per_minute`, default 20 messages per user per minute) keeps its counters in the DynamoDB state table, so it is enforced only when that table exists (`features.state_table` / `enable_state_table`, default `false`; the `socialagent.dev.yaml` the personal-assistant and appointment-scheduler blueprints ship turns it on, `socialagent config init` copies it into a file it writes for another environment, and the minimal blueprint leaves it off). Without it every message is allowed and the webhook logs one WARNING at cold start; DynamoDB errors also fail open. Its counters sit under `_ratelimit#` keys, which the runtime role is denied (M13), so agent code cannot reset a user's count. Accepted for the default baseline as A021.

#### M3: Add network egress controls to AgentCore Runtime to prevent data exfiltration by agent code

**Addresses Threats**: T5

- **Status**: Not implemented. VPC-based egress isolation is not part of the default baseline (accepted risk A012); the runtime and Lambdas run in PUBLIC network mode. With no egress control in the baseline, agent code review/signing (M4) is the primary preventive control and is itself a future enhancement (A013). Residual risk for T5/T6 is Medium (consistent with A012): the T5/T6 prerequisite is deploy access to the AgentCore Runtime, i.e. the stack owner, and SMART is single-tenant-per-stack — so the blast radius is the owner's own isolated stack, with no cross-tenant data to reach (T6's "other tenants" do not exist within a stack). Container isolation limits blast radius and least-privilege IAM restricts accessible resources. Production deployers must add egress controls before processing sensitive data.

#### M6: Add PII scrubbing from CloudWatch Logs before storage

**Addresses Threats**: T14

- **Status**: Partially implemented. The SDK names a user in its own log lines by the last four digits of the phone number, however the number is formatted (`mask_phone`: `socialagent.utils.phone` in the Lambdas and blueprint handlers, `socialagent_runtime.phone` in the agent runtime; session, actor and schedule ids built from the number are cut the same way), and outside dev mode those lines carry no message, reminder or template text. botocore and urllib3 are kept at INFO, in the Lambda handlers whatever `LOG_LEVEL` is and in the agent runtime from the import of `socialagent_runtime`, because their DEBUG output prints request and response bodies, including message text and recipient grants. An exception's own text can quote the number, so importing `socialagent` or `socialagent_runtime` installs a log record factory (`install_log_masking`) that puts every record in the process through `mask_phone` before any handler sees it: the message, the traceback, chained exceptions included, which it moves into `exc_text`, clearing `exc_info`, and the stack. OpenTelemetry's `LoggingHandler`, which reads only `exc_info`, gets the exception from the record's `exception.type`, `exception.message` and `exception.stacktrace` attributes, which the factory sets masked; a formatter that reads `exc_info` itself, such as `bedrock_agentcore`'s `RequestContextFormatter`, gets no exception. An exception recorded on an OpenTelemetry span, which ADOT exports and Transaction Search sends to CloudWatch Logs, is masked too: importing `socialagent_runtime` also installs `install_span_masking`, which wraps the SDK `Span`'s `record_exception`, `set_status` and `add_event` (for `exception` events), so `exception.message`, `exception.stacktrace`, the caller's string attributes and the status description are masked before the span ends (#226); other events and span attributes are left as they are. The session manager from `create_session_manager` registers an `AfterToolCallEvent` hook that masks a failed tool's result once, where Strands makes it, so the tool span, the turn's later spans, the session and the model's next request carry the masked text; it covers agents built with that session manager and tools that run in the turn, not as background tasks. Two gaps remain: a WhatsApp message id (`wamid`), which encodes the user's number, is logged whole by the attachment warnings and the `personal-assistant` webhook's PDF warning, and names the staged object under `media/inbound/`; and `mask_phone` cuts each run of five or more digits in free text, so a number an error writes with spaces or dashes inside a sentence is not cut. An exception that escapes a Lambda handler, as a scheduled send that fails permanently does so that its event reaches the DLQ, is printed by the Lambda runtime itself, not through `logging`, so each handler's entry point (`run_handler` in `socialagent.handlers.common`) masks its text in place first, keeping its type and traceback. An exception whose text does not come from its arguments (a `FileNotFoundError` with a filename, an `ExceptionGroup`, a custom `__str__`), or whose masked arguments no longer print or cannot be assigned, escapes instead as a `MaskedHandlerError` whose text names the original type, so `errorType` changes in the Lambda runtime's `[ERROR]` line, the error response and the X-Ray fault. The masking is `mask_phone`'s, so the five-or-more-digit cut that applies to log lines now applies to that escaping text too: an account id in an ARN reads `arn:aws:sts::...9012:…`, and so does a numeric error code of five or more digits, such as one of Meta's WhatsApp error codes, in what synchronous callers read (the admin console's send-failure reason, `upload_media`'s `RuntimeError`), the DLQ's `ErrorMessage` and X-Ray. CloudWatch Logs data protection (`aws_cloudwatch_log_data_protection_policy` with `Deidentify`/`MaskConfig` for phone/email/name identifiers) is applied to the webhook, notification and event Lambda log groups, the scheduler's when `enable_scheduler_lambda` is set, and the agent runtime's (`/aws/bedrock-agentcore/runtimes/<runtime id>-DEFAULT`), and is enabled by default (`enable_pii_log_protection = true`). It masks phone numbers only for the countries in `pii_phone_number_countries` (default `US`, `BR`): CloudWatch Logs has no identifier for Mexico (`+52`), and a principal with `logs:Unmask` reads the original. The runtime's policy adds custom identifiers for a number with a leading `+`, of any country, in the usual formats (spaces, dots, hyphens or parentheses between the groups), for a national number written in groups (two or three digits, then three or four, then four), and for three ids built from the number that reach that log group: the conversation's session id (`whatsapp-session-conversation-<digits>`), a scheduled task's (`scheduled-task-<digits>-scheduled-<schedule id>`) and the schedule id the runtime generates (`<digits>-<operation>-<hash>`), which the `personal-assistant` tools return to the model. A custom identifier's pattern cannot contain parentheses, so the whole id is masked. A bare run of digits without a `+` stays readable, because it cannot be told from a timestamp or an id, and a number written in pairs can keep its last pair readable. AgentCore creates that log group, with no retention: a deploy creates it if AgentCore has not yet, so the policy always has a group to attach to, and keeps its events 30 days, like the Lambda groups'. AgentCore Runtime sets `AGENT_OBSERVABILITY_ENABLED`, under which `aws-opentelemetry-distro` turns on `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`, and the Bedrock instrumentation then writes each model call's whole request (system prompt, restored history, tool inputs and results, image and document bytes) and its reply to that log group. The stack sets it to `false` on the runtime, and a project that wants those records sets it back to `true` under `agent.environment`. Strands' own record of each turn (its input and output, the system prompt, tool inputs and results), which AgentCore Evaluations and the GenAI Observability prompt views read, is kept by choice, under the same policy. Not covered: in the runtime's log group, the text of those Strands records, readable apart from what the identifiers recognise, and events ingested before the policy was attached, which stay unmasked until the 30 days expire them; the `aws/spans` log group, where the agent's spans carry the session id, and so the number, as `session.id`; the admin backend API, which returns unmasked `fullPhone` and plaintext message bodies, a separate data path from log storage; and a project whose vendored `socialagent_runtime/` predates `mask_phone`, the record factory or the span masking, until `socialagent runtime update` replaces it. Remaining work: mask the message id in the SDK's own lines, mask the full number in two paths outside the record factory, neither of them new (a value passed with `extra=`, which logging sets on the record after the factory runs; and a field a formatter or exporter adds itself, such as `RequestContextFormatter`'s `sessionId` and the OTel log records' `session.id`, both `whatsapp-session-conversation-<digits>`, #216), pass AgentCore Runtime a session id that does not hold the number, and mask/authorize-and-audit those API responses. Accepted as a documented residual for the non-production baseline. (M8 — Bedrock Guardrail PII blocking on model I/O — is a distinct control and does not close any of these gaps.)

#### M4: Implement agent code review and signing process before deployment to AgentCore Runtime

**Addresses Threats**: T5, T6, T20

## Assumptions

### A001: AWS Services

**Description**: AWS EUM Social service handles Meta WhatsApp webhook validation and TLS termination

- **Impact**: Reduces scope of Meta webhook signature verification to SNS signature validation only
- **Rationale**: EUM Social is an AWS managed service that abstracts Meta's webhook verification; the system only needs to validate SNS message signatures

### A002: Compute

**Description**: AgentCore Runtime provides network isolation and container sandboxing for agent code

- **Impact**: Agent code from developers runs in an isolated environment, limiting blast radius of malicious or buggy agent code
- **Rationale**: AgentCore Runtime is a managed AWS service with built-in container isolation

### A003: Network

**Description**: All inter-service communication uses AWS SDK with IAM-based authentication over TLS

- **Impact**: No cleartext credentials in transit between AWS services; all connections mutually authenticated via SigV4
- **Rationale**: Standard AWS SDK behavior for all service-to-service calls within the system

### A004: Architecture

**Description**: The system is deployed as a reusable open-source toolkit — developers will write custom agent code

- **Impact**: Custom agent code is an untrusted input vector; the framework must limit what agents can do
- **Rationale**: SMART is designed for third-party developers to build on, meaning agent code quality varies

### A005: Authentication

**Description**: WhatsApp phone numbers serve as user identifiers and session keys

- **Impact**: Phone number spoofing at the Meta layer would allow session hijacking; system trusts Meta's identity binding
- **Rationale**: The system uses phone_number_id from EUM Social SNS payloads as the primary user identifier

### A006: Security

**Description**: Bedrock Guardrails module is enabled by default (`guardrail: stack`), and the ID and version of the chosen guardrail, the stack's or one of the project's own named in `guardrail`, are passed to the AgentCore Runtime and the webhook Lambda

- **Impact**: Installations get content safety filtering (prompt attack detection, PII blocking, and topic denials once a project lists its topics, none by default) on the model calls that pass the guardrail, which in the shipped LLM blueprints are the agent's own calls and the personal-assistant webhook's image and PDF descriptions, on their text only (whether it evaluates a PDF summary, which comes back in `citationsContent` blocks, is untested, so the summary is treated as unguarded). A custom agent must pass it itself; image-generation prompts run without it. Its content, prompt-attack and topic filters (Classic tier) and its profanity filter support English, French and Spanish only and its PII filters 17 languages, and AWS says a guardrail is ineffective in a language it does not support (M8)
- **Rationale**: The `guardrail` Terraform variable defaults to `stack`; one guardrail ID and version are passed to AgentCore Runtime and the webhook Lambda as environment variables, which `agent.environment` may not set

### A007: Storage

**Description**: DynamoDB state table is optional and may not be deployed in all installations

- **Impact**: Installations without state table have no persistent per-user data beyond conversation memory, no per-user rate limiting (A021), no message buffering and no lease on the notification Lambda's per-user schedule cap, so concurrent schedule requests for one user can pass it together (M7)
- **Rationale**: The Terraform module is conditionally deployed via variable toggle

### A008: Residual Risk

**Description**: Threat T4 (SNS forgery) is resolved: the signing certificate is fetched only from an anchored sns.<region>.amazonaws.com (or .com.cn) host, so a forger cannot choose the certificate their signature is checked against, and with phone number filtering a forged message from outside AWS is rejected

- **Impact**: Residual: `TopicArn` is not pinned, so a genuinely SNS-signed message from another topic, in any region or account, verifies, and a verified message can be replayed. Delivering either takes permission to invoke the webhook Lambda directly, an account-level privilege (T10)
- **Rationale**: PKCS1v15+SHA1 signatures (SignatureVersion 1, the topic default) are validated against AWS-issued certificates, and only messages matching the expected phone_number_id are processed; pinning `TopicArn` is an available hardening; SignatureVersion 2 first needs a verifier change, because the verifier is SHA1-only and enabling SignatureVersion 2 on the topic alone would reject every message

### A009: Residual Risk

**Description**: Threat T12 (cross-user session access) is resolved: session IDs derive from validated SNS payload, not user input, making manipulation impossible without SNS signature forgery

- **Impact**: No additional session hardening needed; phone number comes from trusted AWS infrastructure path
- **Rationale**: The phone number used as partition key comes from EUM Social via SNS, both validated by signature verification

### A010: Residual Risk

**Description**: Threat T13 (S3 bucket exposure) is resolved: all 4 public access blocks enabled, bucket policy denies insecure transport, SSE-S3 encryption at rest, and the only URL generated is the `generate-image` recipe's one-hour presigned link to the image it stored, a fallback when the WhatsApp upload returns no media id

- **Impact**: S3 data breach requires IAM credential compromise (covered by T10) not misconfiguration
- **Rationale**: Terraform enforces block_public_acls, block_public_policy, ignore_public_acls, restrict_public_buckets and deny non-TLS access

### A011: Residual Risk

**Description**: Threat T10 (insider admin full compromise) accepted as residual risk: mitigated by CloudTrail auditing, the automatic rotation of the AWS-managed keys, the console CMK and the recipient grant key, and IAM least-privilege but cannot be fully prevented. The grant key's policy allows minting (`kms:Encrypt`) only to the webhook and event handler roles and any `recipient_grant_test_minter_arns`, whatever IAM allows, but leaves key management to IAM through the account root, so an admin who may `kms:PutKeyPolicy` can rewrite that policy and mint grants for any phone, as can anyone who can change a minting Lambda's code or assume a test minter role; and the key's use is recorded only as management events, which the stack's trail does not select (M36)

- **Impact**: Accept residual risk; detective controls provide post-incident forensics capability
- **Rationale**: An AWS account admin inherently has access to override controls; the mitigation is detection and deterrence, not prevention

### A012: Accepted Risk (no network egress isolation)

**Description**: Threats T5/T6 (malicious agent developer) are partially mitigated and carry Medium residual risk. VPC-based egress isolation is not part of the default baseline (accepted risk); the AgentCore runtime and Lambdas run in PUBLIC network mode. Container isolation limits blast radius and least-privilege IAM restricts accessible resources, but there is no network-layer egress control.

- **Impact**: Malicious agent code with an outbound internet path could exfiltrate data to external endpoints. Likelihood is reduced by least-privilege IAM and default-on Bedrock guardrails; the recommended code review/signing control (M4, A013) further reduces the chance of malicious code reaching the runtime.
- **Rationale**: VPC egress isolation is heavier infrastructure deferred to production per the deployer's network policy. Production deployments should add network egress controls before processing sensitive data.

### A013: Accepted Risk / Future Enhancement

**Description**: Agent code review and signing (M4) is documented as a future enhancement. With no VPC egress isolation in the baseline (accepted risk, A012), code review/signing is the primary preventive control against data exfiltration by malicious agent code, not merely defense-in-depth.

- **Impact**: Without code review gates, a malicious agent developer can deploy code that abuses IAM-scoped resources and (absent VPC egress controls) exfiltrate data. Code review/signing reduces the likelihood of such code being deployed.
- **Rationale**: M4 requires organizational CI/CD process changes (approval gates, AWS Signer profiles, trusted developer roles) that vary per deployer. The toolkit recommends it but cannot enforce organizational controls.

### A014: Accepted Risk

**Description**: Threat T7 (compromised external system) remains at Medium residual risk. The Event API rate limit (5 req/s) and secret rotation provide partial mitigation, but a leaked webhook secret enables event injection until rotated.

- **Impact**: A compromised CRM/e-commerce system with valid secret can inject events. Impact bounded by rate limiting and agent behavior (not full system compromise).
- **Rationale**: Full prevention requires per-system mutual TLS or OAuth, which is a future enhancement for high-security deployments. Current controls detect and bound the attack.

### A015: Accepted Risk (static-analysis suppressions)

**Description**: Every suppression in `.ash.yaml` (Checkov, Bandit, detect-secrets, and Semgrep/Opengrep for the wider registry packs) is scoped to one rule in one file and states its category and rationale; most defer a production hardening control to the deployer, and most Semgrep entries repeat the Checkov call on the same control. The most relevant: `CKV_AWS_117` (Lambdas outside a VPC) is the accepted risk in A012 for the data-plane Lambdas; `CKV_AWS_115` (Lambda reserved concurrency) is a production DoS-isolation control left to the deployer; `CKV_AWS_272` (Lambda code signing) requires an organizational AWS Signer profile (the M4 control, A013); `CKV_AWS_124` (stack-event notifications to SNS) is by design on the deployment-metrics stack (C033), which holds one SSM parameter; `CKV_AWS_174` accepts viewer TLS 1.0/1.1 on the admin console's CloudFront distribution, because the default `*.cloudfront.net` certificate pins TLSv1 (a custom domain with an ACM certificate and `TLSv1.2_2021` is the hardening, `docs/admin-console.md`); `CKV_AWS_68` and `CKV2_AWS_29` leave a WAF web ACL on the admin console's CloudFront distribution and on the event API to the deployer, and `CKV_AWS_18` and `CKV_AWS_86` leave server access logging off on the build and artifact buckets, the Terraform state and shared runtime buckets, and the admin console's site bucket and distribution; the per-stack media bucket configures it, delivering to the audit-trails bucket, and so does the console's own registry bucket (created only when the console's `shared_runtime_bucket` is empty), delivering to itself under a lifecycle rule that expires those logs, and each target bucket's policy grants `logging.s3.amazonaws.com`, which S3 needs to deliver to a bucket with ACLs disabled; the audit-trails and template-sync buckets do not log their own access, as AWS advises against a bucket logging to itself; in shared-bucket mode none is configured, and the stack's CloudTrail trail records Bedrock data events only (`infra-terraform/modules/security-logging/main.tf`), so there object-level access to conversation media is not logged until a deployer adds the logging (`SECURITY.md`); `B303` accepts SHA1 because SNS SignatureVersion 1 signs with it (A008); and `iam:PassRole` in the admin console's API policy is required by `UpdateAgentRuntime` and scoped to this account's `*-agentcore-runtime` roles.

- **Impact**: A reader can resolve every suppressed rule ID to a written rationale in `.ash.yaml`, and each one that cites this threat model to the record it cites, without out-of-band context.
- **Rationale**: Suppressions that reference threat-model rationale are explained alongside it, in this document.

### A016: Accepted Risk (bring-your-own-ECR CodeBuild grant)

**Description**: When a stack creates its own ECR repository, the CodeBuild role's push/pull actions are pinned to that repository's ARN; when the deployer brings their own repository, the same actions fall back to `arn:aws:ecr:<region>:<account>:repository/*` — scoped to the deployer's own account and region, never `Resource="*"` and never cross-account.

- **Impact**: During a build, CodeBuild could push/pull any ECR repository in the deployer's own account; the build role is only assumable by the deploy pipeline.
- **Rationale**: The target repository ARN is a deploy-time choice not known to the IaC at plan time, so account+region scoping is the tightest static bound. A deployer can pin the policy to their exact repository ARN.

### A017: Anonymous Deployment Metrics

**Description**: Anonymous deployment metrics are read by AWS from its own CloudFormation control plane; beyond the deployer's own CloudFormation calls that create and update the marker stack, the deploying account initiates no egress for them. The only ingestion path is the stack description, which AWS already sees for every CloudFormation stack, so the marker adds a value to a field AWS reads rather than a channel out of the account.

- **Impact**: Nothing in this repository reads the parameter back, and ingestion cannot be confirmed from the deploying account, so conformance to the documented description format, which ends with the parenthesised tracking code, the `(tag:core)` suffix and the parenthesised solution version (for example `(v2026.10.0)`), is the only assurance.
- **Rationale**: The flag defaults to `true` because ingestion is only via the stack description: adopters who deployed before the marker existed are not counted unless they redeploy or update to a release that includes it, so it ships enabled from the first public release rather than being added later.

### A018: Accepted Risk (deployment-metrics marker tampering)

**Description**: Threat T18 (insider tampering with the deployment-metrics marker) is accepted as residual risk: nothing in the solution stops a principal with write access to the deploying account from altering or deleting that account's own marker stack or overwriting its SSM parameter.

- **Impact**: The impact is limited to AWS's deployment count for this solution. Nothing in the deployment depends on the marker stack or reads its parameter, so the deployment itself is unaffected.
- **Rationale**: The insider already controls the deploying account and the marker stack is that account's own resource, so, as with T10 (A011), this is a risk to accept rather than one the solution can prevent. Deleting the stack does no more than the documented opt-out (M26), which removes the same stack.

### A019: Accepted Risk (malicious agent developer)

**Description**: Threats T5, T6 and T20 (malicious agent developer) are accepted as residual risk: SMART deploys and runs whatever agent code the deployer supplies, and it cannot tell legitimate code from malicious code.

- **Impact**: Malicious agent code, or a dependency of the agent, can use the runtime's IAM permissions and outbound network path, and code in the project's `handlers/` runs in the Lambda functions with their roles, which send to any phone from the stack's number and may mint recipient grants. The runtime role (M13) and container isolation (M20) bound what code in the runtime can reach: against any Allow a project adds for those actions, it cannot call EUM Social, invoke any SMART runtime or any SMART Lambda but a notification function at a qualifier, where a send needs a grant, use the recipient grant key or touch the Lambdas' state partitions, and the notification Lambda sends its direct messages only to the phone of a valid grant (M36). It cannot create schedules itself, only through the notification Lambda's checked `schedule` op (M7): a Deny of `scheduler:CreateSchedule` and `UpdateSchedule` holds against any project Allow (M13). Within those bounds it can read and write every user's state partition and every conversation in the stack's memory; read and delete every schedule under the stack's name prefix, and list schedule names, which carry phone digits, across the account and Region; upload any object under `voice/` and `images/` without a grant (M29), a copy it writes there of another user's media from the stack's memory or, with `enable_inbound_attachments` and given its key, from `media/inbound/` included, and send it to a user whose grant it holds or, through the webhook's drain, to the conversation's sender; and send to each user whose grant it holds, in any number, until the grant expires, and in that time create schedules up to the cap for each whose grant has the source `conversation`, which keep firing after it expires. A grant names a phone, not a session, so code that keeps the grants of all its sessions reaches every user who had a turn in the last 15 minutes (T20). The baseline has no egress control (A012).
- **Rationale**: Deploying agent code requires write access to the deploying account, so the agent developer is a principal the deployer already trusts, as with T10 (A011) and T18 (A018). The preventive controls, code review and signing (M4, A013) and egress isolation (M3), belong to the deployer's own pipeline and network policy, which the toolkit leaves to the deployer.

### A020: Accepted Risk (prompt injection)

**Description**: Threat T1 (prompt injection) is mitigated, not resolved: no control stops a crafted message, document or tool result from steering the model.

- **Impact**: What a steered agent can do is bounded: guardrail prompt-attack filtering on the agent's model calls, in English, French and Spanish (M8), replies pinned to the sender and the WhatsApp envelope pinned against payloads (M28), direct sends, typing indicators and schedule requests pinned to the phone of the recipient grant (M36), schedules scoped to the caller (M24) and checked again and built by the notification Lambda (M7, M24), media uploads limited to the media roots (M29), and the runtime's least-privilege role (M13). A tool a project adds is held to the grant and to the `schedule` op's checks, which run outside the runtime, but not to the rest unless it keeps the same rules: the runtime role reaches every user's state partition and conversation, so a tool that reads them by a phone the model supplies is not scoped to the caller.
- **Rationale**: Prompt injection is an open problem for LLM agents, so the toolkit keeps every agent-reachable action scoped to the calling user instead of relying on the model to refuse. T1 is therefore recorded as Identified with this accepted risk, not Resolved, although every control above is implemented.

### A021: Accepted Risk (rate limiting off by default)

**Description**: Threat T2 (message flood) is only partly mitigated in a default deployment: the per-user rate limiter (M2) needs the DynamoDB state table, which is off by Terraform default and in the minimal blueprint, the one `socialagent init` scaffolds unless told otherwise, so the configured limit of 20 messages a minute is not enforced, and the webhook logs one warning at cold start to say so.

- **Impact**: Any WhatsApp user can drive unbounded paid model and tool calls until the deployer enables the state table. A project scaffolded from the personal-assistant or appointment-scheduler blueprint has it on in the `socialagent.dev.yaml` that `socialagent init` writes, because both keep per-user state, and `socialagent config init --env <env>` copies it into a file it writes for another environment; a project from the minimal blueprint and any file without `features.state_table: true` leave it off. Lambda concurrency and the schedule caps (M7) still bound the damage.
- **Rationale**: The state table is optional (A007) so the smallest deployment stays small. A deployer exposing a bot to the public should set `features.state_table: true` and consider webhook reserved concurrency and AWS Budgets alerts (see `SECURITY.md`). T2 and M2 are therefore recorded as Identified until the limiter works in a default deployment.

### A022: Design Scope (global admin console RBAC)

**Description**: The admin console's three groups apply to every registered stack: `viewer` reads the Stacks page, `operator` reads everything and makes non-destructive changes, and `admin` adds destructive operations, update-sns-destination (a named topic or the forced shared-WABA override), settings and user management. An operator can still point a WABA at a registered stack's own topic through bind, or move it between registered stacks with unbind and bind, but never at a topic outside the registry. There is no per-stack authorization, and the Schedules routes reach every EventBridge schedule in the console's region.

- **Impact**: A console user, or a stolen console credential (T8), can act on every stack the console registers. The registry bucket is a trust input: whoever can write it decides which stacks, topics and event API hosts the console acts on, within the checks of M31. The settings hold one credential, the Slack incoming-webhook URL: only `admin` may set it, and `GET /api/settings` returns it to `operator` and `admin` alike only as a fixed mask (M31).
- **Rationale**: By design for a console run by the one team that owns every stack it registers. Stacks owned by different teams should get one console each.

### A023: Accepted Risk (template approval check fails open)

**Description**: The template approval check that runs before every template send fails open: when the lookup itself fails, because a sending role lacks the grant, `whatsapp.waba_id` names a WABA that is not the number's, or EUM Social throttles or does not answer within its two attempts, the provider sends the template unchecked and logs a WARNING, unless the same Lambda execution environment refused that template within the last 60 seconds (`docs/templates.md`; the lookup grants are in M13).

- **Impact**: A template Meta has not approved can still go out on a failed lookup. EUM Social accepts it and WhatsApp drops it later, reported only as a failed delivery status, so a `personal-assistant` reminder or task result that would have fallen back to text is lost instead. The recipient and the content are the ones the caller asked for, so the loss is delivery, not confidentiality or integrity.
- **Rationale**: The check guards delivery, not authorization. Failing closed would turn a throttled or misconfigured lookup into a refusal of every template send, approved templates included, stopping all business-initiated messages while the lookup fails. The WARNING and the failed delivery status are the trace, and fixing the grant or `whatsapp.waba_id` ends the misconfigured case.

### A024: Accepted Risk (no release branches while the merge gate applies)

**Description**: The repository's rules on `main` and `release/*` require the `merge-gate` status (`.github/workflows/merge-gate.yml`, A025), which passes only for a pull request into `main` and is never set on the commit a `.0` tag points at, so a release branch can be neither cut nor merged into, and every release is tagged on `main` (`CONTRIBUTING.md`, "Releasing").

- **Impact**: A fix for an earlier release line ships only in a new release from `main`, together with everything merged there since the last release. A deployer who needs the fix takes those changes as well, or applies the fix to their own copy.
- **Rationale**: Releasing only from `main` keeps every published release behind the rules `main` has: an approving review for every change and a sign-off for every gated one. A release branch would need a gate of its own for what reaches it, which the repository does not have yet.

### A025: Accepted Risk (repository settings outside the diff)

**Description**: The merge gate holds a pull request into `main` until a maintainer who did not write it signs off on its head commit, unless the pull request changes only the docs and tests that `UNGATED_PATHS` lists (`.github/workflows/merge-gate.yml`, `CONTRIBUTING.md`). What enforces it is GitHub configuration, not repository content: the branch ruleset on `main` and `release/*` (required checks, among them the `merge-gate` status from GitHub Actions, an approval of the most recent push, up-to-date branches, merge commits only, no bypass), the tag rulesets on `v*`, the `merge-gate` and `pypi` environments (required reviewers, self-review prevented, no administrator bypass, branch and tag policies), and the Actions event policy that lets `pull_request_target` start the gate's workflow. A repository administrator can change any of them without a pull request, and nothing in the repository shows it. Separately, a workflow pushed to a branch of this repository runs with a GitHub Actions token that can be given `statuses: write`, so an account that can push branches here can set the `merge-gate` status on any pull request's head, and the status set last is the one that counts.

- **Impact**: An administrator can turn off the gate, the required reviews or the tag protection. An account with write access can pass the gate for a gated pull request without a sign-off, and that pull request still needs an approving review from a maintainer other than its author and the last person to push, unless an administrator has turned that off too. Without the event policy no run starts and the status is never set, so a pull request waits, unless a job named `merge-gate` in another workflow, which the pull request itself can add, reports a check of that name instead.
- **Rationale**: GitHub keeps these controls in settings that a repository's administrators can always change, and push rulesets, which could keep workflow files off other branches, exist only for private and internal repositories. Maintainers read the settings back from the API (`GET /repos/{owner}/{repo}/rulesets/{id}`, `GET /repos/{owner}/{repo}/environments/{name}`, `GET /repos/{owner}/{repo}/actions/policies`) and compare them with the previous reading, so a change shows after the fact. An account with write access is one the project already trusts to push to its branches.

### A026: Accepted Risk (tests and docs are not gated)

**Description**: A pull request that changes only files under `tests/` and the listed docs merges with one approving review and no merge-gate sign-off (A025). Test code runs on the CI runners, in the release workflow and on the machine of anyone who runs the suite.

- **Impact**: In `ci.yml` the tests run with a `contents: read` token and no secrets. The release workflow runs only `tests/test_cli_packaging.py`, with `tests/conftest.py`, from the tagged tree, in its `check` job, which has `contents: read` and no dependency cache; the `build` job starts after it, checks the tree out again and builds without running tests, and only the `publish` job, which runs no repository code, gets the `id-token: write` that PyPI's trusted publishing exchanges for an upload credential. A test therefore cannot reach that credential. The three jobs are one workflow run, though, and `publish` uploads the run's artifact named `dist` without checking that it is the one `build` uploaded. The sdist carries `tests/` and `docs/` as they are in the tagged tree; the wheel, and so an install, has neither. A test merged into `main` runs on the push to `main` with uv's cache on, so it can write the dependency cache that later CI runs, on `main` and on pull requests, restore, and so change what those runs report; every job that restores it has a read-only token, and the release jobs do not use the cache. A tests-only change can also remove or weaken a test that a mitigation names as its check, such as the architecture tests or `tests/test_merge_gate_workflow.py`, so a later gated change that breaks that control passes CI. `CONTRIBUTING.md`, which says how a maintainer signs off and when a sign-off may rely on an earlier review, is among the listed docs: a change to it alters no check, since the workflow and the settings in A025 enforce the gate, but it can mislead a maintainer who follows it. On a developer's machine a test runs with whatever that machine can reach.
- **Rationale**: A change to the tests or the docs alters nothing an installed package or a deployed stack runs, and gating them would put a sign-off on every pull request that only adds or fixes a test or a page. The approving review reads them and refuses one that weakens a test (`AGENTS.md`, rule 6), the sign-off on a gated change is given on its diff, not on CI's result, a maintainer runs a fork's pull request only in a throwaway container (`CONTRIBUTING.md`), and the release workflow keeps the tests away from the upload credential.

### A027: Accepted Risk (deploy policy template grants on every resource)

**Description**: The starting template for the deployer's role, `infra-terraform/minimal-deploy-policy.json`, grants the actions of its `AnyResource` statement on every resource (`*`). Among its actions are Secrets Manager's `GetSecretValue`, `PutSecretValue` and `DeleteSecret`, KMS's `PutKeyPolicy` and `ScheduleKeyDeletion`, CloudTrail's `DeleteTrail` and `PutEventSelectors`, `logs:DeleteLogGroup` and `bedrock:PutModelInvocationLoggingConfiguration`, so a role given the policy as written can delete any secret in the account and read or overwrite any secret whose KMS key it can use, replace the key policy of, or schedule the deletion of, any customer managed key whose key policy lets IAM policies grant access, delete or change any trail, delete any log group and change model invocation logging in any Region, not only the stack's.

- **Impact**: Only the deployer's credentials hold this policy: nothing in a deployed stack assumes it. Two exposures follow. An apply can act on a resource outside the stack, through a mixed-up state or workspace for example. And whoever holds the deployer's credentials can already do more: the policy also grants `iam:CreateRole`, `iam:PutRolePolicy` and `iam:PassRole` on the stack's roles (`<environment>-<project-name>-*`) and `lambda:CreateFunction`, so they can give one of those roles any permission and run code as that role.
- **Rationale**: The policy is a template to scope and complete before use, not a finished least-privilege policy (`infra-terraform/README.md`). Scoping these actions to the stack, by name for Secrets Manager, CloudTrail and CloudWatch Logs and by tag for KMS, whose key ARNs end in a generated id, adds statements the policy has no room for, since it is close to the 6,144 characters IAM allows a managed policy, so the scoping waits for the split of the policy that #245 needs and is tracked in #285. `bedrock:PutModelInvocationLoggingConfiguration` sets the logging of the account in a Region and names no resource, so it stays on `*`. A deployer can move these actions into statements scoped to their own stack's names before attaching the policy.

### A028: Accepted Risk (service-role trust policies without source conditions)

**Description**: Of the roles the stack creates, only the agent runtime role's trust policy has an `aws:SourceAccount` and `aws:SourceArn` condition (`infra-terraform/modules/iam/main.tf`). Every other trust policy names only its service principal: the AgentCore Memory execution role (`infra-terraform/modules/memory/main.tf`), the CodeBuild roles for the Lambda layer, the agent artifact and the template sync (`infra-terraform/packaging.tf`, `infra-terraform/modules/runtime/codebuild.tf`, `infra-terraform/modules/templates/main.tf`), the CloudTrail role that delivers the trail to CloudWatch Logs (`infra-terraform/modules/security-logging/main.tf`), the event API's API Gateway roles (`infra-terraform/modules/event-api/main.tf`), the EventBridge Scheduler and EventBridge roles (`infra-terraform/modules/iam/tool-roles.tf`) and the Lambda execution roles (`infra-terraform/modules/iam/main.tf`, `infra-terraform/modules/iam/tool-roles.tf`, and `infra-terraform/modules/event-api/main.tf` for the event API's authorizer). The admin console's backend Lambda role is the same: its trust policy names only `lambda.amazonaws.com` (`socialagent-admin-console/infra-terraform/modules/api/main.tf`). The console's only other role, its identity pool's authenticated role, is limited to that pool by a `cognito-identity.amazonaws.com:aud` condition, and its policy denies every action (`socialagent-admin-console/infra-terraform/modules/auth/main.tf`).

- **Impact**: An AWS service acting for another account could use one of these roles only if that account could configure the service with it, which takes `iam:PassRole` on the role; this rests on each of these services requiring that permission, in the role's account, from whoever configures it. Within the account, a principal that may pass a role to its service can already act with that role's permissions.
- **Rationale**: These are same-account service roles that the stack's or the console's own Terraform creates, and the stack's deploy policy grants `iam:PassRole` only on the stack's roles. AWS recommends the two conditions against the confused-deputy problem, and the agent runtime role shows the form, but which roles can take them depends on the service. AgentCore Memory, EventBridge Scheduler and EventBridge document both in a role's trust policy, and CodeBuild documents `aws:SourceArn` there, so adding them to those roles is left as hardening, tracked in #364, with a plan test per role and each `aws:SourceArn` built from names rather than from resources, so that it creates no dependency cycle. API Gateway does not provide them when it assumes the account's CloudWatch logging role or an integration's credentials, and AWS says a condition on them stops it from assuming the role, so the event API's two API Gateway roles stay without them. The Lambda execution roles, the console's included, and the CloudTrail role get the conditions only once a deploy shows that their service still assumes them with the conditions in place.

### A029: Accepted Risk (no per-user quota on image generation)

**Description**: The `generate-image` recipe (`recipes/generate-image/tool.py`), which the `personal-assistant` blueprint ships wired in (`blueprints/personal-assistant/src/tools/generate_image.py`), calls Stability SD 3.5 on Amazon Bedrock, in `IMAGE_MODEL_REGION` (`us-west-2` by default), every time the agent calls its tool, with no count per user or per day, and without the guardrail (A006).

- **Impact**: Each call is a paid model invocation. A WhatsApp user can ask for an image in every message, and the model can call the tool more than once in a turn (A020, A030), so the image model's cost grows with what users send. The per-user message limit (M2) bounds it only with the state table on (A021); otherwise only Lambda concurrency, the schedule caps (M7) for scheduled turns, and the account's Bedrock quotas for the model in that Region do.
- **Rationale**: The recipe is example code that a project copies and owns, and the right quota depends on the project's users and budget. A project that keeps the tool can count calls per user with `socialagent_runtime.state`, which needs `features.state_table: true`, and refuse the tool past its limit, and a deployer should set AWS Budgets alerts on the model's cost (`SECURITY.md`).

### A030: Accepted Risk (no cap on an agent turn's model and tool calls)

**Description**: The `personal-assistant` and `appointment-scheduler` blueprints build their Strands `Agent` with no `max_tokens` on `BedrockModel` and no cap on a turn's model and tool cycles or its tokens (Strands' `limits`, unset by default), so a turn runs until the model stops calling tools (`blueprints/personal-assistant/agent.py`, `blueprints/appointment-scheduler/agent.py`). The Lambda that starts a turn stops waiting for it after at most 100 seconds (`RUNTIME_READ_TIMEOUT_SECONDS`, `src/socialagent/constants.py`), but the turn keeps running on the runtime. AgentCore limits a synchronous request to 15 minutes, and it terminates a session's microVM when the session has been idle for `idleRuntimeSessionTimeout` (15 minutes by default; a session processing a request counts as active, and each invocation of the session resets the timer) or when the microVM reaches `maxLifetime` (8 hours by default, counted from the microVM's creation and never reset). The stack sets no lifecycle configuration on the AgentCore Runtime, so the defaults apply, and a turn that does not end on its own runs, at the longest, until its microVM is 8 hours old.

- **Impact**: A turn that loops, through a model error or a steered model (A020), makes paid model and tool calls until it ends, after the user has already had the timeout text, and what it queues then is lost. While its user keeps writing, at least once every 15 minutes, the idle timeout does not end such a turn, since each message resets the timer. Per-user volume stays within A021: the message limit (M2) needs the state table, and the schedule caps (M7) bound scheduled turns. The guardrail still evaluates each model call that passes it (M8).
- **Rationale**: Caps that fit one project's model, tools and tasks cut another's legitimate long turns, such as a multi-step booking or a scheduled task, and the blueprints are starting points that a project copies and owns. A cap that does not depend on the agent's framework is `max_lifetime` in the AgentCore Runtime's lifecycle configuration (60 to 28,800 seconds), which the stack has no variable for: a deployer adds a `lifecycle_configuration` block to `aws_bedrockagentcore_agent_runtime.main` in `infra-terraform/modules/runtime/codebuild.tf`. It bounds how long a looping turn runs, though not how fast it calls the model, and it also ends any legitimate turn still running when its microVM reaches that age. The same block's `idle_runtime_session_timeout` is not a dependable cap on a running turn: a session processing a request counts as active, and each message from the user resets the timer. Inside the agent, a project caps a turn with its framework's own settings: the blueprints' Strands agents take `max_tokens` on `BedrockModel` and Strands' `limits` on their agent calls. An operator can stop one session with `StopRuntimeSession`.

### A031: Accepted Risk (package mode does not verify the SDK wheel's trusted-publishing attestation)

**Description**: With no SMART checkout above the Terraform root, `socialagent deploy` installs the SDK in the Lambda layer and the template sync from the published `smart-socialagent` wheel of the CLI's version (`fetch_published_wheel` in `src/socialagent/cli/_infra.py`; package mode in `infra-terraform/packaging.tf`). The CLI checks the downloaded file against the sha256 PyPI lists for it, and that sha256 comes from the same index as the file. It does not verify the wheel's trusted-publishing attestation, which would show that the file was built by this repository's release workflow.

- **Impact**: The check catches a file that changed after PyPI recorded it. It does not catch a compromised index, or a release published by someone with access to the PyPI project or to the repository's `pypi` environment: such a wheel carries a matching sha256, and its code runs in every Lambda of a stack deployed from it, with those Lambdas' roles, and in the template sync's CodeBuild project. A deploy from a checkout builds the layer from the checkout's source and does not take the SDK from PyPI.
- **Rationale**: Verifying the attestation needs Sigstore (the `pypi-attestations` library), which is heavy for the CLI and must stay out of the Lambda layer. Uploads to PyPI come only from the release workflow, through PyPI trusted publishing and the repository's `pypi` environment, whose required reviewers approve each upload (`.github/workflows/release.yml`). A deployer who does not accept the risk deploys from a checkout, or passes a wheel they built or verified with `deploy --sdk-wheel`. Verification is a later change, in CodeBuild before the install or as an optional extra of the CLI ([ADR-0012](adr/0012-lifecycle-from-the-package.md)).

---
id: ADR-0016
title: "Channels beyond WhatsApp keep the phone as the identity, starting with SMS"
status: Proposed
date: 2026-12-18
deciders: SMART maintainers
supersedes: []
superseded_by: null
tags: [provider, security, identity, channels]
---

# ADR-0016: Channels beyond WhatsApp keep the phone as the identity, starting with SMS

| Status | Date | Deciders |
|---|---|---|
| Proposed | 2026-12-18 | SMART maintainers |

## Context

Issue [#365](https://github.com/awslabs/social-messaging-agent-runtime-toolkit/issues/365) asks for one agent reachable on more channels than WhatsApp. Everything the toolkit does today assumes the end user is an E.164 phone number, and several of those places are security controls, not just keys:

- The runtime role may touch only state partitions whose key starts with `+` (`infra-terraform/modules/iam/main.tf`, the `dynamodb:LeadingKeys` condition on the state table).
- A send outside the agent turn needs a recipient grant for that phone; `verify_grant` refuses any other phone (`src/socialagent/grants.py`), and `normalize_phone` keeps digits only, so a grant cannot name an email address or a user id.
- The webhook pins every queued message to the conversation's sender (ADR-0002).
- A schedule's owner is read from a digit field in its name (`packages/socialagent-runtime/scheduler.py`, `_schedule_owner`; `src/socialagent/scheduler/rules.py`, `owns`), and the per-user schedule cap and lease are keyed by the phone.
- The rate limit, the message buffer, the AgentCore Memory actor id and the session id (`whatsapp-session-conversation-<digits>`) are derived from the phone in both layers (ADR-0006).
- `mask_phone` masks phone-shaped values only, and the monitoring metric filters match session ids by digits.

The runtime contract carries `phone` at the top of the payload and `OutboundMessage` types that are WhatsApp message types (`src/socialagent/types.py`). `SOCIALAGENT_VERSION` is 1. An optional payload key can be added without a version change, as `attachments` was; changing how `phone`, `session_id` or `actor_id` are derived is a contract change that reaches a project only when its runtime is replaced (ADR-0003, ADR-0013).

Channels differ in what identifies the user. SMS and RCS through AWS End User Messaging SMS identify the user by phone and arrive through Amazon SNS, like WhatsApp does through End User Messaging Social. Email identifies the user by an address that is spoofable unless its authentication verdicts are checked. A web chat has no address at all until the end user signs in. Telegram, Instagram and LINE need a third-party token and calls outside AWS, which ADR-0010 rejected for WhatsApp for reasons that apply to them too.

Public AWS samples were reviewed for prior art: the [chat orchestrator for generative AI conversations](https://github.com/aws-samples/sample-chat-orchestrator-for-generative-ai-conversations) (SMS, RCS and WhatsApp, one SNS topic and trigger per channel into one message envelope, one outbound processor per channel, keyed by address without the channel), the [communication developer services reference architectures](https://github.com/aws-samples/communication-developer-services-reference-architectures) (Pinpoint's `(channel type, address)` endpoint model) and the [SES autonomous replies samples](https://github.com/aws-samples/sample-ses-autonomous-replies) (an opaque reader id mapped from the email address, recipient pinned by SES, the runtime invocable only by the Reply action's role). None has a web chat with end-user sign-in.

## Decision

Proposed: the first channel after WhatsApp is SMS through AWS End User Messaging SMS, added as a second provider behind `MessageProvider`, and the end user stays identified by `(channel, phone)`:

- WhatsApp keys stay byte for byte as they are: state partitions, session ids, actor ids, schedule names, grants. No existing conversation loses its history.
- The webhook adds an optional `socialagent.channel` to the runtime payload, absent meaning `whatsapp`, so `SOCIALAGENT_VERSION` stays 1 and an older runtime copy keeps working.
- SMS conversations get their own session prefix (`sms-session-conversation-<digits>`), so memory is per channel.
- A grant names its channel, and the notification Lambda and the webhook drain send only on the conversation's channel to the conversation's sender.
- The SMS provider is the only place that builds a `pinpoint-sms-voice-v2` client, as `providers/eum_social.py` is for `socialmessaging`, and the runtime role is denied SMS sends as it is denied `socialmessaging`.
- Carrier keywords (STOP, HELP and configured keywords) and duplicate SNS deliveries start no agent turn.

A channel without a phone number (email, a signed-in web chat) is out of scope here and needs its own record, because it forces the identity change this record avoids.

Question for the maintainers: one stack serving both channels as above, or one channel per stack first (Alternative C) with the same payload field and session prefix, and both channels in one stack in a later release?

## Alternatives considered

- **B: an opaque user id with a `(channel, address)` mapping table**, minted on first contact as the SES sample does. The only shape that models one person on several channels or a signed-in web chat, and its ids carry no phone number, which would close part of the log-masking gap (M6 in `docs/threat-model.md`). It changes every key, session id and actor id, so existing conversations are left behind without a migration, it likely needs a `SOCIALAGENT_VERSION` change, and linking two addresses to one person needs proof that both belong to them. Deferred until a channel without a phone number is in scope.
- **C: one channel per stack**, through the existing `SOCIALAGENT_PROVIDER` switch (`src/socialagent/config.py`, `src/socialagent/app.py`). The smallest change, and every control holds unchanged because SMS addresses are phones. A team wanting both channels deploys two stacks, with no shared state or memory, and agent code that uses WhatsApp-only features has to check its provider. It does not give one agent several channels in one stack. Kept as the possible first step (see the question above).
- **Email through SES invoking the runtime directly**, as the SES samples do. It skips the webhook, grant minting, the rate limit and SMART's session naming, against ADR-0004's single invocation path and ADR-0002. Email, when it comes, would go through SNS into the webhook like the other channels.
- **Third-party channels (Telegram, Instagram, LINE).** A long-lived third-party token, a webhook endpoint outside AWS and a second trust boundary, which ADR-0010 rejected for WhatsApp. Rejected for the same reasons.

## Consequences

- Existing WhatsApp stacks and projects are unaffected until they turn SMS on.
- SMS has no typing indicator, read receipts, reactions, interactive messages or template registry. `MessageProvider` must say which methods a provider may refuse, and the rich-messages recipe and blueprints that use interactive messages need a text fallback on SMS.
- Origination numbers need registration before any test (10DLC or toll-free in the US), so the test bench needs a registered number.
- The inbound SNS topic policy, the webhook's role and the monitoring metric filters gain an SMS principal, permissions and session pattern.
- Per-user state: whether WhatsApp and SMS share one partition per phone is open (below). Sharing lets the agent see what the user did on the other channel; separating them needs a key prefix the state IAM condition can match.
- Schedules need the channel in their name in a field the owner parser reads, or one user's schedules on two channels collide; the per-user cap is then per channel or per phone (open).
- Planned, not shipped: the SMS provider, the payload field, the grant claim, the Terraform for the SMS topic and permissions, and the admin console's channel column.
- Before this record is Accepted, the implementation's tests must prove:
  - Replies, queued sends and `immediate=True` sends go only to the sender on the sender's channel; a queued message naming the same phone on the other channel is pinned or dropped (extends `tests/test_webhook.py::test_handler_pins_queued_recipient_to_sender` and `tests/test_outbound_envelope.py`).
  - A grant minted for `(sms, +X)` is refused for `(whatsapp, +X)` and the other way round.
  - For an existing WhatsApp user, `session_id`, `actor_id`, state keys and schedule names are byte-identical before and after, and a restored session finds its history.
  - An SMS conversation's history survives a restore (`stop-runtime-session`, then a new message).
  - State, schedules (`list_schedules`, `cancel`, the cap) and the rate limit cross channels only as the decision says.
  - The runtime role cannot call SMS send APIs, and a plan test pins the state table conditions (extends `infra-terraform/tftest/recipient_grant_infra.tftest.hcl`).
  - STOP, HELP and duplicate SNS deliveries start no agent turn.
  - Log masking covers every new id format (extends `tests/test_log_masking.py`).
  - A runtime copy without `channel` support keeps working against the new Lambdas.

## Open questions

- One stack with both channels, or one channel per stack first?
- Does per-user state, the schedule cap and the rate limit belong to the phone (shared across channels) or to `(channel, phone)`?
- Does this record wait for ADR-0009 (direct sends and delivery records) and ADR-0013 (the deploy supplies the agent runtime), since both change the send path and how a runtime change reaches projects?
- RCS uses the same service and inbound payload as SMS; does it come in the same release?

## Enforced by

Nothing yet.

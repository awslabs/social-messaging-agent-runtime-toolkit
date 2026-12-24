# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Notification Lambda handler: sends outbound WhatsApp messages (templates, text,
rich messages) and writes them to AgentCore Memory.

Invocation payload format (internal — constructed by socialagent_runtime.notify and EventContext)::

    {
        "source": "socialagent",
        "operation": "send_template" | "send_text" | "send_message" | "send_typing" | "upload_media",
        "data": { "phone": "+52...", ... }
    }

On a stack without the scheduler Lambda, EventBridge Scheduler invokes this
Lambda too, for the three sends a schedule can make there (``send_template``,
``send_text``, ``send_message``), with ``schedule_id`` and ``scheduled_time``
at the top level of the payload. Such a send runs at most once per firing,
recorded in the state table as the scheduler Lambda records one
(:class:`~socialagent.handlers.scheduled.FiringRecord`). A recorded send tries
a transient failure again itself: kept when the send fails, the record makes
Lambda's own retry of it run nothing. One that runs unrecorded keeps Lambda's
retries instead. A payload with no ``schedule_id`` (``notify``, the admin
console) is sent as before and touches no state: ``notify``'s get Lambda's
async retries, and the console's, invoked with ``RequestResponse``, get none.

The agent runtime invokes the Lambda through its ``runtime`` alias, and any
qualified invocation, a version or ``$LATEST`` included, is held to the same
rules. There the event is read as ``operation``, ``data`` and ``grant`` alone, and a send, or a
``schedule`` request, goes ahead only with a recipient grant for
``data["phone"]`` (:mod:`socialagent.grants`). ``schedule`` creates the
schedule the runtime asks for after checking it again here
(:mod:`socialagent.scheduler.rules`), with the phone from the grant. Every
answer on that path is a status in the body, never an exception.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from socialagent.config import ScheduleOpConfig, SocialAgentConfig
from socialagent.constants import OUTBOUND_GAP_SECONDS, SCHEDULED_TIME_ATTRIBUTE
from socialagent.grants import GrantRefused, verify_grant
from socialagent.handlers.common import log_delivered, run_handler, send_and_log
from socialagent.handlers.event import SchedulerUnavailableError, check_schedulable
from socialagent.handlers.scheduled import (
    Delivery,
    FiringRecord,
    firing_label,
    send_message_retried,
    send_text_chunks,
    with_retry,
)
from socialagent.memory.writer import SocialAgentMemoryWriter
from socialagent.providers import MessageProvider, TemplateNotApprovedError
from socialagent.scheduler import rules
from socialagent.scheduler.eventbridge import _create_schedule
from socialagent.state.table import SocialAgentState
from socialagent.templates.registry import TemplateRegistry
from socialagent.types import OutboundMessage
from socialagent.utils.phone import mask_phone

logger = logging.getLogger(__name__)

# The operations a qualified invocation runs only with a grant for data["phone"].
_GRANTED_OPERATIONS = frozenset(
    {"send_text", "send_template", "send_message", "send_typing", "schedule"}
)
_REFUSED = {"statusCode": 403, "body": "refused"}
# botocore already retries KMS inside one call (grants._KMS_CONFIG); one more
# call after a pause covers a throttle that outlasts those.
_GRANT_RETRY_DELAY_SECONDS = 0.5
# A schedule request holds the user's cap lease while it counts and creates;
# another request for the same user tries again after a pause, then gives up.
# It outlasts the function's 60 s timeout, so a request that dies at the timeout
# cannot see its lease expire while it still counts and creates; a test keeps
# the two apart.
_LEASE_SECONDS = 90
_LEASE_TRIES = 3
_LEASE_RETRY_DELAY_SECONDS = 0.5


def _invoked_with_a_qualifier(context: object) -> bool:
    """True when ``context`` names any version or alias as the qualifier.

    A qualified function ARN has 8 fields and the qualifier last; an
    unqualified one (EventBridge Scheduler, the admin console) has 7. Any
    qualifier needs a grant, not only ``runtime``: the runtime role's Deny names
    only the unqualified function (an invoke of the ``runtime`` alias, which
    names ``$LATEST``, is authorized against the ``$LATEST`` ARN, so a Deny
    there would refuse the alias), and the check covers every invoke the role
    can make, ``$LATEST`` and any version included.
    """
    arn = getattr(context, "invoked_function_arn", None)
    if not isinstance(arn, str):
        return False
    return len(arn.split(":")) == 8


def _bad_request(reason: str) -> dict:
    return {"statusCode": 400, "error": reason}


async def _verified_claims(grant: object, phone: str, operation: str) -> dict | None:
    """The grant's claims when it lets ``operation`` go to ``phone``, else None.

    A refusal logs one WARNING. A transient KMS error (verify_grant raises
    only those) is tried once more, then logs one ERROR. Neither raises, so
    Lambda does not retry the runtime's async ``notify`` into the DLQ.
    """
    for attempt in (1, 2):
        try:
            return await asyncio.to_thread(verify_grant, grant, phone=phone)
        except GrantRefused as refusal:
            logger.warning(
                "Grant refused (%s): %s to %s",
                refusal.reason,
                operation,
                mask_phone(phone),
            )
            return None
        except (ClientError, BotoCoreError) as exc:
            if attempt == 1:
                await asyncio.sleep(_GRANT_RETRY_DELAY_SECONDS)
                continue
            logger.error(
                "Grant not checked, KMS unavailable (%s): %s to %s refused",
                type(exc).__name__,
                operation,
                mask_phone(phone),
            )
    return None


def _own_unqualified_arn(invoked_arn: str) -> str:
    """This function's ARN without the alias, in the invoked partition and Region."""
    return ":".join(invoked_arn.split(":")[:7])


def _count_owned_schedules(client, phone: str, prefix: str) -> int:
    """The schedules under ``prefix`` that belong to ``phone``; raises on any error."""
    list_kwargs: dict = {"MaxResults": 100}
    if prefix:
        list_kwargs["NamePrefix"] = prefix
    count = 0
    while True:
        resp = client.list_schedules(**list_kwargs)
        count += sum(
            rules.owns(s.get("Name", ""), phone, prefix)
            for s in resp.get("Schedules", [])
        )
        next_token = resp.get("NextToken")
        if not next_token:
            return count
        list_kwargs["NextToken"] = next_token


def _schedule_exists(client, name: str) -> bool:
    """True if ``name`` exists, so a create at the cap is an update.

    Any error reads as "does not exist", which at the cap refuses the request.
    """
    try:
        client.get_schedule(Name=name)
    except (ClientError, BotoCoreError):
        return False
    return True


async def _take_cap_lease(state: SocialAgentState | None, pk: str) -> str | None | bool:
    """The user's cap lease token, ``None`` with no table, ``False`` when busy."""
    if state is None:
        return None
    for attempt in range(_LEASE_TRIES):
        token = await state.lease(pk, "cap", _LEASE_SECONDS)
        if token is not False:
            return token
        if attempt < _LEASE_TRIES - 1:
            await asyncio.sleep(_LEASE_RETRY_DELAY_SECONDS)
    return False


# Set once this execution environment has logged that the cap runs unleased.
_warned_no_lease_table = False


async def _handle_schedule_op(
    claims: dict,
    data: dict,
    cfg: ScheduleOpConfig,
    state: SocialAgentState | None,
    invoked_arn: str,
) -> dict:
    """Create the schedule the runtime asks for, checked again and built here.

    ``data`` is the request: ``operation``, the schedule's own ``data``,
    ``schedule_id``, ``expression`` and an optional ``timezone``. The phone the
    schedule sends to is the grant's, whatever the request carries, and the
    target, role and Input are this Lambda's, as the runtime built them. A
    schedule that starts an agent turn gets ``MIN_CRON_INTERVAL_MINUTES`` of
    notice (:func:`rules.check_notice`): a one-shot due sooner is ``too_soon``,
    and a recurring one gets a ``StartDate`` that far ahead.
    Answers ``200 {schedule_id}``, ``400 {error}`` or the 403 refusal.
    """
    global _warned_no_lease_table
    phone: str = claims["phone"]
    if claims.get("src") == "scheduled":
        # A scheduled task's turn may not schedule again: it would renew itself.
        logger.warning("Schedule refused for a scheduled task: %s", mask_phone(phone))
        return _REFUSED
    operation = data.get("operation")
    try:
        rules.validate_operation(operation)
    except ValueError:
        return _bad_request("operation")
    try:
        check_schedulable(operation, scheduler_lambda=bool(cfg.scheduler_lambda_arn))
    except SchedulerUnavailableError:
        return _bad_request("not_schedulable")
    try:
        expression = rules.validate_expression(data.get("expression"))
    except ValueError:
        return _bad_request("expression")
    timezone = data.get("timezone")
    if timezone is not None:
        try:
            rules.validate_timezone(timezone)
        except ValueError:
            return _bad_request("timezone")
    # Before the existence check, so moving an existing task sooner is refused.
    try:
        start_date = rules.check_notice(
            operation, expression, timezone, now=datetime.now(UTC)
        )
    except ValueError:
        logger.warning(
            "Schedule refused, %s needs %d minutes' notice: %s",
            operation,
            rules.MIN_CRON_INTERVAL_MINUTES,
            mask_phone(phone),
        )
        return _bad_request("too_soon")
    schedule_id = data.get("schedule_id")
    inner = data.get("data", {})
    if (
        not isinstance(schedule_id, str)
        or not schedule_id
        or not isinstance(inner, dict)
    ):
        return _bad_request("bad_request")
    prefix = cfg.scheduler_prefix
    name = rules.schedule_name(prefix, schedule_id)
    if not rules.owns(name, phone, prefix):
        return _bad_request("owner")
    # The phone and id are set below from the grant and the request.
    inner = {k: v for k, v in inner.items() if k not in ("phone", "schedule_id")}

    region = invoked_arn.split(":")[3]
    lock_pk = "_schedlock#" + hashlib.sha256(phone.encode()).hexdigest()[:32]
    try:
        token = await _take_cap_lease(state, lock_pk)
    except (ClientError, BotoCoreError) as exc:
        logger.error(
            "Schedule refused, cap lease unavailable (%s): %s",
            type(exc).__name__,
            mask_phone(phone),
        )
        return _bad_request("cap_unavailable")
    if token is False:
        return _bad_request("busy")
    if token is None and not _warned_no_lease_table:
        _warned_no_lease_table = True
        logger.warning(
            "No state table: the per-user schedule cap is counted without a "
            "lease, so requests for one user that run at once can pass it together."
        )
    try:
        client = boto3.client("scheduler", region_name=region)
        try:
            count = await asyncio.to_thread(
                _count_owned_schedules, client, phone, prefix
            )
        except (ClientError, BotoCoreError) as exc:
            # Fail closed: a cap that cannot be counted does not hold.
            logger.error(
                "Schedule refused, schedules not counted (%s): %s",
                type(exc).__name__,
                mask_phone(phone),
            )
            return _bad_request("cap_unavailable")
        if count >= cfg.max_schedules_per_user and not await asyncio.to_thread(
            _schedule_exists, client, name
        ):
            # A create on an existing name updates it, so only a new one counts.
            # The cap travels with the refusal, so the runtime names this
            # Lambda's limit rather than its own copy of it.
            return {**_bad_request("limit"), "max": cfg.max_schedules_per_user}
        input_payload = {
            "source": "socialagent",
            "operation": operation,
            "data": {**inner, "phone": phone},
            "schedule_id": schedule_id,
            # EventBridge fills in when the firing was due, so the Lambda it
            # targets runs each firing at most once.
            "scheduled_time": SCHEDULED_TIME_ATTRIBUTE,
        }
        try:
            await asyncio.to_thread(
                _create_schedule,
                name,
                expression,
                cfg.scheduler_lambda_arn or _own_unqualified_arn(invoked_arn),
                cfg.scheduler_role_arn,
                input_payload,
                region,
                recurring=expression.startswith("cron("),
                timezone=timezone,
                start_date=start_date,
            )
        except (ClientError, BotoCoreError) as exc:
            logger.error(
                "Schedule not created (%s): %s for %s",
                type(exc).__name__,
                operation,
                mask_phone(phone),
            )
            return _bad_request("scheduler")
    finally:
        if token:
            try:
                await state.release(lock_pk, "cap", token)
            except (ClientError, BotoCoreError) as exc:
                # The lease expires on its own; the schedule's answer stands.
                logger.error(
                    "Cap lease not released (%s): %s",
                    type(exc).__name__,
                    mask_phone(phone),
                )
    return {"statusCode": 200, "schedule_id": schedule_id}


async def _handle_runtime_call(
    event: dict,
    context: object,
    dispatch: Callable[[dict, object], Awaitable[dict]],
    cfg: ScheduleOpConfig,
    state: SocialAgentState | None,
) -> dict:
    """An invocation through the ``runtime`` alias or any other qualifier.

    Only ``operation``, ``data`` and ``grant`` are read; a send that passes its
    grant goes to ``dispatch`` (the handler every other invocation reaches)
    with the first two alone, so it is never taken for a schedule's firing.
    """
    operation = event.get("operation", "")
    data = event.get("data")
    grant = event.get("grant")
    if operation in ("health_check", "upload_media"):
        if operation == "upload_media" and not isinstance(data, dict):
            return _bad_request("bad_request")
        return await dispatch({"operation": operation, "data": data}, None)
    if operation not in _GRANTED_OPERATIONS:
        logger.warning("Unknown notification operation: %s", operation)
        return {"statusCode": 400, "body": f"unknown operation: {operation}"}
    if not isinstance(data, dict):
        return _bad_request("bad_request")
    phone = data.get("phone")
    if not isinstance(phone, str) or not phone:
        return _bad_request("bad_request")
    claims = await _verified_claims(grant, phone, operation)
    if claims is None:
        return _REFUSED
    if operation == "schedule":
        return await _handle_schedule_op(
            claims, data, cfg, state, context.invoked_function_arn
        )
    return await dispatch({"operation": operation, "data": data}, context)


async def _attempt(
    label: str,
    send: Callable[[], Awaitable[object]],
    *,
    retry: bool,
    context: object = None,
) -> None:
    """Make one send: once, or with retries.

    Lambda's async retries cover a send from ``notify``, and a schedule's send
    that ran unrecorded. A recorded one gets none from Lambda (the record
    turns a retry into a duplicate), so it tries a transient failure again
    here (``retry``), as the scheduler Lambda does, while the Lambda
    (``context``) has time for it.
    """
    if retry:
        await with_retry(label, send, context=context)
    else:
        await send()


async def _handle_send_template(
    data: dict,
    provider: MessageProvider,
    memory_writer: SocialAgentMemoryWriter,
    registry: TemplateRegistry | None,
    *,
    retry: bool = False,
    context: object = None,
    label: str = "send_template",
) -> None:
    """Send a template message and optionally log the rendered body to memory."""
    phone: str = data["phone"]
    name: str = data["template_name"]
    params: list[str] = data.get("params", [])
    language: str = data.get("language", "es_MX")

    await _attempt(
        label,
        lambda: provider.send_template(phone, name, language, params),
        retry=retry,
        context=context,
    )

    if data.get("log_to_memory"):
        try:
            memory_text = (
                registry.render(name, params) if registry else f"[Template: {name}]"
            )
        except (KeyError, ValueError):
            memory_text = f"[Template: {name}]"
        await log_delivered(memory_writer, phone, memory_text)


async def _handle_send_text(
    data: dict,
    provider: MessageProvider,
    memory_writer: SocialAgentMemoryWriter,
    *,
    retry: bool = False,
    gap: float = OUTBOUND_GAP_SECONDS,
    context: object = None,
    label: str = "send_text",
) -> None:
    """Send a plain-text message and optionally log it to memory."""
    phone: str = data["phone"]
    text: str = data["text"]
    memory_text: str = data.get("memory_text", "")
    if retry:
        # One chunk at a time, each tried on its own: retrying the whole call
        # would send the chunks already delivered again. They are paced as the
        # provider paces the chunks of a send from notify.
        await send_text_chunks(provider, phone, text, label, gap=gap, context=context)
        if memory_text:
            await log_delivered(memory_writer, phone, memory_text)
    elif memory_text:
        await send_and_log(provider, memory_writer, phone, text, memory_text)
    else:
        await provider.send_text(phone, text)


async def _handle_send_message(
    data: dict,
    provider: MessageProvider,
    memory_writer: SocialAgentMemoryWriter,
    *,
    retry: bool = False,
    gap: float = OUTBOUND_GAP_SECONDS,
    context: object = None,
    label: str = "send_message",
) -> None:
    """Send a rich OutboundMessage and log its memory_text to memory."""
    phone: str = data["phone"]
    msg = OutboundMessage(type=data["type"], payload=data.get("payload", {}))
    memory_text: str | None = data.get("memory_text")
    if retry:
        # A text-type message a chunk at a time, as send_text: the provider
        # chunks it inside one call, which a retry would send again whole.
        await send_message_retried(
            provider, phone, msg, label, gap=gap, context=context
        )
    else:
        await provider.send_message(phone, msg)
    if memory_text:
        await log_delivered(memory_writer, phone, memory_text)


async def _handle_upload_media(data: dict, provider: MessageProvider) -> dict:
    """Upload media from S3 to WhatsApp and return its media_id."""
    media_id = await provider.upload_media_from_s3(data["bucket"], data["key"])
    return {"statusCode": 200, "body": json.dumps({"media_id": media_id})}


async def _handle_send_typing(data: dict, provider: MessageProvider) -> None:
    """Re-emit the WhatsApp typing indicator. Never writes to memory.

    Typing indicators are ephemeral and order-independent, so this is safe to
    invoke mid-turn (from socialagent_runtime.notify.send_typing) without corrupting the
    toolUse/toolResult sequence in AgentCore Memory.
    """
    await provider.send_typing(data["phone"], data["message_id"])


def make_notification_handler(
    provider: MessageProvider,
    memory_writer: SocialAgentMemoryWriter,
    registry: TemplateRegistry | None = None,
    state: SocialAgentState | None = None,
    config: SocialAgentConfig | None = None,
    schedule_config: ScheduleOpConfig | None = None,
) -> Callable:
    """Return a Lambda-compatible async handler for outbound notifications.

    Routes by ``operation`` field in the payload:

    - ``send_template``: render and send a pre-approved template.
    - ``send_text``: send a plain-text message.
    - ``send_message``: send a rich OutboundMessage.
    - ``send_typing``: re-emit the WhatsApp typing indicator (no memory write).
    - ``upload_media``: upload an S3 object to WhatsApp, returning its media_id.

    A send that EventBridge Scheduler delivers (the payload has a top-level
    ``schedule_id``) runs at most once per firing while the state table is on,
    as on the scheduler Lambda: a delivery of a firing already recorded returns
    200 ``duplicate`` and sends nothing. The record is written before the send
    and kept when it fails, so neither a repeated delivery nor Lambda's async
    retry sends it again, and the send tries a transient failure again itself.
    A send that still fails raises, and it does not reach the DLQ: Lambda's
    retry of it finds the record and answers ``duplicate``. Its ERROR line,
    which names the schedule (masked) and the time it was due, is its trace;
    one error does not set off the Lambda's error alarm. A DynamoDB error
    writing the record sends anyway.
    Without the table, or for a payload with no ``scheduled_time``, the send
    runs unrecorded and the handler logs one WARNING for each case per
    execution environment. A send that runs unrecorded, a DynamoDB error's
    included, is tried once per invocation: Lambda's async retries still run
    it again, and each claims the firing again. So after a DynamoDB error, the
    first retry the table answers records it, and from there it is a recorded
    send. A send with no ``schedule_id`` never touches the state table.
    A template Meta has not approved is never retried: the provider's
    ``TemplateNotApprovedError`` is answered with a handled 400 whose body
    names the template, language and status, as an unknown operation is, and
    Lambda runs the event once. Any other failure of an unrecorded send raises,
    so Lambda's async retries run it again; a refusal is final, so it does not.

    Args:
        provider: Messaging provider instance.
        memory_writer: Writes outbound messages to AgentCore Memory.
        registry: Optional template registry for rendering template body text
            before writing to memory. If omitted, a placeholder is written.
        state: The state table the firing records go to.
        config: The stack's settings, for ``outbound_gap_seconds`` between the
            chunks of a schedule's long text.
        schedule_config: What the ``schedule`` op creates schedules with;
            read from the environment when omitted.

    Through any qualifier (``context.invoked_function_arn`` has a qualifier
    field, ``:runtime`` for the runtime) the event is reduced to ``operation``, ``data`` and
    ``grant`` before anything reads it, so a top-level ``schedule_id`` or
    ``source`` there changes nothing. ``health_check`` and ``upload_media``
    run as elsewhere. The sends and ``schedule`` need a ``data["phone"]`` and
    a grant for it: a malformed ``data`` is ``400 bad_request``, and a refused
    grant, or one KMS could not check twice, is ``403 refused``. Any other
    operation is 400. Nothing on this path raises for a bad request.
    """
    record = FiringRecord(state, "notification Lambda", logger)
    gap = config.outbound_gap_seconds if config else OUTBOUND_GAP_SECONDS
    schedule_cfg = schedule_config or ScheduleOpConfig.from_env()

    async def handler(event: dict, _context: object = None) -> dict:
        operation: str = event.get("operation", "")
        data: dict = event.get("data", {})

        if operation == "health_check":
            return {"statusCode": 200, "body": "healthy", "handler": "notification"}

        # Only EventBridge Scheduler's payloads carry a top-level schedule_id;
        # notify's and the admin console's never do.
        scheduled = "schedule_id" in event
        # Names the firing in the retry's log lines: for a recorded send that
        # fails, its ERROR is the only trace, as Lambda's retry finds the record.
        label = firing_label(operation, event)
        send: Callable[..., Awaitable[None]]
        if operation == "send_template":
            send = partial(
                _handle_send_template,
                data,
                provider,
                memory_writer,
                registry,
                context=_context,
                label=label,
            )
        elif operation == "send_text":
            send = partial(
                _handle_send_text,
                data,
                provider,
                memory_writer,
                gap=gap,
                context=_context,
                label=label,
            )
        elif operation == "send_message":
            send = partial(
                _handle_send_message,
                data,
                provider,
                memory_writer,
                gap=gap,
                context=_context,
                label=label,
            )
        elif operation == "send_typing":
            await _handle_send_typing(data, provider)
            return {"statusCode": 200, "body": "ok"}
        elif operation == "upload_media":
            return await _handle_upload_media(data, provider)
        elif scheduled:
            # A schedule for an @app.on_schedule handler, or a schedule_message()
            # payload, which has a message and no operation. It came here because
            # the stack had no scheduler Lambda when it was created (its target is
            # fixed then, so enabling the Lambda later does not move it), and
            # before ctx.schedule and scheduler.schedule refused such a schedule,
            # or from an agent whose vendored runtime predates the refusal.
            # EventBridge counts the 400 as delivered and the one-shot schedule
            # deletes itself, so this line is the only trace that the user got
            # nothing.
            dropped = f"operation {operation!r}" if operation else "message"
            logger.error(
                "Scheduled %s dropped: only the scheduler Lambda runs "
                "@app.on_schedule handlers and delivers schedule_message() "
                "payloads. Set features.scheduler_lambda: true and redeploy; a "
                "schedule created before that keeps this target, so cancel and "
                "recreate it.",
                dropped,
            )
            return {"statusCode": 400, "body": f"unknown operation: {operation}"}
        else:
            logger.warning("Unknown notification operation: %s", operation)
            return {"statusCode": 400, "body": f"unknown operation: {operation}"}

        retry = False
        if scheduled:
            # A schedule's send: recorded before it runs and kept if it fails,
            # so each firing sends at most once, whatever delivers it again.
            delivery = await record.claim(event, operation)
            if delivery is Delivery.REPEATED:
                return {"statusCode": 200, "body": "duplicate"}
            # Lambda's retry of a recorded send finds the record, so the send
            # tries a transient failure again here. An unrecorded one keeps
            # Lambda's retries, and trying it here too would multiply them.
            retry = delivery is Delivery.RECORDED
        try:
            await send(retry=retry)
        except TemplateNotApprovedError as exc:
            # Returned, not raised: Lambda does not retry a returned result, so a
            # refusal no longer runs the event twice more, lands in the DLQ and
            # counts in Errors, and a retry in another execution environment
            # cannot fail open on a throttled lookup and send what the first
            # attempt refused. The provider's WARNING that names the template
            # stays the trace; this line is the record that the send was not
            # retried. (A recorded schedule also leaves the scheduler's
            # "failed permanently" ERROR from with_retry, which is true of a
            # refusal.) The exception's own text is the reason, not a copy of
            # it, so a change there reaches this path too.
            reason = str(exc)
            logger.warning(
                "Refused send of %s, not retried: %s",
                label,
                reason,
            )
            return {"statusCode": 400, "body": reason}
        return {"statusCode": 200, "body": "ok"}

    def sync_handler(event: dict, _context: object = None) -> dict:
        if _invoked_with_a_qualifier(_context):
            return run_handler(
                _handle_runtime_call(event, _context, handler, schedule_cfg, state)
            )
        return run_handler(handler(event, _context))

    return sync_handler

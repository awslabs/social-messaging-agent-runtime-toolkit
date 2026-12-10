# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A template send refuses a template Meta has not approved (#228).

EUM Social accepts ``SendWhatsAppMessage`` for a template that is still
PENDING, and WhatsApp drops it later, reported only as a failed delivery
status. personal-assistant's reminder sent its template first and fell back to
text only when the send raised, so on a stack whose ``reminder_clean`` was not
approved yet every reminder was lost and the log said it was sent. The send now
raises before it goes out, and the webhook logs a failed delivery status.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from botocore.exceptions import ClientError

import socialagent.providers.eum_social as eum
from socialagent.handlers.event import EventContext
from socialagent.handlers.webhook import make_webhook_handler
from socialagent.handlers.scheduled import is_retryable
from socialagent.providers import TemplateNotApprovedError
from socialagent.providers.eum_social import EUMSocialProvider
from socialagent.types import OutboundMessage, StatusUpdate

REPO_ROOT = Path(__file__).resolve().parents[1]
PHONE = "+15555550100"


def _template(name: str, status: str, language: str = "es_MX") -> dict:
    return {
        "templateName": name,
        "templateLanguage": language,
        "templateStatus": status,
        "templateCategory": "UTILITY",
        "metaTemplateId": "1",
    }


def _provider(
    *templates: dict, prefix: str = "dev_pa_"
) -> tuple[EUMSocialProvider, list[dict]]:
    """A provider whose WABA lists *templates*, and the payloads it sends."""
    p = EUMSocialProvider.__new__(EUMSocialProvider)
    p._phone_number_id = "phone-number-id-1"
    p._template_prefix = prefix
    p._waba_id = ""
    p._approved_until = {}
    p._refused_until = {}
    p._refused_lock = threading.Lock()
    p._message_gap_seconds = 0
    p._client = MagicMock()
    p._lookup_client = p._client
    p._client.get_linked_whatsapp_business_account_phone_number.return_value = {
        "linkedWhatsAppBusinessAccountId": "waba-1"
    }
    p._client.list_whatsapp_message_templates.return_value = {
        "templates": list(templates)
    }
    sent: list[dict] = []

    def _send_raw(payload: dict) -> str:
        sent.append(payload)
        return f"msg-{len(sent)}"

    p._send_raw = _send_raw
    return p, sent


def _send(
    p: EUMSocialProvider, name: str = "reminder_clean", language: str = "es_MX"
) -> str:
    return asyncio.run(p.send_template(PHONE, name, language, ["drink water"]))


# ── The provider's check ─────────────────────────────────────────────────────


def test_an_approved_template_is_sent() -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    assert _send(p) == "msg-1"
    assert [s["template"]["name"] for s in sent] == ["dev_pa_reminder_clean"]


@pytest.mark.parametrize("status", ["PENDING", "REJECTED", "PAUSED", "DISABLED"])
def test_a_template_not_approved_is_refused_before_the_send(status: str) -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", status))
    with pytest.raises(
        TemplateNotApprovedError, match=f"is {status}, not APPROVED"
    ) as caught:
        _send(p)
    assert sent == []
    assert (caught.value.name, caught.value.language, caught.value.status) == (
        "dev_pa_reminder_clean",
        "es_MX",
        status,
    )


def test_a_template_the_waba_does_not_list_is_refused() -> None:
    p, sent = _provider(_template("dev_pa_task_completed", "APPROVED"))
    with pytest.raises(
        TemplateNotApprovedError, match="not on the WhatsApp Business Account"
    ):
        _send(p)
    assert sent == []


def test_approval_is_per_language() -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED", language="en"))
    with pytest.raises(TemplateNotApprovedError):
        _send(p, language="es_MX")
    assert sent == []


def test_a_template_another_stack_prefixes_alike_is_not_taken_for_this_one() -> None:
    """ListWhatsAppMessageTemplates has no name filter: it lists every
    template on the WABA, which other stacks can share, so a longer name that
    starts with this one is listed too; only the exact name counts."""
    p, sent = _provider(_template("dev_pa_reminder_clean_v2", "APPROVED"))
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    assert sent == []


def test_the_listing_is_read_across_pages() -> None:
    p, sent = _provider()
    p._client.list_whatsapp_message_templates.side_effect = [
        {"templates": [_template("dev_pa_other", "APPROVED")], "nextToken": "t"},
        {"templates": [_template("dev_pa_reminder_clean", "APPROVED")]},
    ]
    _send(p)
    assert len(sent) == 1


def test_the_listing_is_read_only_up_to_the_template() -> None:
    """A later page is never read, so it cannot fail after the template's
    status is known and send a template already seen PENDING."""
    p, sent = _provider()
    p._client.list_whatsapp_message_templates.side_effect = [
        {
            "templates": [_template("dev_pa_reminder_clean", "PENDING")],
            "nextToken": "t",
        },
        ClientError(
            {"Error": {"Code": "ThrottledRequestException", "Message": "slow"}},
            "ListWhatsAppMessageTemplates",
        ),
    ]
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    assert p._client.list_whatsapp_message_templates.call_count == 1
    assert sent == []


def test_a_refusal_is_logged_without_the_number(caplog) -> None:
    p, _ = _provider(_template("dev_pa_reminder_clean", "PENDING"))
    with (
        caplog.at_level(logging.WARNING, logger=eum.logger.name),
        pytest.raises(TemplateNotApprovedError),
    ):
        _send(p)
    line = next(
        r.getMessage() for r in caplog.records if "not sending it" in r.getMessage()
    )
    assert "dev_pa_reminder_clean (es_MX) is PENDING" in line
    assert "0100" not in line


def test_the_lookup_has_a_short_time_budget(monkeypatch) -> None:
    """It runs before a send, often late in the Lambda's time, so it must not
    inherit the send client's 60 s timeouts and legacy retries."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    config = EUMSocialProvider(
        phone_number_id="phone-number-id-1"
    )._lookup_client.meta.config
    assert (config.connect_timeout, config.read_timeout) == (2, 3)
    assert config.retries == {"mode": "standard", "total_max_attempts": 2}


def test_a_refused_scheduled_send_is_not_tried_again() -> None:
    """with_retry matches "500" and "503" in an error's text, and a template
    name can hold either."""
    assert not is_retryable(
        TemplateNotApprovedError("dev_shop500_reminder_clean", "es_MX", "PENDING")
    )
    assert not is_retryable(TemplateNotApprovedError("dev_pa_promo_503", "en", ""))


def test_a_failed_lookup_sends_the_template_unchecked(caplog) -> None:
    """A role without the grant, or a throttled listing, must not lose a send
    that went out before the check existed."""
    p, sent = _provider()
    p._client.list_whatsapp_message_templates.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "not authorized"}},
        "ListWhatsAppMessageTemplates",
    )
    with caplog.at_level(logging.WARNING, logger=eum.logger.name):
        assert _send(p) == "msg-1"
    assert len(sent) == 1
    assert "sending it unchecked: ClientError" in caplog.text


def test_an_approved_template_is_not_looked_up_on_every_send(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(eum.time, "monotonic", lambda: clock[0])
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    _send(p)
    _send(p)
    assert p._client.list_whatsapp_message_templates.call_count == 1
    # Meta can pause an approved template, so the answer expires.
    clock[0] += eum._APPROVED_TEMPLATE_TTL_SECONDS + 1
    _send(p)
    assert p._client.list_whatsapp_message_templates.call_count == 2
    assert len(sent) == 3


# ── A refusal is remembered for a short while ────────────────────────────────


@pytest.fixture
def clock(monkeypatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(eum.time, "monotonic", lambda: now[0])
    return now


def _throttled() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ThrottledRequestException", "Message": "slow"}},
        "ListWhatsAppMessageTemplates",
    )


def test_a_refusal_is_served_without_a_second_lookup(clock, caplog) -> None:
    """Sends of a PENDING template through one provider list the templates
    once."""
    p, sent = _provider(_template("dev_pa_reminder_clean", "PENDING"))
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    clock[0] += eum._REFUSED_TEMPLATE_TTL_SECONDS - 1
    with (
        caplog.at_level(logging.WARNING, logger=eum.logger.name),
        pytest.raises(TemplateNotApprovedError, match="is PENDING") as caught,
    ):
        _send(p)
    assert caught.value.status == "PENDING"
    assert p._client.list_whatsapp_message_templates.call_count == 1
    assert sent == []
    # Each refused send still leaves its line, as the caller may not log it.
    assert "dev_pa_reminder_clean (es_MX) is PENDING, not APPROVED: not sending it" in (
        caplog.text
    )


def test_a_refusal_leaves_no_lookup_for_a_throttle_to_fail_open(clock) -> None:
    """The lookup fails open, so a throttled lookup would send the template
    the check exists to stop. A later send through the same provider within
    the refusal's 60 seconds makes no lookup at all, so the throttle waiting
    for a second listing call is never reached."""
    p, sent = _provider()
    p._client.list_whatsapp_message_templates.side_effect = [
        {"templates": [_template("dev_pa_reminder_clean", "PENDING")]},
        _throttled(),
    ]
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    clock[0] += 1
    with pytest.raises(TemplateNotApprovedError, match="is PENDING"):
        _send(p)
    assert p._client.list_whatsapp_message_templates.call_count == 1
    assert sent == []


def test_a_refusal_reaches_only_sends_through_the_same_provider(clock) -> None:
    """Each Lambda execution environment builds its own provider, and a burst
    of reminders runs as concurrent invocations, so two providers stand in for
    a warm environment and a new one. The new one looks the template up, and a
    throttle there sends it unchecked, as the docs say. Moving the refusal off
    the provider changes this test, and the docs must then say how far it
    reaches."""

    def environment() -> tuple[EUMSocialProvider, list[dict]]:
        p = EUMSocialProvider(
            "phone-number-id-1", template_prefix="dev_pa_", message_gap_seconds=0
        )
        p._client = MagicMock()
        p._lookup_client = MagicMock()
        p._lookup_client.get_linked_whatsapp_business_account_phone_number.return_value = {
            "linkedWhatsAppBusinessAccountId": "waba-1"
        }
        sent: list[dict] = []

        def _send_raw(payload: dict) -> str:
            sent.append(payload)
            return f"msg-{len(sent)}"

        p._send_raw = _send_raw
        return p, sent

    warm, warm_sent = environment()
    warm._lookup_client.list_whatsapp_message_templates.return_value = {
        "templates": [_template("dev_pa_reminder_clean", "PENDING")]
    }
    with pytest.raises(TemplateNotApprovedError):
        _send(warm)
    clock[0] += 1
    new, new_sent = environment()
    new._lookup_client.list_whatsapp_message_templates.side_effect = _throttled()
    assert _send(new) == "msg-1"
    assert new._lookup_client.list_whatsapp_message_templates.call_count == 1
    assert len(new_sent) == 1
    # The warm environment still refuses, with no second lookup to throttle.
    warm._lookup_client.list_whatsapp_message_templates.side_effect = _throttled()
    with pytest.raises(TemplateNotApprovedError, match="is PENDING"):
        _send(warm)
    assert warm._lookup_client.list_whatsapp_message_templates.call_count == 1
    assert warm_sent == []


def test_a_refusal_expires_so_an_approval_takes_effect(clock) -> None:
    p, sent = _provider()
    p._client.list_whatsapp_message_templates.side_effect = [
        {"templates": [_template("dev_pa_reminder_clean", "PENDING")]},
        {"templates": [_template("dev_pa_reminder_clean", "APPROVED")]},
    ]
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    clock[0] += eum._REFUSED_TEMPLATE_TTL_SECONDS - 1
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    clock[0] += 2
    assert _send(p) == "msg-1"
    assert p._client.list_whatsapp_message_templates.call_count == 2


def test_a_refusal_does_not_refuse_an_approved_template(clock) -> None:
    """A refusal is per template name and language, so the burst refuses only
    the template that is not approved."""
    p, sent = _provider(
        _template("dev_pa_reminder_clean", "PENDING"),
        _template("dev_pa_reminder_clean", "APPROVED", language="en"),
        _template("dev_pa_task_completed", "APPROVED"),
    )
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    _send(p, language="en")
    _send(p, name="task_completed")
    with pytest.raises(TemplateNotApprovedError):
        _send(p)
    _send(p, language="en")
    assert [
        (s["template"]["name"], s["template"]["language"]["code"]) for s in sent
    ] == [
        ("dev_pa_reminder_clean", "en"),
        ("dev_pa_task_completed", "es_MX"),
        ("dev_pa_reminder_clean", "en"),
    ]
    # One lookup each: the refusal and both approvals are remembered.
    assert p._client.list_whatsapp_message_templates.call_count == 3


def test_the_remembered_refusals_are_bounded(clock, monkeypatch) -> None:
    """An agent can queue any template name, and each one the WABA does not
    list is a refusal of its own: expired refusals are dropped, then the
    oldest while the cache is full."""
    monkeypatch.setattr(eum, "_REFUSED_TEMPLATE_MAX_ENTRIES", 3)
    p, _ = _provider()

    def refuse(name: str) -> None:
        with pytest.raises(TemplateNotApprovedError):
            _send(p, name=name)

    def remembered() -> list[str]:
        return [name.removeprefix("dev_pa_") for name, _ in p._refused_until]

    for name in ("a", "b", "c", "d"):
        refuse(name)
    # Full, so "d" pushed out the oldest, "a", which is looked up again.
    assert remembered() == ["b", "c", "d"]
    lookups = p._client.list_whatsapp_message_templates.call_count
    refuse("d")
    assert p._client.list_whatsapp_message_templates.call_count == lookups
    refuse("a")
    assert p._client.list_whatsapp_message_templates.call_count == lookups + 1
    clock[0] += eum._REFUSED_TEMPLATE_TTL_SECONDS + 1
    refuse("e")
    assert remembered() == ["e"]
    clock[0] += eum._REFUSED_TEMPLATE_TTL_SECONDS / 2
    refuse("f")
    clock[0] += eum._REFUSED_TEMPLATE_TTL_SECONDS / 2 + 1
    refuse("g")
    # "e" had expired and "f" had not, with room left for both.
    assert remembered() == ["f", "g"]


# ── A "template" OutboundMessage gets the same checks (#293) ─────────────────


def _template_message(
    name: str = "reminder_clean",
    language: str = "es_MX",
    components: list | None = None,
) -> OutboundMessage:
    return OutboundMessage(
        type="template",
        payload={
            "template": {
                "name": name,
                "language": {"code": language},
                "components": components or [],
            }
        },
    )


def _send_message(p: EUMSocialProvider, message: OutboundMessage) -> str:
    return asyncio.run(p.send_message(PHONE, message))


@pytest.mark.parametrize("status", ["PENDING", "REJECTED", "PAUSED", "DISABLED"])
def test_send_message_refuses_a_template_not_approved(status: str) -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", status))
    with pytest.raises(TemplateNotApprovedError, match=f"is {status}, not APPROVED"):
        _send_message(p, _template_message())
    assert sent == []


def test_send_message_refuses_a_template_the_waba_does_not_list() -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    with pytest.raises(
        TemplateNotApprovedError, match="not on the WhatsApp Business Account"
    ):
        _send_message(p, _template_message(name="someone_elses_template"))
    assert sent == []
    # The lookup asked about the stack's prefixed name, not the bare one.
    with pytest.raises(TemplateNotApprovedError) as caught:
        _send_message(p, _template_message(name="someone_elses_template"))
    assert caught.value.name == "dev_pa_someone_elses_template"


def test_send_message_prefixes_the_template_name_once() -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    _send_message(p, _template_message(name="reminder_clean"))
    _send_message(p, _template_message(name="dev_pa_reminder_clean"))
    assert [s["template"]["name"] for s in sent] == ["dev_pa_reminder_clean"] * 2


def test_send_message_without_a_prefix_sends_the_name_as_given() -> None:
    p, sent = _provider(_template("reminder_clean", "APPROVED"), prefix="")
    _send_message(p, _template_message())
    assert sent[0]["template"]["name"] == "reminder_clean"


def test_send_message_strips_newlines_from_text_parameters_only() -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    components = [
        {
            "type": "header",
            "parameters": [{"type": "text", "text": "line one\nline two"}],
        },
        {
            "type": "body",
            "parameters": [
                {"type": "text", "text": "a\r\nb"},
                {"type": "text", "text": 42},
                {"type": "currency", "currency": {"code": "USD", "amount_1000": 1}},
            ],
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": 0,
            "parameters": [{"type": "payload", "payload": "keep\nas is"}],
        },
    ]
    _send_message(p, _template_message(components=components))
    sent_components = sent[0]["template"]["components"]
    assert sent_components[0]["parameters"] == [
        {"type": "text", "text": "line one line two"}
    ]
    assert sent_components[1]["parameters"] == [
        {"type": "text", "text": "a  b"},
        {"type": "text", "text": "42"},
        {"type": "currency", "currency": {"code": "USD", "amount_1000": 1}},
    ]
    assert sent_components[2] == components[2]
    # The caller's payload is not changed in place.
    assert components[0]["parameters"][0]["text"] == "line one\nline two"


def test_send_message_keeps_the_rest_of_the_template_and_pins_the_envelope() -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    message = _template_message()
    message.payload["to"] = "+15555550199"
    message.payload["template"]["language"]["policy"] = "deterministic"
    _send_message(p, message)
    assert sent == [
        {
            "messaging_product": "whatsapp",
            "to": PHONE,
            "type": "template",
            "template": {
                "name": "dev_pa_reminder_clean",
                "language": {"code": "es_MX", "policy": "deterministic"},
                "components": [],
            },
        }
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"template": "reminder_clean"},
        {"template": {"language": {"code": "es_MX"}}},
        {"template": {"name": "", "language": {"code": "es_MX"}}},
        {"template": {"name": "reminder_clean"}},
        {"template": {"name": "reminder_clean", "language": "es_MX"}},
    ],
)
def test_send_message_refuses_a_template_without_a_name_or_language(
    payload: dict,
) -> None:
    p, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    with pytest.raises(ValueError, match='a "template" message needs'):
        _send_message(p, OutboundMessage(type="template", payload=payload))
    assert sent == []
    p._client.list_whatsapp_message_templates.assert_not_called()


def test_a_scheduled_template_message_that_is_pending_is_not_sent() -> None:
    """The scheduler Lambda's direct message path goes through
    EventContext.send_message, which now refuses it like send_template."""
    p, sent = _provider(_template("dev_pa_reminder_clean", "PENDING"))
    ctx, memory = _event_context(p)
    with pytest.raises(TemplateNotApprovedError):
        asyncio.run(ctx.send_message(PHONE, _template_message()))
    assert sent == []
    memory.log_assistant_message.assert_not_awaited()


# ── personal-assistant's reminder, end to end ────────────────────────────────


@pytest.fixture
def pa_scheduler(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(
        "AGENT_RUNTIME_ARN",
        "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/agent-abc",
    )
    monkeypatch.setenv("MEMORY_ID", "mem-x")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    path = REPO_ROOT / "blueprints" / "personal-assistant" / "handlers" / "scheduler.py"
    spec = importlib.util.spec_from_file_location("pa_scheduler_228", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event_context(provider: EUMSocialProvider) -> tuple[EventContext, MagicMock]:
    memory = MagicMock()
    memory.log_assistant_message = AsyncMock()
    return EventContext(provider, memory, registry=None), memory


def test_a_reminder_whose_template_is_pending_arrives_as_text(
    pa_scheduler, caplog
) -> None:
    provider, sent = _provider(_template("dev_pa_reminder_clean", "PENDING"))
    ctx, memory = _event_context(provider)

    with caplog.at_level(logging.INFO):
        asyncio.run(
            pa_scheduler.handle_reminder(
                {"phone": PHONE, "message": "drink water"}, ctx
            )
        )

    assert [s["type"] for s in sent] == ["text"]
    assert "drink water" in sent[0]["text"]["body"]
    assert "is PENDING, not APPROVED, sending text" in caplog.text
    assert "Reminder sent via text" in caplog.text
    assert "Reminder sent via template" not in caplog.text
    memory.log_assistant_message.assert_awaited_once()


def test_a_reminder_whose_template_is_approved_still_goes_as_the_template(
    pa_scheduler,
) -> None:
    provider, sent = _provider(_template("dev_pa_reminder_clean", "APPROVED"))
    ctx, _ = _event_context(provider)
    asyncio.run(
        pa_scheduler.handle_reminder({"phone": PHONE, "message": "drink water"}, ctx)
    )
    assert [s["type"] for s in sent] == ["template"]


# ── The webhook logs a failed delivery status ────────────────────────────────


def _config() -> MagicMock:
    cfg = MagicMock()
    cfg.meta_phone_number_id = ""
    return cfg


def _status(status: str, raw: dict | None = None) -> StatusUpdate:
    return StatusUpdate(
        message_id="wamid.HBgLMTU1NTU1NTAxMDAVAgARGBI",
        recipient="+525555550100",
        status=status,
        timestamp=datetime.now(UTC),
        raw=raw or {},
    )


def _run_webhook(status: StatusUpdate, on_status=None) -> dict:
    provider = MagicMock()
    provider.parse_webhook = AsyncMock(return_value=status)
    return make_webhook_handler(_config(), provider, on_status=on_status)({})


def test_a_failed_status_is_logged_with_the_number_masked(caplog) -> None:
    failed = _status(
        "failed",
        {
            "errors": [
                {
                    "code": 132001,
                    "title": "Template name does not exist in the translation",
                }
            ]
        },
    )
    received: list[StatusUpdate] = []

    async def on_status(s: StatusUpdate) -> None:
        received.append(s)

    with caplog.at_level(logging.WARNING, logger="socialagent.handlers.webhook"):
        assert _run_webhook(failed, on_status) == {"statusCode": 200, "body": "ok"}

    assert received == [failed]
    line = next(
        r.getMessage() for r in caplog.records if "did not deliver" in r.getMessage()
    )
    # The log masking cuts any run of five or more digits, Meta's six-digit
    # error code included (#229), so only its last four digits stay readable.
    assert "2001" in line
    assert "Template name does not exist" in line
    assert "+...0100" in line
    assert not re.search(r"\d{6,}0100", line)
    assert "wamid" not in line


def test_a_failed_status_without_errors_is_still_logged(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="socialagent.handlers.webhook"):
        _run_webhook(_status("failed", {"errors": "not a list"}))
    assert "error unknown" in caplog.text


@pytest.mark.parametrize("status", ["sent", "delivered", "read"])
def test_other_statuses_log_nothing(caplog, status: str) -> None:
    with caplog.at_level(logging.WARNING, logger="socialagent.handlers.webhook"):
        _run_webhook(_status(status))
    assert "did not deliver" not in caplog.text


# ── Every role that sends can check a template's status ──────────────────────


INFRA = REPO_ROOT / "infra-terraform"
IAM = INFRA / "modules" / "iam"
TEMPLATES = INFRA / "modules" / "templates"
# The roles that send WhatsApp messages, and so templates.
_SENDERS = ["lambda_custom", "notification_service", "event_handler"]
_STATUS_ACTIONS = {
    "social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber",
    "social-messaging:ListWhatsAppMessageTemplates",
}
# The one resource type each social-messaging action the module grants is
# authorized on, from the Service Authorization Reference for AWS End User
# Messaging Social. A statement on another type grants nothing there, and one
# that mixes actions of both types grants each on a type it does not need.
_RESOURCE_TYPE = {
    "social-messaging:SendWhatsAppMessage": "phone-number-id",
    "social-messaging:GetWhatsAppMessageMedia": "phone-number-id",
    "social-messaging:PostWhatsAppMessageMedia": "phone-number-id",
    "social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber": "phone-number-id",
    "social-messaging:ListWhatsAppMessageTemplates": "waba",
}
# The stack's own resource of each type: its number, and the WABA in
# whatsapp.waba_id (every WABA of the account in the Region when it is empty).
# The plan tests in infra-terraform/tftest check what each local renders to.
_PINNED = {"phone-number-id": "local.phone_number_arn", "waba": "local.waba_arn"}
# Every social-messaging grant stays in the stack's own account and Region.
_ARN_SCOPE = (
    "arn:aws:social-messaging:${data.aws_region.current.id}:"
    "${data.aws_caller_identity.current.account_id}:"
)
_SOCIAL_MESSAGING_ACTION = r'"(social-messaging:[\w*]+)"'


def _role_policies() -> dict[str, str]:
    """Each ``aws_iam_role_policy`` in the IAM module, by name, comments removed."""
    policies: dict[str, str] = {}
    for tf in IAM.glob("*.tf"):
        text = re.sub(r"^\s*#.*$", "", tf.read_text(), flags=re.MULTILINE)
        for match in re.finditer(r'resource "aws_iam_role_policy" "(\w+)" \{', text):
            end = text.find('\nresource "', match.end())
            policies[match.group(1)] = text[
                match.start() : end if end != -1 else len(text)
            ]
    return policies


def _statements(policy: str) -> dict[str, str]:
    """Each statement of *policy* with a Sid, by Sid, braces included.

    Braces inside string literals (``${...}`` interpolations) are skipped.
    """
    statements: dict[str, str] = {}
    for match in re.finditer(r'Sid\s*=\s*"(\w+)"', policy):
        open_at = policy.rindex("{", 0, match.start())
        depth, in_string = 0, False
        for i in range(open_at, len(policy)):
            c = policy[i]
            if c == '"' and policy[i - 1] != "\\":
                in_string = not in_string
            elif not in_string and c in "{}":
                depth += 1 if c == "{" else -1
                if depth == 0:
                    statements[match.group(1)] = policy[open_at : i + 1]
                    break
    return statements


def _resource(statement: str) -> str:
    """The expression assigned to the statement's ``Resource``, or ``""``."""
    match = re.search(r'Resource\s*=\s*(\[[^\]]*\]|"[^"]*"|[\w.]+)', statement)
    return match.group(1) if match else ""


def _allows_social_messaging(statement: str) -> bool:
    return bool(re.search(_SOCIAL_MESSAGING_ACTION, statement)) and not re.search(
        r'Effect\s*=\s*"Deny"', statement
    )


def _misplaced_grants(policy: str) -> list[str]:
    """Every social-messaging action *policy* allows on anything but the
    stack's own resource of the action's type. (The runtime role's Deny of
    every social-messaging action has a test of its own in
    test_terraform_hardening.py.)"""
    statements = _statements(policy)
    problems: list[str] = []
    in_statements = sum(
        len(re.findall(_SOCIAL_MESSAGING_ACTION, s)) for s in statements.values()
    )
    if in_statements != len(re.findall(_SOCIAL_MESSAGING_ACTION, policy)):
        problems.append("a social-messaging action outside a statement with a Sid")
    for sid, statement in statements.items():
        if not _allows_social_messaging(statement):
            continue
        resource = _resource(statement)
        for action in re.findall(_SOCIAL_MESSAGING_ACTION, statement):
            wanted = _RESOURCE_TYPE.get(action)
            if wanted is None:
                problems.append(f"{sid}: {action} has no resource type in this test")
            elif resource != _PINNED[wanted]:
                problems.append(f"{sid}: {action} on {resource}")
    return problems


def test_every_role_that_sends_whatsapp_messages_can_check_a_template() -> None:
    senders = {
        name: body
        for name, body in _role_policies().items()
        if "social-messaging:SendWhatsAppMessage" in body
    }
    assert set(senders) == set(_SENDERS)
    for name, body in senders.items():
        granted = set(re.findall(r'"(social-messaging:\w+)"', body))
        assert _STATUS_ACTIONS <= granted, f"{name} sends but cannot check a template"


def test_each_social_messaging_action_is_granted_on_the_stacks_own_resource() -> None:
    """GetLinkedWhatsAppBusinessAccountPhoneNumber is authorized on
    phone-number-id only and ListWhatsAppMessageTemplates on waba only, so
    each is a statement of its own on that type, and on the stack's own
    resource of it: its number, and its WABA."""
    policies = _role_policies()
    assert {
        name
        for name, body in policies.items()
        if any(_allows_social_messaging(s) for s in _statements(body).values())
    } == set(_SENDERS)
    for name, body in policies.items():
        assert _misplaced_grants(body) == [], name


@pytest.mark.parametrize("role", _SENDERS)
@pytest.mark.parametrize(
    ("sid", "right", "wrong"),
    [
        (
            "EUMSocialTemplateStatusPhoneNumber",
            "local.phone_number_arn",
            "local.waba_arn",
        ),
        ("EUMSocialTemplateStatusWaba", "local.waba_arn", "local.phone_number_arn"),
        (
            "EUMSocialTemplateStatusPhoneNumber",
            "local.phone_number_arn",
            f'"{_ARN_SCOPE}phone-number-id/*"',
        ),
        ("EUMSocialTemplateStatusWaba", "local.waba_arn", f'"{_ARN_SCOPE}waba/*"'),
    ],
    ids=["moved-to-waba", "moved-to-phone", "any-number", "any-waba"],
)
def test_a_status_grant_off_the_stacks_resource_is_caught(
    role: str, sid: str, right: str, wrong: str
) -> None:
    """The check above reads the real statements, so it is not vacuous: a
    status action moved to the other resource type, or widened back to every
    number or WABA of the account, fails it."""
    body = _role_policies()[role]
    statement = _statements(body)[sid]
    assert f"Resource = {right}" in statement
    moved = body.replace(statement, statement.replace(right, wrong))
    assert any(problem.startswith(f"{sid}: ") for problem in _misplaced_grants(moved))


@pytest.mark.parametrize("role", _SENDERS)
def test_one_statement_for_both_status_actions_is_caught(role: str) -> None:
    """The grant was first one statement with both actions on both types."""
    body = _role_policies()[role]
    statements = _statements(body)
    merged = (
        '{ Sid = "EUMSocialTemplateStatus", Effect = "Allow", Action = ['
        + ", ".join(f'"{a}"' for a in sorted(_STATUS_ACTIONS))
        + "], Resource = [local.phone_number_arn, local.waba_arn] }"
    )
    body = body.replace(statements["EUMSocialTemplateStatusPhoneNumber"], merged)
    body = body.replace(statements["EUMSocialTemplateStatusWaba"], "")
    assert sorted(_misplaced_grants(body)) == [
        "EUMSocialTemplateStatus: social-messaging:GetLinkedWhatsAppBusinessAccountPhoneNumber"
        " on [local.phone_number_arn, local.waba_arn]",
        "EUMSocialTemplateStatus: social-messaging:ListWhatsAppMessageTemplates"
        " on [local.phone_number_arn, local.waba_arn]",
    ]


def _hcl_block(text: str, header: str) -> str:
    """The first block of *text* whose header is *header*, braces included."""
    start = text.index("{", text.index(header))
    depth = 0
    for i in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start : i + 1]
    raise AssertionError(f"unbalanced block {header}")


def _local(tf: Path, name: str) -> str:
    """The expression of local *name* in *tf*, parenthesized lines joined."""
    text = tf.read_text()
    match = re.search(rf"^\s*{name}\s*=\s*", text, re.MULTILINE)
    assert match, f"no local {name} in {tf}"
    if text[match.end()] != "(":
        return text[match.end() : text.index("\n", match.end())].strip()
    depth = 0
    for i in range(match.end(), len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return " ".join(text[match.end() : i + 1].split())
    raise AssertionError(f"unbalanced local {name} in {tf}")


@pytest.mark.parametrize("name", ["phone_number_arn", "waba_arn"])
def test_the_lambda_roles_and_the_template_sync_role_name_the_same_resource(
    name: str,
) -> None:
    """modules/iam and modules/templates each turn whatsapp.phone_number_id and
    whatsapp.waba_id into an ARN. Were the copies to differ, the Lambdas would
    check templates on another WABA than the one the deploy syncs, or the
    sync would read another number's WABA."""
    assert _local(IAM / "main.tf", name) == _local(TEMPLATES / "main.tf", name)


def test_root_passes_waba_id_to_the_iam_module() -> None:
    """The Lambda roles list templates on whatsapp.waba_id only if the root
    hands it on; without it they would list every WABA of the account."""
    block = _hcl_block((INFRA / "main.tf").read_text(), 'module "iam"')
    assert re.search(r"^\s*waba_id\s*=\s*var\.waba_id\s*$", block, re.MULTILINE), block

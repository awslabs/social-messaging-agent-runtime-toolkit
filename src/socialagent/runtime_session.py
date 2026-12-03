# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The AgentCore Runtime session id of an agent turn, which holds no phone number.

AgentCore records the ``runtimeSessionId`` a Lambda passes on every span of
the turn (``session.id``), in the OpenTelemetry baggage the agent sends with
each AWS call, and in the runtime's own log lines. None of those pass through
the SDK's log masking (#216). So the id is a keyed HMAC-SHA256 of the user's
number, written in the letters ``a`` to ``p`` only: ``mask_phone`` cuts runs
of digits and the runtime log group's data protection matches digits, so
neither ever touches it, and an operator can copy it from a log line into
``stop-runtime-session``.

The AgentCore Memory session and actor ids are a different thing
(``socialagent.utils.phone``). They still hold the number: they travel in the
payload, stay inside AgentCore Memory, and key the conversation history and
the admin console.

The key is the ``SecretString`` of the Secrets Manager secret that
``RUNTIME_SESSION_KEY_SECRET_ARN`` names. Terraform generates it, and only the
webhook and the scheduler Lambda may read it. It is read once per process and
kept. A read that fails is not kept, so the next turn reads again. It is never
rotated: a new key only starts each user one new runtime session.

``socialagent dev`` has no stack secret to read and sets the variable to
``DEV_MODE_VALUE``. The key is then random for the process, so a dev turn that
reaches a deployed runtime (personal-assistant's ``invoke_agent`` handler under
``--cloud``) runs in a session whose id holds no number either, and matches no
session the stack's Lambdas start.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

import boto3
from botocore.config import Config

from socialagent.config import RuntimeSessionConfig
from socialagent.constants import DEV_MODE_VALUE, SCHEDULED_SESSION_PREFIX
from socialagent.utils.phone import actor_id_for_phone

_CONVERSATION_PREFIX = "whatsapp-session-conversation-"
# 128 bits of the HMAC keeps ids unique among any number of users, and the
# longer prefix still leaves the id under the 100 characters AgentCore returns.
_HASH_LETTERS = 32
# Hex digits to the letters a-p, so the id holds no digit at all.
_LETTERS = str.maketrans("0123456789abcdef", "abcdefghijklmnop")
# Terraform's random_password makes 48; a shorter key was set by hand.
_MIN_KEY_CHARS = 32
# Read before an agent turn, inside Lambdas with a reply to deliver: a slow
# Secrets Manager must cost seconds, as a slow KMS does (grants._KMS_CONFIG).
_SECRETS_CONFIG = Config(
    connect_timeout=2, read_timeout=2, retries={"max_attempts": 2, "mode": "standard"}
)

_cached_key: bytes | None = None


class RuntimeSessionKeyError(RuntimeError):
    """The runtime session key could not be read, so no session id is built."""


def _secret_region(secret_arn: str) -> str:
    """The Region of a Secrets Manager secret ARN, as grants reads a key's."""
    parts = secret_arn.split(":")
    if (
        len(parts) < 7
        or parts[0] != "arn"
        or parts[2] != "secretsmanager"
        or not parts[3]
    ):
        raise RuntimeSessionKeyError(
            "RUNTIME_SESSION_KEY_SECRET_ARN is not a Secrets Manager secret ARN"
        )
    return parts[3]


def _read_key() -> bytes:
    secret_arn = RuntimeSessionConfig.from_env().key_secret_arn
    if not secret_arn:
        raise RuntimeSessionKeyError("RUNTIME_SESSION_KEY_SECRET_ARN is not set")
    if secret_arn == DEV_MODE_VALUE:
        return secrets.token_bytes(_MIN_KEY_CHARS)
    region = _secret_region(secret_arn)
    try:
        client = boto3.client(
            "secretsmanager", region_name=region, config=_SECRETS_CONFIG
        )
        key = client.get_secret_value(SecretId=secret_arn)["SecretString"]
    except Exception as exc:  # noqa: BLE001 - every failure means no turn
        # The type only, with the cause chained for the traceback: a
        # ClientError's text carries codes such as ThrottlingException, which
        # a caller that picks its reply by the text, as the webhook does for
        # AgentCore's errors, would misread.
        raise RuntimeSessionKeyError(
            f"the runtime session key could not be read ({type(exc).__name__})"
        ) from exc
    if not isinstance(key, str) or len(key) < _MIN_KEY_CHARS:
        raise RuntimeSessionKeyError(
            f"the runtime session key is shorter than {_MIN_KEY_CHARS} characters"
        )
    return key.encode()


def _session_key() -> bytes:
    global _cached_key
    if _cached_key is None:
        _cached_key = _read_key()
    return _cached_key


def runtime_session_id(phone: str, *, schedule_id: str | None = None) -> str:
    """The ``runtimeSessionId`` for an agent turn that serves *phone*.

    Without ``schedule_id``, the user's conversation:
    ``whatsapp-session-conversation-`` and 32 letters. Every message from one
    number gets the same id however WhatsApp writes the number
    (``normalize_phone``), so AgentCore runs them in order in one session.
    With ``schedule_id``, a scheduled task: ``scheduled-task-``
    (``SCHEDULED_SESSION_PREFIX``) and 32 letters that cover the number and
    the schedule id, so each schedule gets a session of its own.
    ``invoke_runtime`` mints a ``scheduled`` grant for it, and
    personal-assistant's tools recognise it by that prefix. The id is 62 or
    47 characters, within the 33 to 256 AgentCore takes and the 100 it
    returns.

    Raises ``RuntimeSessionKeyError`` when the key cannot be read: the
    variable is unset, the secret cannot be read, or the key is shorter than
    32 characters. Raises ``ValueError`` for a phone with no digits. It never
    falls back to an id that holds the number, so the caller's turn fails
    with its usual error.
    """
    digits = actor_id_for_phone(phone) if isinstance(phone, str) else ""
    if not digits:
        raise ValueError("a runtime session id needs a phone number")
    if schedule_id is None:
        prefix, message = _CONVERSATION_PREFIX, f"conversation\n{digits}"
    else:
        prefix = SCHEDULED_SESSION_PREFIX
        message = f"scheduled-task\n{digits}\n{schedule_id}"
    mac = hmac.new(_session_key(), message.encode(), hashlib.sha256).hexdigest()
    return prefix + mac[:_HASH_LETTERS].translate(_LETTERS)

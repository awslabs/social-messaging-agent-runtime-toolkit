# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared read/write helpers for tracking WhatsApp's 24-hour customer-service window.

WhatsApp allows sending free-form text and rich messages only within 24 hours
of a user's last inbound message; outside that window, businesses must use an
approved template. The webhook records each non-reaction inbound message using
Meta's message timestamp, and Lambda handlers query it via
:meth:`socialagent.handlers.event.EventContext.in_window`.

Partition keys use ``_inbound#<sha256(phone)[:16]>`` (matching ``_ratelimit#``
so they sit outside the ``+`` agent-runtime partition) and sort key ``"last"``.
Because DynamoDB TTL deletion can lag by hours and dev state ignores ``ttl``,
:func:`is_in_window` enforces the age limit explicitly with a safety margin.
"""

from __future__ import annotations

import hashlib
import logging
import math
import time
from typing import Any

from socialagent.utils.phone import mask_phone, normalize_phone

logger = logging.getLogger(__name__)

_KEY_PREFIX = "_inbound#"
_SORT_KEY = "last"

WINDOW_SECONDS = 24 * 60 * 60
# Subtracted from 24h to absorb clock skew and delay between check and send.
WINDOW_SAFETY_MARGIN_SECONDS = 5 * 60
WINDOW_TTL_MINUTES = 24 * 60


def inbound_window_key(phone: str) -> str:
    """Return the partition key ``_inbound#<hash>`` for normalized *phone*."""
    digest = hashlib.sha256(normalize_phone(phone).encode()).hexdigest()[:16]
    return f"{_KEY_PREFIX}{digest}"


def _finite_float(value: object) -> float | None:
    """Return ``float(value)`` for finite real numbers, rejecting booleans."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


async def record_inbound_window(
    state: Any,
    phone: str,
    timestamp: float,
    *,
    phone_number_id: str = "",
) -> None:
    """Record the latest non-reaction inbound message timestamp for *phone*.

    Never raises: a transient state failure logs a warning with a masked phone
    number so the webhook continues handling the user turn.
    """
    if state is None or not isinstance(phone, str) or not phone:
        return
    normalized = normalize_phone(phone)
    ts = _finite_float(timestamp)
    if len(normalized) <= 1 or ts is None:
        return
    payload = {
        "timestamp": ts,
        "phone_number_id": (phone_number_id or "").strip(),
    }
    try:
        await state.put(
            inbound_window_key(normalized),
            _SORT_KEY,
            payload,
            ttl_minutes=WINDOW_TTL_MINUTES,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to record 24h inbound window for %s (%s)",
            mask_phone(normalized),
            type(exc).__name__,
        )


async def is_in_window(
    state: Any,
    phone: str,
    *,
    phone_number_id: str = "",
    now: float | None = None,
) -> bool:
    """Return ``True`` when *phone* has a fresh inbound record within the margin.

    Returns ``False`` when *state* is ``None`` or unconfigured, no valid record
    exists, the record belongs to another configured ``phone_number_id``, or the
    elapsed time is at least ``WINDOW_SECONDS - WINDOW_SAFETY_MARGIN_SECONDS``.
    """
    if state is None or not isinstance(phone, str) or not phone:
        return False
    normalized = normalize_phone(phone)
    if len(normalized) <= 1:
        return False
    try:
        record = await state.get(inbound_window_key(normalized), _SORT_KEY)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to read 24h inbound window for %s (%s)",
            mask_phone(normalized),
            type(exc).__name__,
        )
        return False
    if not isinstance(record, dict):
        return False

    ts = _finite_float(record.get("timestamp"))
    if ts is None:
        return False

    expected_id = (phone_number_id or "").strip()
    stored_id = str(record.get("phone_number_id") or "").strip()
    if expected_id and stored_id != expected_id:
        return False

    current = time.time() if now is None else _finite_float(now)
    if current is None:
        return False
    return (current - ts) < (WINDOW_SECONDS - WINDOW_SAFETY_MARGIN_SECONDS)

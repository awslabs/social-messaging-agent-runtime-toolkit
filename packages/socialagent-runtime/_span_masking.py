# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Mask phone numbers in the exception text OpenTelemetry records on a span.

OpenTelemetry records an exception's text on a span by default:
``start_as_current_span`` and ``use_span`` call ``record_exception``, which
writes ``exception.message`` and ``exception.stacktrace`` into the span's
``exception`` event, and ``set_status`` with ``"<Type>: <text>"``; Strands
calls both itself. The agent runs under ADOT (``opentelemetry-instrument``),
and with Transaction Search every span goes to CloudWatch Logs, where no data
protection policy applies. The record factory in ``phone.py`` sees only
``logging``, so the text is masked here, on the SDK's ``Span``, before the
span ends, whichever tracer provider ADOT installs: the exception text and the
caller's attributes ``record_exception`` writes, the ``set_status``
description, and the attributes of an ``exception`` event added with
``add_event``, whichever framework or instrumentation makes those calls. Other
events and span attributes are left as they are, so an error's text another
library writes there is not masked. A failed Strands tool's result is masked by
:func:`mask_failed_tool_result`, an ``AfterToolCallEvent`` hook the session
manager from ``create_session_manager`` registers.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence
import traceback
from typing import Any

try:
    from .phone import mask_phone
except ImportError:
    from phone import mask_phone  # type: ignore[no-redef]

_EXCEPTION_EVENT = "exception"
# Marks the three wrappers, so a second call finds them. ``__wrapped__`` would
# not do: another library's ``functools.wraps`` or ``wrapt`` wrapper has it too.
_MASKING_MARKER = "_socialagent_masks_phone_numbers"


# Deeper and larger than any attribute a framework records. A value nested more
# than 16 containers deep, or holding more values in all (one that refers to the
# same list ten times at each level stays shallow but holds 10**16 strings),
# raises here and the per-value guard drops it; so does one that contains itself.
# A failed tool's result deeper than this is replaced (mask_failed_tool_result).
_MAX_DEPTH = 16
_MAX_VALUES = 10_000

# Kept as they are: the SDK stores none of them as text. A phone
# number held as an int is one of them, and is not masked: the masking covers
# the text an error or a caller writes.
_PLAIN = (bool, int, float, type(None))


def _masked_value(value: Any, depth: int = 0, seen: list[int] | None = None) -> Any:
    """A string masked; a sequence, set or frozenset as a tuple of masked values,
    which is how the SDK stores a sequence (it would turn a set into text); a
    mapping with every value masked, and every string key, at any depth;
    ``None``, a bool, an int or a float as it is.

    A value of any other type raises, so the per-value guard drops the
    attribute: the SDK may turn it into text after this has passed it on (an
    exception, ``bytes`` on 1.44, an object with its own ``repr``). So does a
    mapping key that is not a string or one of those plain values, and two keys
    whose text is the same once masked, rather than one value overwriting the
    other; and a value with something more than 16 containers deep, or more
    than 10,000 items and containers in all."""
    if seen is None:
        seen = [0]
    seen[0] += 1
    if seen[0] > _MAX_VALUES:
        raise ValueError("attribute value too large to mask")
    if depth > _MAX_DEPTH:
        raise ValueError("attribute value nested too deeply to mask")
    if isinstance(value, _PLAIN):
        return value
    if isinstance(value, str):
        return mask_phone(value)
    if isinstance(value, Mapping):
        masked: dict[Any, Any] = {}
        # The SDK may store a key as its text, so "1" and 1 are one key.
        names: set[str] = set()
        for key, item in value.items():
            if isinstance(key, str):
                key = mask_phone(key)
            elif not isinstance(key, _PLAIN):
                raise TypeError(
                    f"cannot mask a mapping key of type {type(key).__name__}"
                )
            if str(key) in names:
                raise ValueError("two mapping keys mask to the same text")
            names.add(str(key))
            masked[key] = _masked_value(item, depth + 1, seen)
        return masked
    if isinstance(value, (set, frozenset)) or (
        isinstance(value, Sequence)
        and not isinstance(value, (bytes, bytearray, memoryview))
    ):
        return tuple(_masked_value(item, depth + 1, seen) for item in value)
    raise TypeError(f"cannot mask an attribute value of type {type(value).__name__}")


def _masked_attributes(attributes: Any) -> dict[str, Any]:
    """``attributes`` with every name and value masked (see :func:`_masked_value`).

    Each attribute is masked on its own: one whose value cannot be masked, whose
    name is not a string, or whose masked name another attribute's also masks
    to, is dropped, rather than every attribute going on unmasked. Empty, or
    unreadable, gives ``{}``, never the original, which the SDK would read again."""
    if not attributes:
        return {}
    masked: dict[str, Any] = {}
    # Every masked name seen, kept or not: a name met twice drops both
    # attributes, whether or not the first one's value could be masked.
    seen: set[str] = set()
    collided: set[str] = set()
    for key, value in dict(attributes).items():
        if not isinstance(key, str):
            continue  # the SDK would write the key's own text
        name = mask_phone(key)
        if name in seen:
            collided.add(name)
            continue
        seen.add(name)
        try:
            masked[name] = _masked_value(value)
        except Exception:  # noqa: BLE001 - a value that cannot be read is dropped
            continue
    return {name: value for name, value in masked.items() if name not in collided}


def _exception_attributes(exception: BaseException) -> dict[str, str]:
    """The ``exception.message`` and ``exception.stacktrace`` the SDK would
    record, masked. Never raises, even when the exception cannot print."""
    try:
        message = mask_phone(str(exception))
    except Exception:  # noqa: BLE001 - recording an exception must never raise
        message = "<unprintable exception>"
    try:
        stacktrace = mask_phone("".join(traceback.format_exception(exception)))
    except Exception:  # noqa: BLE001
        stacktrace = "<unformattable exception>"
    return {"exception.message": message, "exception.stacktrace": stacktrace}


def _exception_type(exception: BaseException) -> str:
    """The ``exception.type`` the SDK records: ``module.qualname``, or the bare
    qualname for a builtin or a class whose module cannot be read."""
    qualname = type(exception).__qualname__
    try:
        module = type(exception).__module__
        return f"{module}.{qualname}" if module and module != "builtins" else qualname
    except Exception:  # noqa: BLE001 - recording an exception must never raise
        return qualname


_UNMASKABLE_TOOL_ERROR = "<unmaskable tool error>"
# Fields Strands matches on, not text a tool wrote.
_TOOL_RESULT_KEYS_KEPT = ("toolUseId", "status")


def _masked_json(value: Any, depth: int = 0) -> Any:
    """``value`` with every string masked, string keys too, and every type kept:
    the result goes back to the model, and its request validation rejects a
    tuple where the tool returned a list. ``bytes`` (an image or document) and
    numbers are kept as they are."""
    if depth > _MAX_DEPTH:
        raise ValueError("tool result nested too deeply to mask")
    if isinstance(value, str):
        return mask_phone(value)
    if isinstance(value, Mapping):
        return {
            (mask_phone(key) if isinstance(key, str) else key): _masked_json(
                item, depth + 1
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(_masked_json(item, depth + 1) for item in value)
    return value


def _masked_tool_error(tool_result: Any) -> Any:
    """A failed tool's result with every string in it masked.

    Strands turns a tool's exception into a result ``"Error: <exception
    text>"``. A result that did not fail goes on as it is; a failed one that
    cannot be masked goes on with a fixed text instead."""
    if not isinstance(tool_result, Mapping) or tool_result.get("status") != "error":
        return tool_result
    try:
        return {
            key: value if key in _TOOL_RESULT_KEYS_KEPT else _masked_json(value)
            for key, value in tool_result.items()
        }
    except Exception:  # noqa: BLE001 - a result that cannot be masked is replaced
        return {
            **{
                key: tool_result[key]
                for key in _TOOL_RESULT_KEYS_KEPT
                if key in tool_result
            },
            "content": [{"text": _UNMASKABLE_TOOL_ERROR}],
        }


def mask_failed_tool_result(event: Any) -> None:
    """``AfterToolCallEvent`` hook: mask a failed tool's result before Strands
    records it.

    The result goes into the tool span and, through the conversation, into the
    turn's later model and event loop spans and the session, so it is masked
    once, where it is made. The model sees the masked text too. Registered to
    run after every other hook, so a later one cannot put the text back."""
    event.result = _masked_tool_error(event.result)


def install_span_masking() -> None:
    """Mask the exception text OpenTelemetry's SDK records on a span.

    Wraps three methods of the SDK's ``Span`` (the class every span the SDK's
    tracer provider creates belongs to, so this holds whichever provider ADOT
    installs, before or after this runs):

    - ``record_exception``: ``exception.message`` and ``exception.stacktrace``
      are masked, as is every attribute the caller passes (a value that
      cannot be masked is dropped). The SDK's own
      method raises when the exception cannot print; this one records it as
      ``<unprintable exception>`` instead.
    - ``set_status``: the description, given as a ``Status`` or a string.
    - ``add_event``: the attributes of an ``exception`` event added by hand,
      the same way, and none at all when they cannot be read; other events
      are left as they are.

    The text is masked before the span ends, so every exporter and processor
    sees only the masked form. A wrapper another library put on these methods
    first keeps running beneath the masking. Does nothing without the
    OpenTelemetry SDK, and calling it again does nothing.
    """
    try:
        from opentelemetry.sdk.trace import Span
        from opentelemetry.trace import Status
    except ImportError:
        return
    if getattr(Span.record_exception, _MASKING_MARKER, False):
        return

    sdk_record_exception = Span.record_exception
    sdk_set_status = Span.set_status
    sdk_add_event = Span.add_event

    @functools.wraps(sdk_record_exception)
    def record_exception(
        self, exception, attributes=None, timestamp=None, escaped=False
    ):
        try:
            caller = _masked_attributes(attributes) or {}
        except Exception:  # noqa: BLE001 - attributes that cannot be read are dropped
            caller = {}
        masked = {**_exception_attributes(exception), **caller}
        try:
            return sdk_record_exception(self, exception, masked, timestamp, escaped)
        except Exception:  # noqa: BLE001 - the SDK's str(exception) raised
            pass
        try:
            return sdk_add_event(
                self,
                _EXCEPTION_EVENT,
                {
                    "exception.type": _exception_type(exception),
                    "exception.escaped": str(escaped),
                    **masked,
                },
                timestamp,
            )
        except Exception:  # noqa: BLE001 - recording an exception must never raise
            return None

    @functools.wraps(sdk_set_status)
    def set_status(self, status, description=None):
        try:
            if isinstance(status, Status) and status.description:
                status = Status(status.status_code, mask_phone(status.description))
            elif isinstance(description, str):
                description = mask_phone(description)
        except Exception:  # noqa: BLE001 - setting a status must never raise
            pass
        return sdk_set_status(self, status, description)

    @functools.wraps(sdk_add_event)
    def add_event(self, name, attributes=None, timestamp=None):
        if name == _EXCEPTION_EVENT:
            try:
                attributes = _masked_attributes(attributes)
            except Exception:  # noqa: BLE001 - attributes that cannot be read are dropped
                # Not the original: the SDK reads it again, and a mapping that
                # failed only on its first read would go out unmasked.
                attributes = {}
        return sdk_add_event(self, name, attributes, timestamp)

    for wrapper in (record_exception, set_status, add_event):
        setattr(wrapper, _MASKING_MARKER, True)
    Span.record_exception = record_exception
    Span.set_status = set_status
    Span.add_event = add_event

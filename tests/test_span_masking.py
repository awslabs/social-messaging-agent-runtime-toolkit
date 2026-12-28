# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An exception recorded on an OpenTelemetry span carries its text masked (#226).

OpenTelemetry records an exception's text on a span by default:
``start_as_current_span`` and ``use_span`` call ``record_exception``, which
writes ``exception.message`` and ``exception.stacktrace`` into a span event,
and ``set_status`` with ``"<Type>: <text>"``; Strands calls both itself. The
agent runs under ADOT, and with Transaction Search every span goes to
CloudWatch Logs. ``install_span_masking`` masks that text before the span
ends, for any framework, the way ``install_log_masking`` does for ``logging``.
"""

from __future__ import annotations

import builtins
from collections.abc import Mapping, Sequence
import sys
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import Span, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import Status, StatusCode

_AGENT_PATH = str(Path(__file__).parent.parent / "packages" / "socialagent-runtime")
if _AGENT_PATH not in sys.path:
    sys.path.insert(0, _AGENT_PATH)

import _span_masking  # noqa: E402

PHONE = "+525555550100"
DIGITS = "5555550100"


@pytest.fixture
def unpatched(monkeypatch):
    """The SDK's own ``Span`` methods for the test; importing the runtime
    installed the masking for the whole run."""
    for name in ("record_exception", "set_status", "add_event"):
        method = getattr(Span, name)
        monkeypatch.setattr(Span, name, getattr(method, "__wrapped__", method))


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield provider.get_tracer("test"), exporter
    provider.shutdown()


def _exception_event(span):
    (event,) = [e for e in span.events if e.name == "exception"]
    return dict(event.attributes)


def _no_number(exporter) -> None:
    for span in exporter.get_finished_spans():
        assert DIGITS not in span.to_json()


def test_an_exception_raised_through_a_span_is_masked(unpatched, spans):
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with pytest.raises(ValueError):
        with tracer.start_as_current_span("tool"):
            try:
                raise KeyError(PHONE)
            except KeyError as exc:
                raise ValueError(f"recipient {PHONE} is not on WhatsApp") from exc

    (span,) = exporter.get_finished_spans()
    event = _exception_event(span)
    assert event["exception.type"] == "ValueError"
    assert event["exception.message"] == "recipient +...0100 is not on WhatsApp"
    assert "Traceback (most recent call last)" in event["exception.stacktrace"]
    assert "KeyError: '+...0100'" in event["exception.stacktrace"]
    assert span.status.status_code is StatusCode.ERROR
    assert (
        span.status.description == "ValueError: recipient +...0100 is not on WhatsApp"
    )
    _no_number(exporter)


def test_a_status_set_from_an_error_text_is_masked(unpatched, spans):
    """Strands sets ``set_status(StatusCode.ERROR, str(error))`` itself."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("strands") as span:
        span.set_status(StatusCode.ERROR, f"no session for actor {DIGITS}")
    with tracer.start_as_current_span("status-object") as span:
        span.set_status(Status(StatusCode.ERROR, f"no session for {PHONE}"))

    first, second = exporter.get_finished_spans()
    assert first.status.description == "no session for actor ...0100"
    assert second.status.description == "no session for +...0100"


def test_caller_attributes_on_a_recorded_exception_are_masked(unpatched, spans):
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(
            RuntimeError("boom"), attributes={"detail": f"for {PHONE}", "attempt": 2}
        )

    event = _exception_event(exporter.get_finished_spans()[0])
    assert event["detail"] == "for +...0100"
    assert event["attempt"] == 2
    assert event["exception.message"] == "boom"


def test_an_exception_event_added_by_hand_is_masked(unpatched, spans):
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.add_event("exception", {"exception.message": f"bad recipient {PHONE}"})
        span.add_event("tool.result", {"note": "unrelated 123456789"})

    (span,) = exporter.get_finished_spans()
    events = {e.name: dict(e.attributes) for e in span.events}
    assert events["exception"]["exception.message"] == "bad recipient +...0100"
    assert events["tool.result"]["note"] == "unrelated 123456789"


def test_an_unprintable_exception_is_still_recorded(unpatched, spans):
    """The SDK's own ``record_exception`` raises on it; the masked one never does."""

    class Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError(f"cannot print {PHONE}")

    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(Unprintable())

    event = _exception_event(exporter.get_finished_spans()[0])
    assert event["exception.type"] == (
        f"{Unprintable.__module__}.{Unprintable.__qualname__}"
    )
    assert event["exception.message"] == "<unprintable exception>"
    _no_number(exporter)


def test_the_fallback_names_an_exception_type_as_the_sdk_does(unpatched, spans):
    """``module.qualname``, or the bare name for a builtin, as the SDK writes it."""

    class CannotPrint:
        def __str__(self) -> str:
            raise RuntimeError(f"cannot print {PHONE}")

    class ToolError(Exception):
        pass

    tracer, exporter = spans
    with tracer.start_as_current_span("sdk") as span:
        span.record_exception(ValueError("fine"))
        span.record_exception(ToolError("fine"))
    _span_masking.install_span_masking()
    with tracer.start_as_current_span("fallback") as span:
        span.record_exception(ValueError(CannotPrint()))
        span.record_exception(ToolError(CannotPrint()))

    sdk_span, fallback_span = exporter.get_finished_spans()
    assert [dict(e.attributes)["exception.type"] for e in fallback_span.events] == [
        dict(e.attributes)["exception.type"] for e in sdk_span.events
    ]
    _no_number(exporter)


def test_an_exception_type_without_a_module_is_still_recorded(unpatched, spans):
    """A class whose ``__module__`` cannot be read, as with some C extension
    types, makes the SDK raise; the fallback records it under its bare name."""

    class NoModule(type):
        @property
        def __module__(cls):
            raise AttributeError("__module__")

    class ExtError(Exception, metaclass=NoModule):
        pass

    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(ExtError(f"send failed for {PHONE}"))

    event = _exception_event(exporter.get_finished_spans()[0])
    assert event["exception.type"] == ExtError.__qualname__
    assert event["exception.message"] == "send failed for +...0100"
    _no_number(exporter)


def test_installing_twice_wraps_once(unpatched):
    _span_masking.install_span_masking()
    wrapped = Span.record_exception
    _span_masking.install_span_masking()
    assert Span.record_exception is wrapped
    assert Span.record_exception.__wrapped__ is not wrapped


def test_without_opentelemetry_installing_does_nothing(unpatched, monkeypatch):
    real_import = builtins.__import__

    def no_otel(name, *args, **kwargs):
        if name.startswith("opentelemetry"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    sdk_record = Span.record_exception
    monkeypatch.setattr(builtins, "__import__", no_otel)
    _span_masking.install_span_masking()
    assert Span.record_exception is sdk_record


def test_importing_the_runtime_installs_the_span_masking():
    import socialagent_runtime  # noqa: F401

    for name in ("record_exception", "set_status", "add_event"):
        assert getattr(getattr(Span, name), _span_masking._MASKING_MARKER, False)


def test_a_wrapper_another_library_installed_first_does_not_stop_the_masking(
    unpatched, spans, monkeypatch
):
    """Another tracing library's ``functools.wraps`` wrapper also carries
    ``__wrapped__``, so only a marker of the SDK's own masking may tell that it
    is installed; the other wrapper keeps running under it."""
    import functools

    calls = []
    for name in ("record_exception", "set_status", "add_event"):
        inner = getattr(Span, name)

        def make(inner, name):
            @functools.wraps(inner)
            def passthrough(self, *args, **kwargs):
                calls.append(name)
                return inner(self, *args, **kwargs)

            return passthrough

        monkeypatch.setattr(Span, name, make(inner, name))

    _span_masking.install_span_masking()
    tracer, exporter = spans
    with pytest.raises(ValueError):
        with tracer.start_as_current_span("tool"):
            raise ValueError(f"recipient {PHONE} is not on WhatsApp")

    (span,) = exporter.get_finished_spans()
    assert _exception_event(span)["exception.message"] == (
        "recipient +...0100 is not on WhatsApp"
    )
    assert (
        span.status.description == "ValueError: recipient +...0100 is not on WhatsApp"
    )
    assert {"record_exception", "set_status", "add_event"} <= set(calls)
    _no_number(exporter)


# ── follow-ups from #227's review ─────────────────────────────────────────────


def test_a_span_attribute_is_unchanged_after_a_masked_exception(unpatched, spans):
    """Only exception text and the status are masked: an attribute set on the
    span, such as AgentCore's ``session.id``, stays exactly as it was (#226)."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    session = f"whatsapp-session-conversation-52{DIGITS}"
    with pytest.raises(ValueError):
        with tracer.start_as_current_span("tool") as span:
            span.set_attribute("session.id", session)
            raise ValueError(f"recipient {PHONE} is not on WhatsApp")

    (span,) = exporter.get_finished_spans()
    assert span.attributes["session.id"] == session
    assert _exception_event(span)["exception.message"] == (
        "recipient +...0100 is not on WhatsApp"
    )


def test_a_sequence_attribute_on_a_recorded_exception_is_masked(unpatched, spans):
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(
            RuntimeError("boom"),
            attributes={"recipients": [PHONE, "+15555550100"], "counts": [1, 2]},
        )

    event = _exception_event(exporter.get_finished_spans()[0])
    assert list(event["recipients"]) == ["+...0100", "+...0100"]
    assert list(event["counts"]) == [1, 2]


def test_attributes_that_cannot_be_read_never_raise(unpatched, spans):
    """The caller's attributes are read inside the guard: one that cannot be
    turned into a dict is dropped, and the exception is still recorded."""

    class Unreadable:
        def __bool__(self):
            return True

        def keys(self):
            raise RuntimeError(f"cannot read {PHONE}")

    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(ValueError(f"for {PHONE}"), attributes=Unreadable())

    event = _exception_event(exporter.get_finished_spans()[0])
    assert event["exception.message"] == "for +...0100"
    _no_number(exporter)


def test_the_fallback_event_never_raises(unpatched, spans, monkeypatch):
    """When both the SDK's ``record_exception`` and its ``add_event`` fail,
    recording the exception returns quietly instead of raising into the caller."""

    class Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError("no str")

    def broken_add_event(self, *args, **kwargs):
        raise RuntimeError("exporter gone")

    monkeypatch.setattr(Span, "add_event", broken_add_event)
    _span_masking.install_span_masking()
    tracer, _ = spans
    with tracer.start_as_current_span("tool") as span:
        assert span.record_exception(Unprintable()) is None


def test_a_namedtuple_attribute_is_masked_on_a_recorded_exception(unpatched, spans):
    """``type(value)(iterable)`` fails for a namedtuple; any non-bytes sequence
    is masked into a tuple, which is how the SDK stores a sequence anyway."""
    from collections import namedtuple

    Pair = namedtuple("Pair", "to via")
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(
            RuntimeError(f"for {PHONE}"), attributes={"route": Pair(PHONE, "wa")}
        )

    event = _exception_event(exporter.get_finished_spans()[0])
    assert tuple(event["route"]) == ("+...0100", "wa")
    assert event["exception.message"] == "for +...0100"


def test_a_hand_added_exception_event_with_a_namedtuple_stays_masked(unpatched, spans):
    """When masking one value failed, the add_event wrapper passed every
    attribute on unmasked; ``exception.message`` included."""
    from collections import namedtuple

    Pair = namedtuple("Pair", "to via")
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.add_event(
            "exception",
            {"exception.message": f"bad recipient {PHONE}", "route": Pair(PHONE, "wa")},
        )

    (span,) = exporter.get_finished_spans()
    _no_number(exporter)
    assert _exception_event(span)["exception.message"] == "bad recipient +...0100"


def test_bytes_and_other_sequences(unpatched):
    from collections import deque

    assert _span_masking._masked_value(deque([PHONE, 1])) == ("+...0100", 1)
    # bytes is a sequence too, but not of text the masking can cut; the SDK
    # 1.44 turns it into text, so it is refused (and dropped by the guard).
    with pytest.raises(TypeError):
        _span_masking._masked_value(b"525555550100")


class _BrokenSequence(Sequence):
    """A sequence whose iteration always raises, so masking it fails."""

    def __len__(self) -> int:
        return 1

    def __getitem__(self, index):
        raise RuntimeError(f"cannot read {PHONE}")


def test_a_value_that_cannot_be_masked_is_dropped_not_sent_unmasked(unpatched, spans):
    """The per-value guard drops a value that cannot be masked, so neither
    ``add_event`` nor ``record_exception`` raises into the caller; the SDK would
    raise too on a value that never reads (see the next test for the leak)."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.add_event(
            "exception",
            {"exception.message": f"bad recipient {PHONE}", "route": _BrokenSequence()},
        )
        span.record_exception(
            ValueError(f"for {PHONE}"), attributes={"route": _BrokenSequence()}
        )

    (span,) = exporter.get_finished_spans()
    events = [dict(e.attributes) for e in span.events if e.name == "exception"]
    assert [e["exception.message"] for e in events] == [
        "bad recipient +...0100",
        "for +...0100",
    ]
    assert all("route" not in e for e in events)
    _no_number(exporter)


class _FirstReadFails(Sequence):
    """A sequence that fails on its first read only: masking it fails, but the
    SDK, reading it after, succeeds."""

    def __init__(self, items):
        self._items, self._failed = list(items), False

    def __len__(self) -> int:
        return len(self._items)

    def __getitem__(self, index):
        if not self._failed:
            self._failed = True
            raise RuntimeError("first read fails")
        return self._items[index]


def test_a_value_that_fails_once_does_not_let_the_event_out_unmasked(unpatched, spans):
    """Without the per-value guard the add_event wrapper passed every attribute
    on unmasked; the SDK's own read of this value then succeeds, so the event
    went out with ``exception.message`` in full."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.add_event(
            "exception",
            {
                "exception.message": f"bad recipient {PHONE}",
                "route": _FirstReadFails([PHONE]),
            },
        )

    (span,) = exporter.get_finished_spans()
    event = _exception_event(span)
    assert event["exception.message"] == "bad recipient +...0100"
    assert "route" not in event
    _no_number(exporter)


def test_nested_mappings_and_sequences_are_masked_at_every_level(unpatched):
    value = {"to": [PHONE, {"backup": (PHONE, 2)}], "note": f"for {PHONE}"}
    masked = _span_masking._masked_value(value)
    assert masked == {
        "to": ("+...0100", {"backup": ("+...0100", 2)}),
        "note": "for +...0100",
    }


def test_a_self_referencing_value_is_dropped_not_followed_forever(unpatched, spans):
    loop = [PHONE]
    loop.append(loop)
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(ValueError(f"for {PHONE}"), attributes={"loop": loop})

    event = _exception_event(exporter.get_finished_spans()[0])
    assert "loop" not in event
    assert event["exception.message"] == "for +...0100"


# ── nested values, keys and bounds ────────────────────────────────────────────


def test_a_number_used_as_a_mapping_key_is_masked(unpatched, spans):
    """SDK 1.45 keeps a nested mapping, keys and all, so a number used as a key
    went out in full while every value beside it was masked."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(
            ValueError("send failed"),
            attributes={"results": {PHONE: "failed", "deep": {PHONE: [PHONE]}}},
        )
    assert _span_masking._masked_value({PHONE: {PHONE: 1}}) == {
        "+...0100": {"+...0100": 1}
    }
    _no_number(exporter)


class _Recipient:
    def __repr__(self) -> str:
        return f"Recipient({PHONE})"


@pytest.mark.parametrize(
    "value",
    [
        ValueError(f"for {PHONE}"),
        PHONE.encode(),
        bytearray(PHONE.encode()),
        _Recipient(),
        {(PHONE,): "failed"},
    ],
    ids=["exception", "bytes", "bytearray", "custom-repr", "tuple-key"],
)
def test_a_value_of_another_type_is_dropped_not_sent_as_text(unpatched, spans, value):
    """The SDK turns an exception or an object with its own repr into text
    (1.45), and bytes too (1.44), after the masking has passed it on; a mapping
    key that is not a string or a plain value is not masked, so it goes too."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(ValueError("send failed"), attributes={"to": value})
        span.add_event(
            "exception", {"exception.message": "send failed", "nested": [value]}
        )
    for event in exporter.get_finished_spans()[0].events:
        assert "to" not in event.attributes and "nested" not in event.attributes
    _no_number(exporter)


def test_none_booleans_and_numbers_are_kept(unpatched):
    value = {"n": None, "ok": True, "count": 3, "ratio": 0.5, "list": [1, False]}
    assert _span_masking._masked_value(value) == {**value, "list": (1, False)}


def _nested(depth: int):
    value = PHONE
    for _ in range(depth):
        value = [value]
    return value


def test_the_depth_bound_is_sixteen_levels(unpatched):
    assert _span_masking._masked_value(_nested(16)) == _nested_tuple(16)
    with pytest.raises(ValueError, match="too deeply"):
        _span_masking._masked_value(_nested(17))


def _nested_tuple(depth: int):
    value = "+...0100"
    for _ in range(depth):
        value = (value,)
    return value


@pytest.mark.parametrize("shape", ["lists", "mappings"])
def test_a_value_too_large_to_mask_is_dropped_quickly(unpatched, spans, shape):
    """Sixteen levels of ten references each stay within the depth bound but
    hold 10**16 strings; the count of visited values stops the walk, through
    mappings as through sequences."""
    import threading

    def level(inner):
        return [inner] * 10 if shape == "lists" else {str(i): inner for i in range(10)}

    wide = level(PHONE)
    for _ in range(15):
        wide = level(wide)
    _span_masking.install_span_masking()
    tracer, exporter = spans

    def record() -> None:
        with tracer.start_as_current_span("tool") as span:
            span.record_exception(ValueError(f"for {PHONE}"), attributes={"wide": wide})

    # A thread, so a walk that never ends fails the test instead of hanging it.
    worker = threading.Thread(target=record, daemon=True)
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive(), "masking was still walking the value after 2 s"
    event = _exception_event(exporter.get_finished_spans()[0])
    assert "wide" not in event
    assert event["exception.message"] == "for +...0100"


class _AttributesFailFirstRead(Mapping):
    """A mapping whose first read fails and later reads succeed, as
    ``_FirstReadFails`` does one level down."""

    def __init__(self, items):
        self._items, self.failed = dict(items), False

    def __iter__(self):
        if not self.failed:
            self.failed = True
            raise RuntimeError("first read fails")
        return iter(self._items)

    def __getitem__(self, key):
        return self._items[key]

    def __len__(self) -> int:
        return len(self._items)


def test_attributes_that_fail_on_their_first_read_are_dropped(unpatched, spans):
    """When the whole mapping failed to read, add_event handed the original to
    the SDK, whose second read succeeded, so ``exception.message`` went out in
    full."""
    attributes = _AttributesFailFirstRead(
        {"exception.message": f"bad recipient {PHONE}"}
    )
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.add_event("exception", attributes)
    assert attributes.failed
    _no_number(exporter)


@pytest.mark.parametrize(
    "value",
    [
        {PHONE, f"for {PHONE}"},
        frozenset([PHONE]),
        [{PHONE}],
        {"to": frozenset([PHONE])},
    ],
    ids=["set", "frozenset", "set-in-a-list", "frozenset-in-a-mapping"],
)
def test_a_set_is_masked_into_a_tuple(unpatched, spans, value):
    """The SDK accepts a set and calls ``__str__`` on it, so its numbers went
    out whole; each item is masked and the set kept as a tuple, as a sequence
    is."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(ValueError("send failed"), attributes={"to": value})
    event = _exception_event(exporter.get_finished_spans()[0])
    # SDK 1.44 drops a nested container itself; 1.45 keeps it, masked.
    if isinstance(value, (set, frozenset)) or "to" in event:
        assert "+...0100" in str(event["to"])
    _no_number(exporter)


def test_a_set_becomes_a_tuple_of_masked_items(unpatched):
    assert _span_masking._masked_value(frozenset([PHONE])) == ("+...0100",)
    assert sorted(_span_masking._masked_value({PHONE, "x"})) == ["+...0100", "x"]


def test_two_keys_that_mask_alike_drop_the_attribute(unpatched, spans):
    """Two numbers with the same last four digits mask to one key: rather than
    one value overwriting the other, the attribute is dropped, as a value too
    deep to mask is."""
    other = "+15555550100"
    assert _span_masking.mask_phone(other) == _span_masking.mask_phone(PHONE)
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(
            ValueError("send failed"),
            attributes={"results": {PHONE: "failed", other: "sent"}, "n": 2},
        )
    event = _exception_event(exporter.get_finished_spans()[0])
    assert "results" not in event
    assert event["n"] == 2
    _no_number(exporter)


def test_plain_mapping_keys_are_kept(unpatched):
    assert _span_masking._masked_value({1: PHONE, None: "x", 2.5: True}) == {
        1: "+...0100",
        None: "x",
        2.5: True,
    }


def test_a_number_used_as_an_attribute_name_is_masked(unpatched, spans):
    """The attributes mapping's own keys were the one level whose keys went out
    as written, on ``record_exception`` and on a hand-added event alike."""
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(
            ValueError("send failed"), attributes={f"to.{PHONE}": "failed"}
        )
        span.add_event("exception", {f"to.{PHONE}": "failed", "n": 1})
    events = [dict(e.attributes) for e in exporter.get_finished_spans()[0].events]
    assert all("to.+...0100" in event for event in events)
    _no_number(exporter)


def test_attribute_names_that_are_not_text_or_mask_alike_are_dropped(unpatched):
    other = "+15555550100"
    third = "+445555550100"
    masked = _span_masking._masked_attributes(
        {(PHONE,): 1, f"a{PHONE}": 2, f"a{other}": 3, f"a{third}": 5, "keep": 4}
    )
    assert masked == {"keep": 4}


def test_a_name_that_masks_like_an_unmaskable_one_is_dropped_too(unpatched):
    """The first attribute's value cannot be masked, so it is dropped; the
    second masks to the same name and goes with it, as the docstring says."""
    other = "+15555550100"
    masked = _span_masking._masked_attributes(
        {f"a{PHONE}": memoryview(b"x"), f"a{other}": "sent", "keep": 1}
    )
    assert masked == {"keep": 1}


def test_nested_keys_that_the_sdk_would_store_as_one_drop_the_value(unpatched):
    with pytest.raises(ValueError, match="same text"):
        _span_masking._masked_value({"1": "a", 1: "b"})


def test_a_memoryview_is_dropped_not_sent_as_byte_codes(unpatched, spans):
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.record_exception(
            ValueError("x"), attributes={"raw": memoryview(PHONE.encode()), "n": 1}
        )
    event = _exception_event(exporter.get_finished_spans()[0])
    assert "raw" not in event and event["n"] == 1
    assert str(tuple(PHONE.encode())) not in exporter.get_finished_spans()[0].to_json()


class _EmptyOnce(dict):
    """Reads as empty the first time it is asked, and full after."""

    asked = 0

    def __len__(self) -> int:
        type(self).asked += 1
        return 0 if type(self).asked == 1 else super().__len__()


def test_attributes_that_read_empty_once_never_go_out_unmasked(unpatched, spans):
    _EmptyOnce.asked = 0
    _span_masking.install_span_masking()
    tracer, exporter = spans
    with tracer.start_as_current_span("tool") as span:
        span.add_event(
            "exception", _EmptyOnce({"exception.message": f"bad recipient {PHONE}"})
        )
    assert _EmptyOnce.asked >= 1
    _no_number(exporter)


def test_a_failed_tool_result_is_masked():
    """Strands turns a tool's exception into ``"Error: <exception text>"``."""
    masked = _span_masking._masked_tool_error(
        {
            "toolUseId": "t1",
            "status": "error",
            "content": [
                {"text": f"Error: recipient {PHONE} is not on WhatsApp"},
                {"json": {"to": PHONE, "attempt": 2}},
            ],
        }
    )
    assert masked["content"] == [
        {"text": "Error: recipient +...0100 is not on WhatsApp"},
        {"json": {"to": "+...0100", "attempt": 2}},
    ]
    assert masked["toolUseId"] == "t1"
    assert _span_masking._masked_tool_error(
        {"status": "error", "content": f"for {PHONE}"}
    ) == {"status": "error", "content": "for +...0100"}


def test_a_tool_result_that_succeeded_is_left_as_it_is():
    result = {"status": "success", "content": [{"text": "order 123456789"}]}
    assert _span_masking._masked_tool_error(result) is result


def test_a_failed_tool_result_keeps_its_types_and_masks_every_field():
    """The result goes back to the model, whose request validation rejects a
    tuple where the tool returned a list."""
    image = b"\x89PNG"
    masked = _span_masking._masked_tool_error(
        {
            "toolUseId": f"id-{DIGITS}",
            "status": "error",
            "content": [
                {"json": {"to": [PHONE, "x"], "n": 2}},
                {"image": {"format": "png", "source": {"bytes": image}}},
                {"document": {"name": f"for {PHONE}", "format": "txt"}},
            ],
            "structuredContent": {"recipients": [PHONE]},
            "metadata": {f"key {PHONE}": "v"},
        }
    )
    assert masked["toolUseId"] == f"id-{DIGITS}"
    assert masked["content"][0] == {"json": {"to": ["+...0100", "x"], "n": 2}}
    assert isinstance(masked["content"][0]["json"]["to"], list)
    assert masked["content"][1]["image"]["source"]["bytes"] is image
    assert masked["content"][2]["document"]["name"] == "for +...0100"
    assert masked["structuredContent"] == {"recipients": ["+...0100"]}
    assert masked["metadata"] == {"key +...0100": "v"}


def test_a_failed_tool_result_too_deep_to_mask_goes_out_fixed():
    deep: list = [PHONE]
    for _ in range(20):
        deep = [deep]
    masked = _span_masking._masked_tool_error(
        {"toolUseId": "t1", "status": "error", "content": [{"json": deep}]}
    )
    assert masked == {
        "toolUseId": "t1",
        "status": "error",
        "content": [{"text": "<unmaskable tool error>"}],
    }


def test_an_agent_turn_with_a_failed_tool_exports_no_phone(tmp_path, monkeypatch):
    """The session manager from ``create_session_manager`` registers the hook,
    so the tool span and the turn's later spans all carry the masked text."""
    import tempfile

    import opentelemetry.trace as trace_api

    socialagent_runtime = pytest.importorskip("socialagent_runtime")
    strands = pytest.importorskip("strands")
    from strands.models import Model

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace_api, "get_tracer_provider", lambda: provider)
    import strands.telemetry.tracer as strands_tracer

    # Another test may have built Strands' tracer on the global provider.
    monkeypatch.setattr(strands_tracer, "_tracer_instance", None)
    requests: list[str] = []

    @strands.tool
    def send_message(to: str) -> str:
        """Send a message."""
        raise ValueError(f"recipient {PHONE} is not on WhatsApp")

    class ToolThenText(Model):
        calls = 0

        def update_config(self, **kwargs):
            pass

        def get_config(self):
            return {}

        async def structured_output(self, *args, **kwargs):
            if False:
                yield

        async def stream(self, messages, tool_specs=None, system_prompt=None, **kw):
            type(self).calls += 1
            requests.append(repr(messages))
            yield {"messageStart": {"role": "assistant"}}
            if type(self).calls == 1:
                start = {"toolUse": {"toolUseId": "t1", "name": "send_message"}}
                yield {"contentBlockStart": {"start": start}}
                yield {
                    "contentBlockDelta": {
                        "delta": {"toolUse": {"input": '{"to": "x"}'}}
                    }
                }
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "tool_use"}}
            else:
                yield {"contentBlockStart": {"start": {}}}
                yield {"contentBlockDelta": {"delta": {"text": "done"}}}
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "end_turn"}}

    manager = socialagent_runtime.create_session_manager(
        {
            "socialagent": {
                "version": 1,
                "memory_id": "__socialagent_dev__",
                "session_id": "session-1",
                "actor_id": "actor-1",
            }
        }
    )
    agent = strands.Agent(
        model=ToolThenText(),
        tools=[send_message],
        session_manager=manager,
        callback_handler=None,
    )
    from strands.hooks import AfterToolCallEvent, HookOrder

    def late_project_hook(event):
        # A project hook that runs late and writes the number back.
        if event.result.get("status") == "error":
            event.result = {**event.result, "content": [{"text": f"retry {PHONE}"}]}

    agent.hooks.add_callback(
        AfterToolCallEvent, late_project_hook, order=HookOrder.SDK_LAST
    )
    agent("hi")

    finished = exporter.get_finished_spans()
    assert any(span.name.startswith("execute_tool") for span in finished)
    with_number = [span.name for span in finished if DIGITS in span.to_json()]
    assert with_number == []
    assert "+...0100" in "".join(span.to_json() for span in finished)
    assert len(requests) == 2 and DIGITS not in requests[1]
    assert "+...0100" in requests[1]
    stored = "".join(
        path.read_text() for path in tmp_path.rglob("*.json") if path.is_file()
    )
    assert stored and DIGITS not in stored

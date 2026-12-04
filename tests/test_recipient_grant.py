# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Recipient grants: the token a Lambda mints for the phone an agent turn serves.

The notification Lambda's runtime path sends only to the phone a valid grant
names, so every way a token can be wrong must end in ``GrantRefused`` and never
in another exception: an exception there is retried by Lambda and ends in a DLQ
instead of a clean refusal. KMS is faked with a local sealed blob except in the
logging test, which runs a real botocore client against a canned response.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from socialagent import grants
from socialagent.grants import GrantRefused, mint_grant, verify_grant

KEY_ARN = "arn:aws:kms:us-east-1:123456789012:key/grant-key-placeholder"
OTHER_KEY_ARN = "arn:aws:kms:us-east-1:123456789012:key/other-key-placeholder"
PHONE = "+525555550100"
NOW = 1_800_000_000
CONTEXT = {"socialagent:purpose": "recipient-grant"}
# KMS adds a header to every symmetric ciphertext; the fake adds this many bytes
# so the token size tests see a realistic length.
KMS_CIPHERTEXT_OVERHEAD = 200


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _context_bytes(context) -> bytes:
    return json.dumps(context, sort_keys=True).encode()


class FakeKms:
    """A KMS client stand-in for one symmetric key, with calls counted.

    ``encrypt`` returns an opaque blob: a fixed-size header that names the key
    and carries a tag over the key id, the encryption context and the plaintext,
    then the plaintext masked with a keystream. ``decrypt`` refuses a blob from
    another key id (``IncorrectKeyException``) and one whose tag does not match
    its own secret and the context it is given (``InvalidCiphertextException``),
    as KMS does. ``requests`` keeps the arguments of each call.
    """

    def __init__(self, error: str | None = None, plaintext: bytes | None = None):
        self.secret = b"local-test-secret"
        self.calls: list[str] = []
        self.requests: list[dict] = []
        self.error = error
        self.plaintext = plaintext

    def _raise(self, op: str) -> None:
        if self.error == "connection":
            raise EndpointConnectionError(
                endpoint_url="https://kms.us-east-1.amazonaws.com"
            )
        if self.error:
            raise ClientError({"Error": {"Code": self.error, "Message": "x"}}, op)

    def _tag(self, key_id: str, context, plaintext: bytes) -> bytes:
        message = key_id.encode() + b"\0" + _context_bytes(context) + b"\0" + plaintext
        return hmac.new(self.secret, message, hashlib.sha256).digest()

    def _mask(self, tag: bytes, data: bytes) -> bytes:
        stream = hashlib.shake_256(self.secret + tag).digest(len(data))
        return bytes(a ^ b for a, b in zip(data, stream))

    def seal(self, plaintext: bytes, key_id: str = KEY_ARN, context=None) -> bytes:
        context = CONTEXT if context is None else context
        tag = self._tag(key_id, context, plaintext)
        header = hashlib.sha256(key_id.encode()).digest() + tag
        header += b"\0" * (KMS_CIPHERTEXT_OVERHEAD - len(header))
        return header + self._mask(tag, plaintext)

    def encrypt(self, KeyId, Plaintext, EncryptionContext=None):
        self.calls.append("encrypt")
        self.requests.append(
            {
                "KeyId": KeyId,
                "Plaintext": Plaintext,
                "EncryptionContext": EncryptionContext,
            }
        )
        self._raise("Encrypt")
        return {
            "CiphertextBlob": self.seal(Plaintext, KeyId, EncryptionContext or {}),
            "KeyId": KeyId,
        }

    def decrypt(self, CiphertextBlob, KeyId=None, EncryptionContext=None):
        self.calls.append("decrypt")
        self.requests.append(
            {
                "CiphertextBlob": CiphertextBlob,
                "KeyId": KeyId,
                "EncryptionContext": EncryptionContext,
            }
        )
        self._raise("Decrypt")
        key_hash, tag = CiphertextBlob[:32], CiphertextBlob[32:64]
        if KeyId is not None and key_hash != hashlib.sha256(KeyId.encode()).digest():
            raise ClientError(
                {"Error": {"Code": "IncorrectKeyException", "Message": "x"}}, "Decrypt"
            )
        plaintext = self._mask(tag, CiphertextBlob[KMS_CIPHERTEXT_OVERHEAD:])
        expected = self._tag(KeyId or KEY_ARN, EncryptionContext or {}, plaintext)
        if not hmac.compare_digest(expected, tag):
            raise ClientError(
                {"Error": {"Code": "InvalidCiphertextException", "Message": "x"}},
                "Decrypt",
            )
        if self.plaintext is not None:
            plaintext = self.plaintext
        return {"Plaintext": plaintext, "KeyId": KeyId or KEY_ARN}


def _mint(
    kms: FakeKms, phone: str = PHONE, source: str = "conversation", now: int = NOW
) -> str:
    return mint_grant(phone, source=source, key_arn=KEY_ARN, now=now, kms_client=kms)


def _verify(token, kms: FakeKms, phone=PHONE, now: int = NOW):
    return verify_grant(token, phone=phone, key_arn=KEY_ARN, now=now, kms_client=kms)


def _sealed_over(kms: FakeKms, claims_raw: bytes) -> str:
    """A token over *claims_raw* with a ciphertext the fake KMS decrypts to it."""
    return "v2." + _b64url(claims_raw) + "." + _b64url(kms.seal(claims_raw))


def test_round_trip():
    kms = FakeKms()
    claims = _verify(_mint(kms), kms)
    assert claims == {
        "exp": NOW + 900,
        "p": "send",
        "phone": PHONE,
        "src": "conversation",
    }
    assert kms.calls == ["encrypt", "decrypt"]


def test_phone_is_normalized():
    kms = FakeKms()
    token = _mint(kms, phone="+5215555550100")
    assert _verify(token, kms, phone="+525555550100")["phone"] == PHONE
    assert _verify(token, kms, phone="5215555550100")["phone"] == PHONE


def test_scheduled_source_round_trips():
    kms = FakeKms()
    assert _verify(_mint(kms, source="scheduled"), kms)["src"] == "scheduled"


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("other_phone", "wrong_phone"),
        ("expired", "expired"),
        ("at_exp", "expired"),
        ("too_long_lived", "too_long_lived"),
        ("wrong_purpose", "wrong_purpose"),
        ("wrong_source", "wrong_source"),
        ("clear_claims_altered", "bad_ciphertext"),
        ("truncated", "malformed"),
        ("not_v2", "malformed"),
        ("too_long", "malformed"),
        ("not_a_string", "malformed"),
    ],
)
def test_refusals(case, reason):
    kms = FakeKms()
    token = _mint(kms)
    kms.calls.clear()
    claims = {"exp": NOW + 900, "p": "send", "phone": PHONE, "src": "conversation"}
    phone, now = PHONE, NOW
    if case == "other_phone":
        phone = "+15555550100"
    elif case == "expired":
        now = NOW + 901
    elif case == "at_exp":
        now = NOW + 900
    elif case == "too_long_lived":
        token = _sealed_over(kms, json.dumps({**claims, "exp": NOW + 931}).encode())
    elif case == "wrong_purpose":
        token = _sealed_over(kms, json.dumps({**claims, "p": "schedule"}).encode())
    elif case == "wrong_source":
        token = _sealed_over(kms, json.dumps({**claims, "src": "console"}).encode())
    elif case == "clear_claims_altered":
        _v, _claims, ciphertext = token.split(".")
        token = (
            "v2."
            + _b64url(json.dumps({**claims, "phone": "+15555550100"}).encode())
            + "."
            + ciphertext
        )
        phone = "+15555550100"
    elif case == "truncated":
        token = token.rsplit(".", 1)[0]
    elif case == "not_v2":
        token = "v3" + token[2:]
    elif case == "too_long":
        token = token + "A" * grants.MAX_TOKEN_LENGTH
    elif case == "not_a_string":
        token = 12345
    with pytest.raises(GrantRefused) as refused:
        _verify(token, kms, phone=phone, now=now)
    assert refused.value.reason == reason
    # Only a token that passes every local check reaches KMS.
    assert kms.calls == (["decrypt"] if reason == "bad_ciphertext" else [])


def test_plaintext_that_differs_from_the_clear_claims_is_a_refusal():
    kms = FakeKms()
    token = _mint(kms)
    other = json.dumps(
        {"exp": NOW + 900, "p": "send", "phone": PHONE, "src": "scheduled"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    with pytest.raises(GrantRefused) as refused:
        _verify(token, FakeKms(plaintext=other))
    assert refused.value.reason == "bad_ciphertext"


@pytest.mark.parametrize(
    "code",
    ["InvalidCiphertextException", "IncorrectKeyException", "ValidationException"],
)
def test_bad_ciphertext_errors_are_refusals(code):
    token = _mint(FakeKms())
    with pytest.raises(GrantRefused) as refused:
        _verify(token, FakeKms(error=code))
    assert refused.value.reason == "bad_ciphertext"


def test_mint_uses_the_purpose_context_only():
    kms = FakeKms()
    _mint(kms, source="scheduled")
    (request,) = kms.requests
    assert request["KeyId"] == KEY_ARN
    assert request["EncryptionContext"] == {"socialagent:purpose": "recipient-grant"}
    context_text = json.dumps(request["EncryptionContext"])
    for claim_value in (PHONE, PHONE.lstrip("+"), "scheduled", "send", str(NOW + 900)):
        assert claim_value not in context_text


def test_verify_passes_key_id_and_context():
    kms = FakeKms()
    token = _mint(kms)
    _verify(token, kms)
    decrypt = kms.requests[-1]
    assert kms.calls[-1] == "decrypt"
    assert decrypt["KeyId"] == KEY_ARN
    assert decrypt["EncryptionContext"] == {"socialagent:purpose": "recipient-grant"}


def test_ciphertext_from_another_key_is_refused():
    kms = FakeKms()
    claims_bytes = json.dumps(
        {"exp": NOW + 900, "p": "send", "phone": PHONE, "src": "conversation"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    blob = kms.seal(claims_bytes, key_id=OTHER_KEY_ARN)
    token = "v2." + _b64url(claims_bytes) + "." + _b64url(blob)
    with pytest.raises(GrantRefused) as refused:
        _verify(token, kms)
    assert refused.value.reason == "bad_ciphertext"
    assert kms.calls == ["decrypt"]


def test_ciphertext_under_another_context_is_refused():
    kms = FakeKms()
    claims_bytes = json.dumps(
        {"exp": NOW + 900, "p": "send", "phone": PHONE, "src": "conversation"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    blob = kms.seal(claims_bytes, context={"socialagent:purpose": "other"})
    token = "v2." + _b64url(claims_bytes) + "." + _b64url(blob)
    with pytest.raises(GrantRefused) as refused:
        _verify(token, kms)
    assert refused.value.reason == "bad_ciphertext"


def test_clear_claims_altered_is_refused():
    """The clear phone and the expected phone both changed: the plaintext decides."""
    kms = FakeKms()
    token = _mint(kms)
    _v, clear, ciphertext = token.split(".")
    altered = json.loads(base64.urlsafe_b64decode(clear + "=" * (-len(clear) % 4)))
    altered["phone"] = "+15555550100"
    altered_bytes = json.dumps(altered, sort_keys=True, separators=(",", ":")).encode()
    altered_token = "v2." + _b64url(altered_bytes) + "." + ciphertext
    with pytest.raises(GrantRefused) as refused:
        _verify(altered_token, kms, phone="+15555550100")
    assert refused.value.reason == "bad_ciphertext"
    assert kms.calls[-1] == "decrypt"


def test_token_fits_the_cap():
    """The longest grant fits ``MAX_TOKEN_LENGTH``.

    Claims with a 15-digit phone and ``src="scheduled"`` are about 95 bytes. A
    KMS symmetric ciphertext is the plaintext plus a header (the fake adds 200
    bytes, more than KMS does), so about 295 bytes. Base64url is 4/3 of the raw
    size: about 127 + 394 characters, plus ``v2`` and two dots, about 525.
    """
    kms = FakeKms()
    token = _mint(kms, phone="+155555501009999", source="scheduled")
    assert len(token) <= grants.MAX_TOKEN_LENGTH
    assert _verify(token, kms, phone="+155555501009999")["src"] == "scheduled"


def test_v1_token_is_malformed():
    kms = FakeKms()
    token = _mint(kms)
    kms.calls.clear()
    v1_token = "v1" + token[2:]
    with pytest.raises(GrantRefused) as refused:
        _verify(v1_token, kms)
    assert refused.value.reason == "malformed"
    assert kms.calls == []


@pytest.mark.parametrize(
    "code",
    [
        "NotFoundException",
        "DisabledException",
        "KMSInvalidStateException",
        "InvalidKeyUsageException",
        "AccessDeniedException",
        "SomeNewException",
    ],
)
def test_key_problems_fail_closed(code):
    token = _mint(FakeKms())
    with pytest.raises(GrantRefused) as refused:
        _verify(token, FakeKms(error=code))
    assert refused.value.reason == "key_unavailable"


@pytest.mark.parametrize(
    "key_arn", ["", "alias/recipient-grant", "grant-key-placeholder"]
)
def test_unusable_key_fails_closed_in_verify_and_fast_in_mint(key_arn, monkeypatch):
    monkeypatch.delenv("RECIPIENT_GRANT_KEY_ARN", raising=False)
    kms = FakeKms()
    token = _mint(kms)
    with pytest.raises(GrantRefused) as refused:
        verify_grant(token, phone=PHONE, key_arn=key_arn, now=NOW, kms_client=None)
    assert refused.value.reason == "key_unavailable"
    with pytest.raises(ValueError):
        mint_grant(
            PHONE, source="conversation", key_arn=key_arn, now=NOW, kms_client=None
        )


@pytest.mark.parametrize(
    "code",
    [
        "ThrottlingException",
        "KMSInternalException",
        "DependencyTimeoutException",
        "connection",
    ],
)
def test_transient_kms_errors_propagate(code):
    token = _mint(FakeKms())
    with pytest.raises((ClientError, EndpointConnectionError)):
        _verify(token, FakeKms(error=code))


@pytest.mark.parametrize(
    "token",
    [
        "v2.%%%%.AAAA",
        "v2.eyJ.AAAA",  # bad padding / truncated JSON
        "v2." + _b64url(b"\xff\xfe\xfd") + ".AAAA",
        "v2." + _b64url(b"not json") + ".AAAA",
        "v2." + _b64url(b'{"exp": 1}') + ".%%%%",
    ],
)
def test_undecodable_tokens_are_refusals(token):
    kms = FakeKms()
    with pytest.raises(GrantRefused) as refused:
        _verify(token, kms)
    assert refused.value.reason == "malformed"
    assert kms.calls == []


@pytest.mark.parametrize(
    "claims_raw",
    [
        b"[1, 2]",
        json.dumps({"exp": NOW + 900, "p": "send", "phone": PHONE}).encode(),
        json.dumps(
            {
                "exp": NOW + 900,
                "p": "send",
                "phone": PHONE,
                "src": "conversation",
                "x": 1,
            }
        ).encode(),
        json.dumps(
            {"exp": NOW + 900, "p": "send", "phone": None, "src": "conversation"}
        ).encode(),
        json.dumps(
            {"exp": NOW + 900, "p": "send", "phone": 5255, "src": "conversation"}
        ).encode(),
        json.dumps(
            {"exp": str(NOW + 900), "p": "send", "phone": PHONE, "src": "conversation"}
        ).encode(),
        json.dumps(
            {"exp": True, "p": "send", "phone": PHONE, "src": "conversation"}
        ).encode(),
        json.dumps(
            {"exp": NOW + 900, "p": 1, "phone": PHONE, "src": "conversation"}
        ).encode(),
        json.dumps(
            {"exp": NOW + 900, "p": "send", "phone": PHONE, "src": ["conversation"]}
        ).encode(),
        json.dumps(
            {"exp": NOW + 900, "p": "send", "phone": "", "src": "conversation"}
        ).encode(),
    ],
)
def test_malformed_claims_are_refusals(claims_raw):
    kms = FakeKms()
    token = _sealed_over(kms, claims_raw)
    with pytest.raises(GrantRefused) as refused:
        _verify(token, kms)
    assert refused.value.reason == "malformed"
    assert kms.calls == []


@pytest.mark.parametrize("phone", [None, "", 5255, "+"])
def test_bad_phone_argument_is_a_refusal(phone):
    kms = FakeKms()
    token = _mint(kms)
    kms.calls.clear()
    with pytest.raises(GrantRefused) as refused:
        _verify(token, kms, phone=phone)
    assert refused.value.reason == "wrong_phone"
    assert kms.calls == []


def test_local_checks_run_before_kms():
    kms = FakeKms()
    token = _mint(kms)
    kms.calls.clear()
    for phone, now in (("+15555550100", NOW), (PHONE, NOW + 901)):
        with pytest.raises(GrantRefused):
            _verify(token, kms, phone=phone, now=now)
    assert kms.calls == []


@pytest.mark.parametrize("source", ["", "console", None])
def test_mint_fails_fast_on_unknown_source(source):
    with pytest.raises(ValueError):
        mint_grant(PHONE, source=source, key_arn=KEY_ARN, now=NOW, kms_client=FakeKms())


@pytest.mark.parametrize("phone", ["", None, "+"])
def test_mint_fails_fast_on_no_phone(phone):
    with pytest.raises(ValueError):
        mint_grant(
            phone, source="conversation", key_arn=KEY_ARN, now=NOW, kms_client=FakeKms()
        )


def test_refusal_carries_no_secret():
    kms = FakeKms()
    token = _mint(kms)
    with pytest.raises(GrantRefused) as refused:
        _verify(token, kms, phone="+15555550100")
    text = str(refused.value) + repr(refused.value)
    assert token not in text
    assert "5555550100" not in text


def test_key_comes_from_config(monkeypatch):
    monkeypatch.setenv("RECIPIENT_GRANT_KEY_ARN", KEY_ARN)
    built = {}

    def fake_client(service, region_name, config=None):
        built["service"], built["region"] = service, region_name
        built["timeouts"] = (config.connect_timeout, config.read_timeout)
        return FakeKms()

    monkeypatch.setattr(grants.boto3, "client", fake_client)
    kms_token = mint_grant(PHONE, source="conversation", now=NOW)
    assert built == {"service": "kms", "region": "us-east-1", "timeouts": (2, 2)}
    assert kms_token.startswith("v2.")


def _real_kms_client(ciphertext: bytes, monkeypatch):
    """A real botocore KMS client whose requests a before-send hook answers."""
    import boto3
    from botocore.awsrequest import AWSResponse

    class _Raw:
        def __init__(self, body):
            self._body = body

        def stream(self, **_):
            yield self._body

    sealed: dict[str, str] = {}

    def answer(request, **_):
        target = dict(request.headers).get("X-Amz-Target", b"")
        target = target.decode() if isinstance(target, bytes) else target
        sent = json.loads(request.body)
        if target.endswith("Encrypt"):
            sealed["plaintext"] = sent["Plaintext"]
            body = {
                "CiphertextBlob": base64.b64encode(ciphertext).decode(),
                "KeyId": KEY_ARN,
                "EncryptionAlgorithm": "SYMMETRIC_DEFAULT",
            }
        else:
            body = {
                "Plaintext": sealed["plaintext"],
                "KeyId": KEY_ARN,
                "EncryptionAlgorithm": "SYMMETRIC_DEFAULT",
            }
        return AWSResponse(request.url, 200, {}, _Raw(json.dumps(body).encode()))

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    client = boto3.client("kms", region_name="us-east-1")
    client.meta.events.register("before-send", answer)
    return client


def _needles(token: str, ciphertext: bytes) -> list[str]:
    clear = token.split(".")[1]
    claims_bytes = base64.urlsafe_b64decode(clear + "=" * (-len(clear) % 4))
    return [
        token,
        *token.split(".")[1:],
        base64.b64encode(claims_bytes).decode(),
        base64.b64encode(ciphertext).decode(),
    ]


def _log_text_of_round_trip(monkeypatch, caplog) -> tuple[str, list[str]]:
    ciphertext = hashlib.sha256(b"fixed ciphertext").digest() * 8
    client = _real_kms_client(ciphertext, monkeypatch)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        logging.getLogger().setLevel(logging.DEBUG)
        token = mint_grant(
            PHONE, source="conversation", key_arn=KEY_ARN, now=NOW, kms_client=client
        )
        verify_grant(token, phone=PHONE, key_arn=KEY_ARN, now=NOW, kms_client=client)
    return "\n".join(r.getMessage() for r in caplog.records), _needles(
        token, ciphertext
    )


def test_no_grant_in_debug_logs(monkeypatch, caplog):
    from socialagent.app import pin_sdk_loggers

    pin_sdk_loggers()
    text, needles = _log_text_of_round_trip(monkeypatch, caplog)
    assert [n for n in needles if n in text] == []


def test_debug_log_search_can_fail(monkeypatch, caplog):
    """Positive control: with botocore at DEBUG the same search finds the grant,
    so test_no_grant_in_debug_logs is not passing on an empty log."""
    for name in ("botocore", "urllib3"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)
    text, needles = _log_text_of_round_trip(monkeypatch, caplog)
    assert [n for n in needles if n in text] != []

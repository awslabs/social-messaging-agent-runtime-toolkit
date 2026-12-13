# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Recipient grants: which phone an agent turn may send to.

The Lambda that invokes the agent runtime mints a grant for the phone the turn
serves; the agent's sends carry it back, and the notification Lambda sends only
to the phone a valid grant names. Grants are sealed with a per-stack symmetric
KMS key that only the Lambdas use: the minting Lambdas may only encrypt with it,
the notification Lambda may only decrypt, and the agent only carries the token.

A token is ``v2.<claims>.<ciphertext>``, both base64url without padding. The
claims are compact JSON with sorted keys: ``exp`` (epoch seconds), ``p``
(purpose), ``phone`` (E.164) and ``src`` (``conversation`` or ``scheduled``).
The ciphertext is KMS ``Encrypt`` of those same claim bytes. The clear copy
lets the local checks run without KMS; the send is decided on the decrypted
plaintext, which must equal the clear claims byte for byte.

Every Encrypt and Decrypt carries ``GRANT_ENCRYPTION_CONTEXT`` and nothing
else: CloudTrail records the encryption context of each call in clear, so it
names the purpose only, never the phone or another claim.

Every way a token can be wrong raises ``GrantRefused``, never another
exception: a caller that let one escape would have Lambda retry the event into
a DLQ. Local checks run first, so an invalid or stale token costs no KMS call.
A transient KMS error (throttling, a KMS-side failure, no connection) is the
one thing that propagates; the caller decides whether to retry. Nothing here
logs: callers log the refusal's ``reason`` and a masked phone only.
"""

from __future__ import annotations

import base64
import binascii
import json
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from socialagent.config import GrantConfig
from socialagent.utils.phone import normalize_phone

GRANT_TTL_SECONDS = 900
# Lambda's async queue and its retries can deliver a send after the clock it was
# minted on has moved, and two Lambdas' clocks differ a little.
GRANT_CLOCK_SKEW_SECONDS = 30
GRANT_PURPOSE_SEND = "send"
GRANT_SOURCES = ("conversation", "scheduled")
MAX_TOKEN_LENGTH = 1024
TOKEN_VERSION = "v2"
# The IAM grants on the key require this exact context, so a call without it
# is denied before the key is used.
GRANT_ENCRYPTION_CONTEXT = {"socialagent:purpose": "recipient-grant"}

_CLAIM_KEYS = frozenset({"exp", "p", "phone", "src"})
_BAD_CIPHERTEXT_CODES = frozenset(
    {"InvalidCiphertextException", "IncorrectKeyException", "ValidationException"}
)
_TRANSIENT_CODES = frozenset(
    {"ThrottlingException", "KMSInternalException", "DependencyTimeoutException"}
)


# A grant is minted before every agent turn and checked before every direct
# send, inside Lambdas with a reply to deliver: a slow KMS must cost seconds,
# not botocore's default 60 s per try and its retries.
_KMS_CONFIG = Config(
    connect_timeout=2, read_timeout=2, retries={"max_attempts": 2, "mode": "standard"}
)


class GrantRefused(Exception):
    """A grant that does not let this send go out. ``reason`` names why."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    if not text or not all(c.isalnum() or c in "-_" for c in text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _key_region(key_arn: str) -> str:
    """The Region of a KMS key ARN, or ``ValueError`` for an id or alias without one."""
    parts = key_arn.split(":") if key_arn else []
    if len(parts) < 6 or parts[0] != "arn" or parts[2] != "kms" or not parts[3]:
        raise ValueError("the grant key must be a KMS key ARN")
    return parts[3]


def _resolve(key_arn: str | None, kms_client):
    """The key ARN to use and a KMS client for it; ``ValueError`` when unusable."""
    key_arn = GrantConfig.from_env().key_arn if key_arn is None else key_arn
    region = _key_region(key_arn)
    return key_arn, kms_client or boto3.client(
        "kms", region_name=region, config=_KMS_CONFIG
    )


def _usable_phone(phone: object) -> str | None:
    if not isinstance(phone, str) or not phone:
        return None
    normalized = normalize_phone(phone)
    return normalized if len(normalized) > 1 else None


def mint_grant(
    phone: str,
    *,
    source: str,
    key_arn: str | None = None,
    now: float | None = None,
    kms_client=None,
) -> str:
    """A grant for *phone*, valid for ``GRANT_TTL_SECONDS``.

    Raises ``ValueError`` for an unusable key, phone or source (the minting
    Lambda is misconfigured, so it must not pass silently) and lets KMS errors
    propagate.
    """
    normalized = _usable_phone(phone)
    if normalized is None:
        raise ValueError("a grant needs a phone")
    if source not in GRANT_SOURCES:
        raise ValueError(f"grant source must be one of {GRANT_SOURCES}")
    key_arn, client = _resolve(key_arn, kms_client)
    issued = int(time.time() if now is None else now)
    claims = {
        "exp": issued + GRANT_TTL_SECONDS,
        "p": GRANT_PURPOSE_SEND,
        "phone": normalized,
        "src": source,
    }
    claims_bytes = json.dumps(claims, sort_keys=True, separators=(",", ":")).encode()
    ciphertext = client.encrypt(
        KeyId=key_arn,
        Plaintext=claims_bytes,
        EncryptionContext=GRANT_ENCRYPTION_CONTEXT,
    )["CiphertextBlob"]
    return ".".join(
        (TOKEN_VERSION, _b64url_encode(claims_bytes), _b64url_encode(ciphertext))
    )


def _decode(token: object) -> tuple[bytes, dict, bytes]:
    """``(claim bytes, claims, ciphertext)`` of a well-formed token, else ``GrantRefused``."""
    if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH:
        raise GrantRefused("malformed")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_VERSION:
        raise GrantRefused("malformed")
    try:
        claims_bytes = _b64url_decode(parts[1])
        claims = json.loads(claims_bytes.decode("utf-8"))
        ciphertext = _b64url_decode(parts[2])
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise GrantRefused("malformed") from None
    if not isinstance(claims, dict) or set(claims) != _CLAIM_KEYS:
        raise GrantRefused("malformed")
    exp, purpose, phone, source = (
        claims["exp"],
        claims["p"],
        claims["phone"],
        claims["src"],
    )
    if type(exp) is not int or not all(
        isinstance(v, str) for v in (purpose, phone, source)
    ):
        raise GrantRefused("malformed")
    if not phone:
        raise GrantRefused("malformed")
    return claims_bytes, claims, ciphertext


def verify_grant(
    token: object,
    *,
    phone: object,
    key_arn: str | None = None,
    now: float | None = None,
    kms_client=None,
) -> dict:
    """The claims of *token* when it grants a send to *phone* now.

    Raises ``GrantRefused`` for anything that does not, an unusable key
    included (fail closed). Transient KMS errors propagate.
    """
    claims_bytes, claims, ciphertext = _decode(token)
    wanted = _usable_phone(phone)
    if wanted is None or normalize_phone(claims["phone"]) != wanted:
        raise GrantRefused("wrong_phone")
    current = time.time() if now is None else now
    if claims["exp"] <= current:
        raise GrantRefused("expired")
    if claims["exp"] > current + GRANT_TTL_SECONDS + GRANT_CLOCK_SKEW_SECONDS:
        raise GrantRefused("too_long_lived")
    if claims["p"] != GRANT_PURPOSE_SEND:
        raise GrantRefused("wrong_purpose")
    if claims["src"] not in GRANT_SOURCES:
        raise GrantRefused("wrong_source")
    try:
        key_arn, client = _resolve(key_arn, kms_client)
    except ValueError:
        raise GrantRefused("key_unavailable") from None
    try:
        # KeyId makes KMS refuse a ciphertext sealed under any other key.
        plaintext = client.decrypt(
            CiphertextBlob=ciphertext,
            KeyId=key_arn,
            EncryptionContext=GRANT_ENCRYPTION_CONTEXT,
        )["Plaintext"]
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in _TRANSIENT_CODES:
            raise
        if code in _BAD_CIPHERTEXT_CODES:
            raise GrantRefused("bad_ciphertext") from None
        raise GrantRefused("key_unavailable") from None
    # The local checks read the clear copy; the send is decided on what KMS
    # decrypted, so the two must be the same bytes.
    if plaintext != claims_bytes:
        raise GrantRefused("bad_ciphertext")
    return json.loads(plaintext.decode("utf-8"))

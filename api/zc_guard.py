"""ZeroClick request signature verification.

Implements the public zc-signature specification:
https://zeroclick.ai/docs/integrate/signature-spec

- Header grammar: ``t=<unix seconds>,kid=<hsec_...>,v1=<64 lowercase hex>``
  (sandbox traffic appends ``,sb=1``; unknown members are ignored).
- Canonical string: six fields joined by ``\\n`` (LF, no trailing newline):
  1. ``t`` byte-for-byte as received
  2. uppercased HTTP method
  3. raw percent-encoded path + query exactly as sent
  4. lowercase hex SHA-256 of the exact raw body bytes
  5. ``zc-request-id`` header value
  6. ``zc-agent-id`` header value, or empty string when absent
- Signature: HMAC-SHA256(secret, canonical string), lowercase hex,
  compared in constant time.
- Timestamp tolerance: 300 seconds by default, both directions.
- Every failure maps to the same 401 body; the reason is for server logs
  only and is never returned to the caller.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time

EMPTY_BODY_SHA256 = (
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
)
_T_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_T_DIGITS = re.compile(r"^[0-9]{1,20}$")


class GuardError(Exception):
    """A signature verification failure. ``reason`` is the internal taxonomy."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _parse_signature(value: str) -> dict[str, str]:
    """Parse the zc-signature header per the spec grammar."""
    members: dict[str, str] = {}
    for raw_member in value.split(","):
        member = raw_member.strip()
        if "=" not in member:
            raise GuardError("malformed_signature")
        key, _, val = member.partition("=")
        key = key.strip()
        val = val.strip()
        if not key:
            raise GuardError("malformed_signature")
        if key in members:
            raise GuardError("malformed_signature")  # duplicate member key
        members[key] = val
    # t, kid and v1 must all be present and valid; unknown keys are ignored.
    if "t" not in members or "kid" not in members or "v1" not in members:
        raise GuardError("malformed_signature")
    if not _T_DIGITS.match(members["t"]):
        raise GuardError("malformed_signature")
    if not members["kid"]:
        raise GuardError("malformed_signature")
    if not _T_HEX64.match(members["v1"]):
        raise GuardError("malformed_signature")
    return members


def canonical_string(
    *,
    timestamp: str,
    method: str,
    raw_target: str,
    body: bytes,
    request_id: str,
    agent_id: str,
) -> str:
    body_digest = hashlib.sha256(body).hexdigest()
    return "\n".join(
        [
            timestamp,
            method.upper(),
            raw_target,
            body_digest,
            request_id,
            agent_id,
        ]
    )


def verify_request(
    *,
    method: str,
    raw_target: str,
    body: bytes,
    headers: dict[str, str],
    secrets: dict[str, str],
    tolerance_seconds: int = 300,
    now: float | None = None,
) -> tuple[str, str]:
    """Verify a ZeroClick-forwarded request.

    ``headers`` keys must be lowercased. Returns ``(request_id, agent_id)``
    on success; raises :class:`GuardError` with an internal reason otherwise.
    """
    signature = headers.get("zc-signature")
    if not signature:
        raise GuardError("missing_signature")

    parsed = _parse_signature(signature)
    timestamp = int(parsed["t"])
    clock = time.time() if now is None else now
    if abs(clock - timestamp) > tolerance_seconds:
        raise GuardError("stale_timestamp")

    request_id = headers.get("zc-request-id", "")
    if not request_id:
        raise GuardError("missing_request_id")
    agent_id = headers.get("zc-agent-id", "")

    secret = secrets.get(parsed["kid"])
    if secret is None:
        raise GuardError("unknown_kid")

    canonical = canonical_string(
        timestamp=parsed["t"],
        method=method,
        raw_target=raw_target,
        body=body,
        request_id=request_id,
        agent_id=agent_id,
    )
    expected = hmac.new(
        secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, parsed["v1"]):
        raise GuardError("invalid_signature")

    return request_id, agent_id


def sign_request(
    *,
    secret: str,
    kid: str,
    method: str,
    raw_target: str,
    body: bytes,
    request_id: str,
    agent_id: str = "",
    timestamp: int | None = None,
    sandbox: bool = False,
) -> str:
    """Build a zc-signature header value (used by the test suite).

    This is the signing side of the same spec, implemented independently
    from ``verify_request`` so the tests cross-check the verifier.
    """
    t = str(int(time.time()) if timestamp is None else timestamp)
    canonical = canonical_string(
        timestamp=t,
        method=method,
        raw_target=raw_target,
        body=body,
        request_id=request_id,
        agent_id=agent_id,
    )
    v1 = hmac.new(
        secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    value = f"t={t},kid={kid},v1={v1}"
    if sandbox:
        value += ",sb=1"
    return value

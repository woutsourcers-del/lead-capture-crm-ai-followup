"""ZeroClick usage API client (stdlib only).

Wire shapes follow the official Python seller SDK (zeroclick-sellers
0.7.0) and the public docs:

- Allowance check: ``POST {base}/v1/usage/check`` with the usage:read key.
  Request: ``{"zcRequestId", "serviceSlug", "usage": [{"meterSlug",
  "quantity"}]}``. Response: ``{"allowed": bool, "reason": str | null}``.
  See https://zeroclick.ai/docs/integrate/check-allowances
- Usage report: ``POST {base}/v1/usage`` with the usage:write key.
  Request: ``{"zcAgentId", "idempotencyKey", "serviceSlug", "meterSlug",
  "quantity", "occurredAt"?}``. Success: ``{"recorded": true,
  "duplicate": bool, "usageEvent": {...}}``.
  See https://zeroclick.ai/docs/integrate/settle-usage
- Synchronous settlement (the preferred path) is the ``zc-usage`` response
  header: a JSON array of ``{"serviceSlug", "meterSlug", "quantity"}`` on
  2xx responses only. Built by :func:`usage_header`.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

USER_AGENT = "lead-capture-api/1.0 (python-stdlib)"


class ZcApiError(Exception):
    """A transport or API error talking to ZeroClick (not a denial)."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _post_json(
    url: str, api_key: str, payload: dict, timeout: float
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body) if body else {}
        except ValueError:
            parsed = {}
        raise ZcApiError(
            f"ZeroClick API HTTP {exc.code}: {parsed or body[:200]}",
            status=exc.code,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ZcApiError(f"ZeroClick API unreachable: {exc}") from exc


def check_allowance(
    *,
    base_url: str,
    read_key: str,
    zc_request_id: str,
    service_slug: str,
    meter_slug: str,
    quantity: int = 1,
    timeout: float = 1.5,
) -> tuple[bool, str | None]:
    """Ask ZeroClick whether the buyer's plan covers this request.

    Returns ``(allowed, reason)``. Raises :class:`ZcApiError` when the
    allowance API gives no usable answer (timeout, 5xx, bad response).
    """
    payload = {
        "zcRequestId": zc_request_id,
        "serviceSlug": service_slug,
        "usage": [{"meterSlug": meter_slug, "quantity": quantity}],
    }
    status, body = _post_json(
        f"{base_url}/v1/usage/check", read_key, payload, timeout
    )
    if status >= 400:
        raise ZcApiError(
            f"Allowance check HTTP {status}: {body}", status=status
        )
    if not isinstance(body, dict) or not isinstance(body.get("allowed"), bool):
        raise ZcApiError(f"Allowance check invalid response: {body}")
    return body["allowed"], body.get("reason")


def report_usage(
    *,
    base_url: str,
    write_key: str,
    zc_agent_id: str,
    idempotency_key: str,
    service_slug: str,
    meter_slug: str,
    quantity: int = 1,
    occurred_at: str | None = None,
    timeout: float = 10.0,
) -> dict:
    """Report usage asynchronously (``POST /v1/usage``).

    The idempotency key must be derived from stable facts (request id +
    meter) so a retry never double-bills. Returns the parsed response
    (``{"recorded": true, "duplicate": bool, "usageEvent": {...}}``).
    Raises :class:`ZcApiError` on failure; a failed report after delivery
    means work went unbilled — log it, never fail the buyer request.
    """
    payload: dict = {
        "zcAgentId": zc_agent_id,
        "idempotencyKey": idempotency_key,
        "serviceSlug": service_slug,
        "meterSlug": meter_slug,
        "quantity": quantity,
    }
    if occurred_at is not None:
        payload["occurredAt"] = occurred_at
    status, body = _post_json(f"{base_url}/v1/usage", write_key, payload, timeout)
    if status >= 400:
        raise ZcApiError(f"Usage report HTTP {status}: {body}", status=status)
    if not isinstance(body, dict) or body.get("recorded") is not True:
        raise ZcApiError(f"Usage report invalid response: {body}")
    return body


def usage_header(*, service_slug: str, meter_slug: str, quantity: int) -> str:
    """Build the ``zc-usage`` response header value (compact JSON)."""
    return json.dumps(
        [
            {
                "serviceSlug": service_slug,
                "meterSlug": meter_slug,
                "quantity": quantity,
            }
        ],
        separators=(",", ":"),
    )


def payment_required_body(
    *, service_slug: str, meter_slug: str, quantity: int = 1
) -> dict:
    """Build the 402 refusal body ZeroClick expects for a denied buyer."""
    return {
        "error": "payment_required",
        "serviceSlug": service_slug,
        "usage": [{"meterSlug": meter_slug, "quantity": quantity}],
    }

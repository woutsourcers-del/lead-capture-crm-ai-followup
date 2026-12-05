"""Lead-capture API (v1) — stdlib-only Python HTTP service.

One endpoint, ``POST /v1/capture-lead``, plus ``GET /health``.

Request pipeline (in order — the ZeroClick contract requires verify
before everything, and no billing on a non-2xx):

1. Verify the ``zc-signature`` header (live mode only). Any failure ->
   ``401 {"error": "invalid_zeroclick_signature"}``. The failure reason
   is logged server-side and never returned.
2. Parse the JSON body -> 400 on invalid JSON.
3. Allowance check (live mode + read key configured). Denied ->
   ``402 {"error": "payment_required", ...}``. Allowance API outage ->
   the configured policy: ``allow`` (default, serve anyway) or ``deny``
   (``503 {"error": "allowance_unavailable"}``).
4. Validate + normalise the lead -> 422 on invalid input.
5. Draft the follow-up with the AI (Pollinations; template fallback).
6. Store the lead + draft in SQLite. No email is sent in v1.
7. Respond 200 ``{lead_id, status, follow_up_draft, stored_where,
   draft_source, allowance_status}`` and settle usage:
   - ``header`` mode (default): ``zc-usage`` response header, 2xx only.
   - ``async`` mode: ``POST /v1/usage`` after the work (failure is
     logged, never fails the buyer request).
   - ``off`` or no ZeroClick credentials: no settlement, with a log line.

Standalone mode (no ``ZEROCLICK_SIGNING_SECRET`` configured): steps 1,
3 and 7 are skipped with a log line, so the API works for local
testing without a ZeroClick account. Never run standalone in
production: it accepts unsigned requests.

Run: ``python3 app.py`` (reads env, defaults PORT 8080, DATA_DIR data).
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import config
from ai_draft import draft_follow_up
from leads import LeadStore, ValidationError, new_lead_id, validate_lead
from zc_client import (
    ZcApiError,
    check_allowance,
    payment_required_body,
    report_usage,
    usage_header,
)
from zc_guard import GuardError, verify_request

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S%z",
)
log = logging.getLogger("lead-capture-api")

STORE: LeadStore | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_body(handler: BaseHTTPRequestHandler, status: int, payload: dict,
               extra_headers: dict[str, str] | None = None) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    for key, value in (extra_headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # Quieter default logging: one line per request, from _log_request.
    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass

    def _lower_headers(self) -> dict[str, str]:
        return {k.lower(): v for k, v in self.headers.items()}

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            _json_body(self, 200, {
                "status": "ok",
                "service": "lead-capture-api",
                "version": "1.0.0",
                "mode": "live" if config.LIVE_MODE else "standalone",
            })
        else:
            _json_body(self, 404, {"error": "not_found"})
        log.info("GET %s -> %s", self.path, "200" if self.path == "/health" else "404")

    def do_POST(self) -> None:  # noqa: N802
        if self.path.split("?")[0] != "/v1/capture-lead":
            _json_body(self, 404, {"error": "not_found"})
            return
        self._capture_lead()

    def _capture_lead(self) -> None:
        assert STORE is not None
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length > 0 else b""
        headers = self._lower_headers()
        raw_target = self.path  # http.server keeps the raw, encoded target
        zc_request_id: str | None = headers.get("zc-request-id")
        zc_agent_id: str | None = headers.get("zc-agent-id")
        allowance_status = "not_checked"

        try:
            # 1. Verify the ZeroClick signature (live mode only).
            if config.LIVE_MODE:
                try:
                    zc_request_id, zc_agent_id = verify_request(
                        method=self.command,
                        raw_target=raw_target,
                        body=raw_body,
                        headers=headers,
                        secrets=config.signing_secrets(),
                        tolerance_seconds=config.ZEROCLICK_TOLERANCE_SECONDS,
                    )
                except GuardError as exc:
                    log.warning("guard refused: %s", exc.reason)
                    STORE.log_error("guard", exc.reason)
                    _json_body(self, 401,
                               {"error": "invalid_zeroclick_signature"})
                    return
            else:
                log.info("standalone mode: guard skipped (no signing secret)")

            # 2. Parse the JSON body.
            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else None
            except (ValueError, UnicodeDecodeError):
                _json_body(self, 400, {
                    "error": "invalid_json",
                    "message": "Request body must be valid JSON",
                })
                return
            if not isinstance(payload, dict):
                _json_body(self, 400, {
                    "error": "invalid_json",
                    "message": "Request body must be a JSON object",
                })
                return

            # 3. Allowance check (live mode + read key configured).
            if config.LIVE_MODE and config.ZEROCLICK_USAGE_READ_KEY:
                try:
                    allowed, reason = check_allowance(
                        base_url=config.ZEROCLICK_USAGE_URL,
                        read_key=config.ZEROCLICK_USAGE_READ_KEY,
                        zc_request_id=zc_request_id or "",
                        service_slug=config.ZEROCLICK_SERVICE_SLUG,
                        meter_slug=config.ZEROCLICK_METER_SLUG,
                        quantity=1,
                        timeout=config.ZEROCLICK_CHECK_TIMEOUT,
                    )
                    if not allowed:
                        log.info("allowance denied: %s", reason)
                        _json_body(self, 402, payment_required_body(
                            service_slug=config.ZEROCLICK_SERVICE_SLUG,
                            meter_slug=config.ZEROCLICK_METER_SLUG,
                            quantity=1,
                        ))
                        return
                    allowance_status = "allowed"
                except ZcApiError as exc:
                    log.warning("allowance check unavailable: %s", exc)
                    STORE.log_error("allowance_check", str(exc))
                    if config.ZEROCLICK_ALLOWANCE_POLICY == "deny":
                        _json_body(self, 503,
                                   {"error": "allowance_unavailable"})
                        return
                    allowance_status = "unavailable"
            elif config.LIVE_MODE:
                log.info("allowance check skipped: no usage read key configured")

            # 4. Validate + normalise the lead.
            try:
                lead = validate_lead(payload)
            except ValidationError as exc:
                _json_body(self, 422, {
                    "error": "invalid_lead",
                    "message": str(exc),
                })
                return

            # 5. Draft the follow-up (AI, with template fallback).
            draft, draft_source = draft_follow_up(
                lead,
                base_url=config.POLLINATIONS_BASE_URL,
                model=config.POLLINATIONS_MODEL,
                timeout=config.POLLINATIONS_TIMEOUT,
                api_key=config.POLLINATIONS_API_KEY,
            )

            # 6. Store the lead + draft. No email is sent in v1.
            lead_id = new_lead_id()
            STORE.save_lead(
                lead_id=lead_id,
                lead=lead,
                draft=draft,
                draft_source=draft_source,
                zc_request_id=zc_request_id,
                zc_agent_id=zc_agent_id,
            )

            # 7. Settle usage.
            extra_headers: dict[str, str] = {}
            if config.LIVE_MODE and config.ZEROCLICK_USAGE_MODE == "header":
                extra_headers["zc-usage"] = usage_header(
                    service_slug=config.ZEROCLICK_SERVICE_SLUG,
                    meter_slug=config.ZEROCLICK_METER_SLUG,
                    quantity=1,
                )
            elif config.LIVE_MODE and config.ZEROCLICK_USAGE_MODE == "async":
                if config.ZEROCLICK_USAGE_WRITE_KEY and zc_agent_id:
                    try:
                        result = report_usage(
                            base_url=config.ZEROCLICK_USAGE_URL,
                            write_key=config.ZEROCLICK_USAGE_WRITE_KEY,
                            zc_agent_id=zc_agent_id,
                            idempotency_key=f"{zc_request_id}_{config.ZEROCLICK_METER_SLUG}",
                            service_slug=config.ZEROCLICK_SERVICE_SLUG,
                            meter_slug=config.ZEROCLICK_METER_SLUG,
                            quantity=1,
                            occurred_at=_now_iso(),
                        )
                        log.info("usage reported: duplicate=%s",
                                 result.get("duplicate"))
                    except ZcApiError as exc:
                        # A failed report after delivery means unbilled work:
                        # log it, never fail the buyer request.
                        log.warning("usage report failed (unbilled work): %s", exc)
                        STORE.log_error("usage_report", str(exc))
                else:
                    log.info("usage report skipped: no write key or no agent id")
            elif config.LIVE_MODE:
                log.info("usage settlement off (ZEROCLICK_USAGE_MODE=off)")
            else:
                log.info("usage reporting skipped: no ZeroClick credentials "
                         "configured (standalone mode)")

            _json_body(self, 200, {
                "lead_id": lead_id,
                "status": "captured",
                "follow_up_draft": draft,
                "stored_where": "sqlite",
                "draft_source": draft_source,
                "allowance_status": allowance_status,
            }, extra_headers)
            log.info("POST /v1/capture-lead -> 200 lead_id=%s draft=%s "
                     "allowance=%s", lead_id, draft_source, allowance_status)
        except Exception as exc:  # pragma: no cover - safety net
            log.exception("unexpected error: %s", exc)
            try:
                STORE.log_error("handler", str(exc))
            except Exception:
                pass
            try:
                _json_body(self, 500, {"error": "internal_error"})
            except Exception:
                pass


def main() -> int:
    global STORE
    os.makedirs(config.DATA_DIR, exist_ok=True)
    db_path = os.path.join(config.DATA_DIR, "leads.db")
    STORE = LeadStore(db_path)
    mode = "live" if config.LIVE_MODE else "standalone"
    log.info("lead-capture-api v1.0.0 starting on %s:%d (mode=%s, data=%s)",
             config.HOST, config.PORT, mode, db_path)
    if not config.LIVE_MODE:
        log.warning("ZEROCLICK_SIGNING_SECRET not set: guard, allowance "
                    "check and usage reporting are disabled (standalone "
                    "mode). Never expose this mode publicly.")
    else:
        log.info("guard enabled (kid=%s), service=%s, meter=%s, "
                 "usage_mode=%s, allowance_policy=%s",
                 config.ZEROCLICK_SIGNING_KID, config.ZEROCLICK_SERVICE_SLUG,
                 config.ZEROCLICK_METER_SLUG, config.ZEROCLICK_USAGE_MODE,
                 config.ZEROCLICK_ALLOWANCE_POLICY)
    server = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

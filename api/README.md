# Lead Capture API (v1)

A small Python service that sells the lead-capture workflow to AI agents
through [ZeroClick](https://zeroclick.ai): an agent sends a lead, the API
validates and stores it, drafts a personalised follow-up with AI, and
returns the draft in the response. Built for the ZeroClick billing guard
contract — signature verification, allowance check, usage settlement.

> **No real credentials are included.** Every secret comes from the
> environment (see `.env.example`). Nothing is deployed yet — see
> [What remains](#what-remains).

## What it does

`POST /v1/capture-lead` — accepts a lead, returns a follow-up draft:

```json
// request
{
  "name": "Priya Sharma",
  "email": "priya@example.com",
  "company": "Acme Corp",
  "source": "agent-website",
  "interest": "smart lockers for a residential complex"
}
```

```json
// response (200)
{
  "lead_id": "lead_3b648cdaf752774d",
  "status": "captured",
  "follow_up_draft": "Hi Priya Sharma,\n\nThanks for reaching out...",
  "stored_where": "sqlite",
  "draft_source": "pollinations",
  "allowance_status": "allowed"
}
```

`GET /health` returns `{"status": "ok", "mode": "live"|"standalone", ...}`.

Pipeline, in order (the ZeroClick contract requires verify-before-everything,
and no billing on a non-2xx):

1. **Verify** the `zc-signature` header (live mode only). Failure →
   `401 {"error": "invalid_zeroclick_signature"}`.
2. **Parse** the JSON body → 400 on invalid JSON.
3. **Allowance check** (`POST /v1/usage/check`, live mode + read key).
   Denied → `402 {"error": "payment_required", ...}`. Outage → policy
   `allow` (default, serve anyway) or `deny` (`503`).
4. **Validate + normalise** the lead → 422 on invalid input.
5. **Draft** the follow-up with AI (Pollinations; template fallback).
6. **Store** the lead + draft in SQLite. **No email is sent in v1** — the
   draft is returned in the response and logged.
7. **Settle usage**: `zc-usage` response header on 2xx (default), or
   async `POST /v1/usage` when `ZEROCLICK_USAGE_MODE=async`.

## How it maps to the n8n workflow

Source: `~/workspace/github-repos/lead-capture-crm-ai-followup/`
(`lead-capture-crm-ai-followup.json` + README). Same logic, minus the
parts that need accounts that don't exist yet.

| n8n node | API equivalent |
| --- | --- |
| Lead Capture Webhook | `POST /v1/capture-lead` |
| Validate & Normalize Lead | `leads.validate_lead()` — same rules: name required/trimmed; email required/trimmed/lowercased + same regex; phone optional/trimmed |
| HubSpot Configured? (false) | No CRM wired yet — the Sheets fallback path is the model: store locally in SQLite (`leads.py`) |
| Draft Personalized Follow-up (AI Agent) | `ai_draft.draft_follow_up()` — same system message + prompt, via Pollinations instead of OpenAI |
| Send Follow-up Email (Gmail) | **Not in v1** — no Gmail credentials exist; the draft is returned in the response |
| Log Lead & Follow-up to Google Sheets | SQLite `leads` table (lead, draft, draft source, zc ids, status) |
| Error Trigger → Log Error to Sheets | SQLite `errors` table + server logs |

Field note: the n8n workflow requires `interest`; the API takes `name`,
`email`, `company`, `source` (plus optional `phone` / `interest`). Only
`name` and `email` are required here — `company`/`interest` feed the
draft, and a bare lead still gets a usable (generic) draft.

## Run it

No dependencies — Python 3.10+ standard library only.

```bash
cp .env.example .env        # fill in after ZeroClick signup; empty = standalone
python3 app.py              # listens on 127.0.0.1:8080 (PORT/HOST/DATA_DIR)
```

Standalone mode (no `ZEROCLICK_SIGNING_SECRET`): the guard, allowance
check and usage reporting are skipped with a log line, so you can test
without a ZeroClick account. **Never expose standalone mode publicly.**

Live mode: set `ZEROCLICK_SIGNING_SECRET` + `ZEROCLICK_SIGNING_KID`
from the ZeroClick dashboard (Implementation tab), plus the usage keys.

## curl examples

Standalone (no signature needed):

```bash
curl -s -X POST http://127.0.0.1:8080/v1/capture-lead \
  -H "Content-Type: application/json" \
  -d '{"name":"Priya Sharma","email":"priya@example.com","company":"Acme Corp","source":"test","interest":"smart lockers"}'
```

Live (signed — compute the header with the helper in `zc_guard.py`):

```bash
BODY='{"name":"Priya Sharma","email":"priya@example.com","company":"Acme Corp","source":"test","interest":"smart lockers"}'
SIG=$(python3 -c "
from zc_guard import sign_request
print(sign_request(secret='\$ZEROCLICK_SIGNING_SECRET', kid='\$ZEROCLICK_SIGNING_KID',
  method='POST', raw_target='/v1/capture-lead', body='''$BODY'''.encode(),
  request_id='zcreq_demo_1', agent_id='agt_demo_1'))")
curl -s -i -X POST http://127.0.0.1:8080/v1/capture-lead \
  -H "Content-Type: application/json" \
  -H "zc-signature: $SIG" \
  -H "zc-request-id: zcreq_demo_1" \
  -H "zc-agent-id: agt_demo_1" \
  -d "$BODY"
# -> 200 with header: zc-usage: [{"serviceSlug":"lead-capture","meterSlug":"leads","quantity":1}]
```

Invalid lead:

```bash
curl -s -X POST http://127.0.0.1:8080/v1/capture-lead \
  -H "Content-Type: application/json" \
  -d '{"name":"Bad Lead","email":"not-an-email"}'
# -> 422 {"error": "invalid_lead", "message": "Invalid email format"}
```

## The guard protocol, as implemented

Docs: [What is ZeroClick](https://docs.zeroclick.ai) ·
[REST walkthrough](https://zeroclick.ai/docs/integrate/rest-walkthrough) ·
[Signature spec](https://zeroclick.ai/docs/integrate/signature-spec) ·
[Verify requests](https://zeroclick.ai/docs/integrate/verify-requests) ·
[Headers](https://zeroclick.ai/docs/resources/headers) ·
[Check allowances](https://zeroclick.ai/docs/integrate/check-allowances) ·
[Settle usage](https://zeroclick.ai/docs/integrate/settle-usage) ·
[Keys and secrets](https://zeroclick.ai/docs/integrate/keys-and-secrets)

- **Signature** (`zc_guard.py`): `zc-signature` grammar
  `t=<unix>,kid=<hsec_…>,v1=<64 lowercase hex>` (`,sb=1` on sandbox is
  ignored). Canonical string = six fields joined by `\n`: `t` verbatim,
  uppercased method, raw percent-encoded path+query, SHA-256 hex of the
  exact raw body bytes, `zc-request-id`, `zc-agent-id` (or empty).
  HMAC-SHA256 with the secret for `kid`, constant-time compare.
  Timestamp tolerance 300s both directions. Duplicate members,
  non-numeric/over-long `t`, or a non-hex `v1` are malformed. Every
  failure → one `401 {"error": "invalid_zeroclick_signature"}`; the
  reason (`missing_signature`, `malformed_signature`,
  `stale_timestamp`, `missing_request_id`, `unknown_kid`,
  `invalid_signature`) is logged server-side only.
- **Raw target**: `http.server` hands the handler the raw request
  target (`self.path`), still percent-encoded — exactly what the
  canonical string needs.
- **Allowance**: `POST {ZEROCLICK_USAGE_URL}/v1/usage/check`
  (`https://api.zeroclick.io` by default) with the `usage:read` key,
  body `{"zcRequestId", "serviceSlug", "usage": [{"meterSlug",
  "quantity": 1}]}`, response `{"allowed": bool, "reason": str|null}`.
  Timeout 1.5s (SDK default). Denial → the 402 body
  `{"error": "payment_required", "serviceSlug", "usage": [...]}`.
- **Usage**: primary path is the `zc-usage` response header
  (`[{"serviceSlug", "meterSlug", "quantity": 1}]`, 2xx only).
  Async path (`ZEROCLICK_USAGE_MODE=async`) is `POST /v1/usage` with
  the `usage:write` key, body `{"zcAgentId", "idempotencyKey",
  "serviceSlug", "meterSlug", "quantity", "occurredAt"?}`; the
  idempotency key is derived from request id + meter
  (`{zc-request-id}_leads`), never random. A failed report after
  delivery is logged, never fails the buyer request.
- **Keys**: signing secret `zcsec_` + 48 chars, kid `hsec_…`; usage
  keys `zc_` + 48 chars with scopes `usage:read` / `usage:write` (a
  single both-scopes key backfills both). Rotation: keep both kids in
  `ZEROCLICK_SIGNING_SECRETS` as a JSON map until the old one ages out.

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `PORT` / `HOST` | `8080` / `127.0.0.1` | Bind address |
| `DATA_DIR` | `data` | SQLite file `leads.db` lives here; gitignored |
| `POLLINATIONS_BASE_URL` | `https://text.pollinations.ai` | Free text API |
| `POLLINATIONS_MODEL` | `openai` | Also `openai-fast` |
| `POLLINATIONS_API_KEY` | _(empty)_ | Optional free key from enter.pollinations.ai — removes the anonymous limit |
| `POLLINATIONS_TIMEOUT` | `60` | Seconds per draft attempt |
| `ZEROCLICK_USAGE_URL` | `https://api.zeroclick.io` | Base URL for `/v1/usage/check` + `/v1/usage` |
| `ZEROCLICK_SIGNING_SECRET` | _(empty)_ | `zcsec_…` from the dashboard; empty = standalone mode |
| `ZEROCLICK_SIGNING_KID` | `hsec_test` | Must match the dashboard kid exactly |
| `ZEROCLICK_SIGNING_SECRETS` | _(empty)_ | JSON map `{"hsec_…": "zcsec_…"}` for rotation |
| `ZEROCLICK_API_KEY` | _(empty)_ | Both-scopes key; backfills read + write |
| `ZEROCLICK_USAGE_READ_KEY` | _(falls back to API key)_ | `usage:read` — allowance checks |
| `ZEROCLICK_USAGE_WRITE_KEY` | _(falls back to API key)_ | `usage:write` — usage reports |
| `ZEROCLICK_SERVICE_SLUG` | `lead-capture` | As configured in the dashboard |
| `ZEROCLICK_METER_SLUG` | `leads` | One unit per captured lead |
| `ZEROCLICK_ALLOWANCE_POLICY` | `allow` | `allow` (serve on outage) or `deny` (503) |
| `ZEROCLICK_USAGE_MODE` | `header` | `header`, `async`, or `off` |
| `ZEROCLICK_CHECK_TIMEOUT` | `1.5` | Seconds for the allowance check |
| `ZEROCLICK_TOLERANCE_SECONDS` | `300` | Signature timestamp tolerance |

## Pollinations note (read this)

The AI draft uses the Pollinations free text API, OpenAI-compatible,
no key required. Verified live 2026-12-05: `POST
{text.pollinations.ai}/openai/v1/chat/completions` returns HTTP 200
with a normal chat-completion JSON (models `openai` and `openai-fast`
both answered). Two limits found while testing:

1. **Anonymous free tier = 100 replies/day per IP.** The API answers
   `402 {"error": {"code": "FREE_LIMIT", "message": "Free limit
   reached: 100 replies a day per IP..."}}` once the quota is used up
   (resets 00:00 UTC). This VM shares one egress IP, so the quota can
   already be spent before the service makes a call. The Oracle VPS
   has its own public IP, so its quota is the service's own — but 100
   drafts/day is still a real ceiling for a selling service.
2. **Occasional dropped connections** (`RemoteDisconnected`) — retried
   3 times with a 1s backoff before falling back.

When Pollinations fails for any reason the service returns a
clearly-labelled template draft instead (`draft_source: "template"`
in the response, stored in the DB) and keeps working. The durable fix
is a free Pollinations API key from
https://enter.pollinations.ai (GitHub sign-in, no card) set as
`POLLINATIONS_API_KEY` — unlimited replies. That key can only be
created by the user; it is not in this repo.

## What remains

1. **Deploy to the Oracle VPS** — see `DEPLOY.md`. SSH from the build
   VM is blocked, so deployment goes through the user's browser +
   Oracle Cloud Shell. No deploy script is included on purpose: nothing
   here may delete `data/`.
2. **ZeroClick seller signup + Stripe onboarding** — only the user can
   do this (dashboard at dashboard.zeroclick.io). It produces the
   signing secret + kid, the usage read/write keys, the service/meter
   slugs, and the hosted pay URL (`https://<seller>.pay.zeroclick.io`).
   Then fill in `.env` on the VPS and restart the service.
3. **India payout support still needs confirming at signup** — the
   docs say which payment rails a seller gets depends on where the
   business is established; payouts settle to Stripe, so confirm an
   India-based seller can receive payouts before promising delivery
   dates to anyone.
4. **Wire the real signing secret + pay URL** into the VPS `.env`
   (never into the repo) and run a live end-to-end test through the
   ZeroClick pay URL — including one real allowance check and one
   `zc-usage` settlement — before listing the service publicly.
5. **Optional, later**: Gmail sending of the draft (needs Gmail OAuth
   credentials), HubSpot upsert instead of SQLite, a price per lead,
   and a free Pollinations API key (see above).

## What could not be verified from the docs

- **Official signing test vector**: the signature-spec page names a
  worked vector (`identified_buyer`, `signing-vectors.json` in the
  SDKs) but the actual secret/request/body/expected-`v1` values did
  not render in the fetched page, so the verifier could not be
  checked against ZeroClick's own vector. It was instead verified
  against an independently implemented signer in `tests/run_tests.py`
  (canonical string built separately from the verifier) plus
  tamper/stale/duplicate-kid/wrong-secret cases — see `TESTS.md`.
- **Async usage-report / allowance-check field names**: the docs
  pages describe the shapes in prose but their code blocks did not
  render. The exact wire shapes used here were confirmed against the
  official Python seller SDK source (`zeroclick-sellers` 0.7.0, read
  as plain text, not run or copied): check payload
  `{"zcRequestId", "serviceSlug", "usage": [{"meterSlug",
  "quantity"}]}`, report payload `{"zcAgentId", "idempotencyKey",
  "serviceSlug", "meterSlug", "quantity", "occurredAt"?}`, report
  success `{"recorded": true, "duplicate": bool, "usageEvent": {}}`.
  The live allowance check and live usage report have not been
  exercised against the real API yet (no ZeroClick account exists) —
  item 4 under "What remains".
- **402 body shape**: implemented from the SDK's `payment_required`
  builder (`{"error": "payment_required", "serviceSlug", "usage":
  [...]}`); not yet observed from the real API.

## Files

| File | What it is |
| --- | --- |
| `app.py` | HTTP server + request pipeline |
| `config.py` | Environment configuration |
| `zc_guard.py` | `zc-signature` verification (+ signing helper for tests) |
| `zc_client.py` | Allowance check + usage report + `zc-usage` header builder |
| `leads.py` | Lead validation/normalisation + SQLite store |
| `ai_draft.py` | Pollinations draft + template fallback |
| `tests/run_tests.py` | End-to-end test suite (20 cases, real servers) |
| `lead-capture-api.service` | systemd unit for the VPS |
| `DEPLOY.md` | Copy-paste VPS deploy steps |
| `TESTS.md` | Test evidence |
| `.env.example` / `.gitignore` / `requirements.txt` | Config template / ignores / no deps |

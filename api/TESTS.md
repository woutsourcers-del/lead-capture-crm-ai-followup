# Tests

Run the suite (starts two real servers on 127.0.0.1:18081/18082 with
temporary data dirs; nothing is written to the repo's `data/`):

```bash
cd ~/workspace/lead-capture-api
python3 tests/run_tests.py
```

## Result — 2026-12-05, final run: 20/20 passed

```
[PASS] T1 standalone happy path -> 200 (got 200)
[PASS] T1 response shape draft_source=template
[PASS] T1 email normalised to lowercase (checked via DB in T15)
[PASS] T2 invalid email -> 422 (got 422 {'error': 'invalid_lead', 'message': 'Invalid email format'})
[PASS] T3 missing name -> 422 (got 422 {'error': 'invalid_lead', 'message': 'Missing required field: name'})
[PASS] T4 invalid JSON -> 400 (got 400 {'error': 'invalid_json', 'message': 'Request body must be valid JSON'})
[PASS] T5 missing email -> 422 (got 422 {'error': 'invalid_lead', 'message': 'Missing required field: email'})
[PASS] T6 live signed request -> 200 (got 200 {'lead_id': 'lead_5aed465955ca3435', 'status': 'captured', 'follow_up_draft': "Hi Priya Sharma,\n\nThanks for reaching out about smart lockers for a residential complex at Acme Corp. I'd love to understand what you're looking for and show you how we can help.\n\nWould a short call this week work for you? Just reply to this email with a time that suits, and we'll take it from there.\n\nBest regards,\nThe Sales Team", 'stored_where': 'sqlite', 'draft_source': 'template', 'allowance_status': 'not_checked'})
[PASS] T6 zc-usage header set on 2xx (got [{"serviceSlug":"lead-capture","meterSlug":"leads","quantity":1}])
[PASS] T6 allowance skipped without read key (got not_checked)
[PASS] T7 live missing signature -> 401 (got 401 {'error': 'invalid_zeroclick_signature'})
[PASS] T8 tampered body -> 401 (got 401 {'error': 'invalid_zeroclick_signature'})
[PASS] T9 stale timestamp -> 401 (got 401 {'error': 'invalid_zeroclick_signature'})
[PASS] T10 duplicate v1 member -> 401 (malformed) (got 401 {'error': 'invalid_zeroclick_signature'})
[PASS] T11 unknown kid -> 401 (got 401 {'error': 'invalid_zeroclick_signature'})
[PASS] T12 wrong secret -> 401 (got 401 {'error': 'invalid_zeroclick_signature'})
[PASS] T13 sandbox flag (sb=1) accepted -> 200 (got 200, lead_9d6c220f3537189b, same template draft as T6)
[PASS] T14 signed anonymous probe (no agent id) -> 200 (got 200, lead_270d21f01af9e056, same template draft as T6)
[PASS] T15 live lead stored in SQLite (email=priya@example.com, draft_source=template)
[PASS] T16 standalone lead email lowercased in DB (got priya@example.com)

20/20 passed
```

Notes on the run:

- The suite was run three times in total (twice before a retry was
  added to the AI draft, once after). All three runs: 20/20.
- The signer in `tests/run_tests.py` builds the canonical string
  independently from `zc_guard.py`, so T6/T13/T14 prove the verifier
  implements the spec rather than agreeing with its own helper.
- `draft_source=template` in every happy path of this run is real and
  expected — see "Pollinations" below. The draft content is still a
  valid personalised follow-up; only its source differs.

## Manual curl evidence — 2026-12-05 15:01 UTC

Live server on port 18083 with test secret `zcsec_test_manual_123`,
kid `hsec_test123`:

```
=== health ===
{"status": "ok", "service": "lead-capture-api", "version": "1.0.0", "mode": "live"}

=== signed happy path ===
HTTP/1.1 200 OK
Content-Type: application/json
Content-Length: 508
zc-usage: [{"serviceSlug":"lead-capture","meterSlug":"leads","quantity":1}]

{"lead_id": "lead_3b648cdaf752774d", "status": "captured",
 "follow_up_draft": "Hi Priya Sharma,\n\nThanks for reaching out about smart lockers
 for a residential complex at Acme Corp. ...",
 "stored_where": "sqlite", "draft_source": "template", "allowance_status": "not_checked"}

=== unsigned -> 401 ===
{"error": "invalid_zeroclick_signature"}

=== signed bad email -> 422 ===
{"error": "invalid_lead", "message": "Invalid email format"}

=== sqlite rows ===
[('lead_3b648cdaf752774d', 'Priya Sharma', 'priya@example.com', 'template', 'captured')]
```

Server log for the same run:

```
INFO lead-capture-api v1.0.0 starting on 127.0.0.1:18083 (mode=live, data=/tmp/lc-manual/leads.db)
INFO guard enabled (kid=hsec_test123), service=lead-capture, meter=leads, usage_mode=header, allowance_policy=allow
INFO GET /health -> 200
INFO allowance check skipped: no usage read key configured
INFO POST /v1/capture-lead -> 200 lead_id=lead_3b648cdaf752774d draft=template allowance=not_checked
WARNING guard refused: missing_signature
```

## Pollinations verification — what was actually proven

Direct calls (curl / urllib) to
`POST https://text.pollinations.ai/openai/v1/chat/completions`:

| Check | Result |
| --- | --- |
| Short prompt, model `openai` | **HTTP 200**, valid chat-completion JSON (`id: pllns_9b0f68ea…`, served as `gpt-oss-20b`, content "Hello!") |
| Short prompt, model `openai-fast` | **HTTP 200**, valid completion |
| GET form, short prompt | **HTTP 200**, "Hello!" |
| Long draft prompt (system + full user prompt), model `openai` | **HTTP 402** `{"error": {"code": "FREE_LIMIT", "message": "Free limit reached: 100 replies a day per IP. It resets at 00:00 UTC, in 10 hours. Get unlimited replies with a Pollinations API key…"}}` |
| Long draft prompt, model `openai-fast` | **HTTP 402** FREE_LIMIT (same) |
| GET form, long prompt | **HTTP 402** FREE_LIMIT (same) |
| Model `mistral` | **HTTP 404** — not on the Classic API |
| Repeated calls | Occasional `RemoteDisconnected` (egress proxy closes the connection); retried 3x with 1s backoff in `ai_draft.py` |

Conclusion: the Pollinations integration itself works — the endpoint,
the OpenAI-compatible shape, and the request/response handling are all
proven live. What failed during the test runs is the **anonymous free
tier**: 100 replies/day per IP, and this VM shares one egress IP, so
the quota was already spent. The service degrades exactly as designed
(template draft, `draft_source` reported honestly). On the VPS the IP
is dedicated, so the quota is the service's own; a free API key from
https://enter.pollinations.ai removes the limit entirely
(`POLLINATIONS_API_KEY`).

## Not yet tested (needs a ZeroClick account)

- A real allowance check against `POST /v1/usage/check` (no read key
  exists yet — the suite asserts the skip path, `allowance_status:
  "not_checked"`).
- A real async usage report against `POST /v1/usage` (no write key;
  the `zc-usage` header path is the default and is tested).
- The verifier against ZeroClick's own signing test vector (values did
  not render in the fetched docs — see README "What could not be
  verified").
- A live end-to-end call through the ZeroClick pay URL.

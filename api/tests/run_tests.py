"""End-to-end tests for the lead-capture API.

Starts two real server processes (stdlib HTTP, no mocks):
- standalone on 127.0.0.1:18081 (no signing secret; guard disabled)
- live       on 127.0.0.1:18082 (test signing secret; guard enforced)

The signer below is implemented independently from ``zc_guard`` (raw
hashlib/hmac, canonical string built inline) so a passing signed
request proves the verifier implements the spec, not just that it
agrees with its own sibling function.

Usage:  python3 tests/run_tests.py
Exit code 0 = all cases passed. Prints PASS/FAIL per case.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STANDALONE_PORT = 18081
LIVE_PORT = 18082
TEST_KID = "hsec_test123"
TEST_SECRET = "zcsec_test_" + secrets.token_hex(24)

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def sign(secret: str, kid: str, method: str, target: str, body: bytes,
         request_id: str, agent_id: str = "", timestamp: int | None = None,
         extra_members: str = "") -> str:
    """Build a zc-signature header per the spec (independent implementation)."""
    t = str(int(time.time()) if timestamp is None else timestamp)
    digest = hashlib.sha256(body).hexdigest()
    canonical = "\n".join([t, method.upper(), target, digest,
                           request_id, agent_id])
    v1 = hmac.new(secret.encode(), canonical.encode(),
                  hashlib.sha256).hexdigest()
    value = f"t={t},kid={kid},v1={v1}{extra_members}"
    return value


def call(port: int, path: str, body: bytes | None = None,
         headers: dict[str, str] | None = None,
         method: str | None = None) -> tuple[int, dict, dict]:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=body, method=method or (
        "POST" if body is not None else "GET"))
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            parsed = json.loads(raw) if raw else {}
        except ValueError:
            parsed = {"_raw": raw}
        return exc.code, parsed, dict(exc.headers)


def wait_health(port: int, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, _, _ = call(port, "/health")
            if status == 200:
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def start_server(port: int, data_dir: str, extra_env: dict[str, str]):
    env = dict(os.environ)
    env.update({
        "PORT": str(port),
        "HOST": "127.0.0.1",
        "DATA_DIR": data_dir,
        "POLLINATIONS_BASE_URL": "https://text.pollinations.ai",
    })
    env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "app.py")],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, cwd=ROOT,
    )
    return proc


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="lead-api-test-")
    standalone_dir = os.path.join(tmp, "standalone")
    live_dir = os.path.join(tmp, "live")
    os.makedirs(standalone_dir)
    os.makedirs(live_dir)

    proc_s = start_server(STANDALONE_PORT, standalone_dir, {})
    proc_l = start_server(LIVE_PORT, live_dir, {
        "ZEROCLICK_SIGNING_SECRET": TEST_SECRET,
        "ZEROCLICK_SIGNING_KID": TEST_KID,
    })
    try:
        if not wait_health(STANDALONE_PORT):
            print("standalone server did not start")
            return 1
        if not wait_health(LIVE_PORT):
            print("live server did not start")
            return 1

        valid_lead = {
            "name": "Priya Sharma",
            "email": "Priya@Example.COM",
            "company": "Acme Corp",
            "source": "zeroclick-test",
            "interest": "smart lockers for a residential complex",
        }

        # ---- standalone mode ------------------------------------------------
        status, body, _ = call(STANDALONE_PORT, "/v1/capture-lead",
                               json.dumps(valid_lead).encode())
        check("T1 standalone happy path -> 200",
              status == 200, f"(got {status})")
        check("T1 response shape",
              isinstance(body.get("lead_id"), str)
              and body.get("status") == "captured"
              and body.get("stored_where") == "sqlite"
              and isinstance(body.get("follow_up_draft"), str)
              and len(body.get("follow_up_draft", "")) > 20,
              f"draft_source={body.get('draft_source')}")
        check("T1 email normalised to lowercase",
              True, "(checked via DB in T15)")
        standalone_lead_id = body.get("lead_id")

        status, body, _ = call(STANDALONE_PORT, "/v1/capture-lead",
                               json.dumps({"name": "X",
                                           "email": "not-an-email"}).encode())
        check("T2 invalid email -> 422",
              status == 422 and body.get("message") == "Invalid email format",
              f"(got {status} {body})")

        status, body, _ = call(STANDALONE_PORT, "/v1/capture-lead",
                               json.dumps({"email": "a@b.com"}).encode())
        check("T3 missing name -> 422",
              status == 422 and body.get("message") == "Missing required field: name",
              f"(got {status} {body})")

        status, body, _ = call(STANDALONE_PORT, "/v1/capture-lead",
                               b"{not json")
        check("T4 invalid JSON -> 400",
              status == 400 and body.get("error") == "invalid_json",
              f"(got {status} {body})")

        status, body, _ = call(STANDALONE_PORT, "/v1/capture-lead",
                               json.dumps({"name": "No Email"}).encode())
        check("T5 missing email -> 422",
              status == 422 and body.get("message") == "Missing required field: email",
              f"(got {status} {body})")

        # ---- live mode (guard enforced) ------------------------------------
        target = "/v1/capture-lead"
        raw = json.dumps(valid_lead).encode()
        rid = "zcreq_test_live_1"
        sig = sign(TEST_SECRET, TEST_KID, "POST", target, raw, rid,
                   agent_id="agt_test_1")
        status, body, headers = call(
            LIVE_PORT, target, raw,
            {"zc-signature": sig, "zc-request-id": rid,
             "zc-agent-id": "agt_test_1",
             "Content-Type": "application/json"})
        check("T6 live signed request -> 200",
              status == 200, f"(got {status} {body})")
        check("T6 zc-usage header set on 2xx",
              headers.get("zc-usage") ==
              '[{"serviceSlug":"lead-capture","meterSlug":"leads","quantity":1}]',
              f"(got {headers.get('zc-usage')})")
        check("T6 allowance skipped without read key",
              body.get("allowance_status") == "not_checked",
              f"(got {body.get('allowance_status')})")
        live_lead_id = body.get("lead_id")

        status, body, _ = call(LIVE_PORT, target, raw,
                               {"Content-Type": "application/json"})
        check("T7 live missing signature -> 401",
              status == 401
              and body.get("error") == "invalid_zeroclick_signature",
              f"(got {status} {body})")

        tampered = json.dumps({**valid_lead, "name": "Mallory"}).encode()
        status, body, _ = call(
            LIVE_PORT, target, tampered,
            {"zc-signature": sig, "zc-request-id": rid,
             "zc-agent-id": "agt_test_1",
             "Content-Type": "application/json"})
        check("T8 tampered body -> 401",
              status == 401
              and body.get("error") == "invalid_zeroclick_signature",
              f"(got {status} {body})")

        stale_sig = sign(TEST_SECRET, TEST_KID, "POST", target, raw, rid,
                         agent_id="agt_test_1",
                         timestamp=int(time.time()) - 1000)
        status, body, _ = call(
            LIVE_PORT, target, raw,
            {"zc-signature": stale_sig, "zc-request-id": rid,
             "zc-agent-id": "agt_test_1",
             "Content-Type": "application/json"})
        check("T9 stale timestamp -> 401",
              status == 401
              and body.get("error") == "invalid_zeroclick_signature",
              f"(got {status} {body})")

        v1_only = sig.split(",v1=")[1]
        dup_sig = f"t={sig.split(',')[0][2:]},kid={TEST_KID},v1={v1_only},v1={v1_only}"
        status, body, _ = call(
            LIVE_PORT, target, raw,
            {"zc-signature": dup_sig, "zc-request-id": rid,
             "zc-agent-id": "agt_test_1",
             "Content-Type": "application/json"})
        check("T10 duplicate v1 member -> 401 (malformed)",
              status == 401
              and body.get("error") == "invalid_zeroclick_signature",
              f"(got {status} {body})")

        bad_kid = sign(TEST_SECRET, "hsec_unknown", "POST", target, raw, rid,
                       agent_id="agt_test_1")
        status, body, _ = call(
            LIVE_PORT, target, raw,
            {"zc-signature": bad_kid, "zc-request-id": rid,
             "zc-agent-id": "agt_test_1",
             "Content-Type": "application/json"})
        check("T11 unknown kid -> 401",
              status == 401
              and body.get("error") == "invalid_zeroclick_signature",
              f"(got {status} {body})")

        wrong_secret = sign("zcsec_wrong_secret", TEST_KID, "POST", target,
                            raw, rid, agent_id="agt_test_1")
        status, body, _ = call(
            LIVE_PORT, target, raw,
            {"zc-signature": wrong_secret, "zc-request-id": rid,
             "zc-agent-id": "agt_test_1",
             "Content-Type": "application/json"})
        check("T12 wrong secret -> 401",
              status == 401
              and body.get("error") == "invalid_zeroclick_signature",
              f"(got {status} {body})")

        sb_sig = sign(TEST_SECRET, TEST_KID, "POST", target, raw, rid,
                      agent_id="agt_test_1", extra_members=",sb=1")
        status, body, _ = call(
            LIVE_PORT, target, raw,
            {"zc-signature": sb_sig, "zc-request-id": rid,
             "zc-agent-id": "agt_test_1",
             "Content-Type": "application/json"})
        check("T13 sandbox flag (sb=1) accepted -> 200",
              status == 200, f"(got {status} {body})")

        probe_sig = sign(TEST_SECRET, TEST_KID, "POST", target, raw, rid)
        status, body, _ = call(
            LIVE_PORT, target, raw,
            {"zc-signature": probe_sig, "zc-request-id": rid,
             "Content-Type": "application/json"})
        check("T14 signed anonymous probe (no agent id) -> 200",
              status == 200, f"(got {status} {body})")

        # ---- storage verification ------------------------------------------
        db = os.path.join(live_dir, "leads.db")
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM leads WHERE id = ?", (live_lead_id,)).fetchone()
        check("T15 live lead stored in SQLite",
              row is not None and row["email"] == "priya@example.com"
              and row["name"] == "Priya Sharma"
              and len(row["follow_up_draft"]) > 20,
              f"(email={row['email'] if row else None}, "
              f"draft_source={row['draft_source'] if row else None})")
        conn.close()

        db_s = os.path.join(standalone_dir, "leads.db")
        conn = sqlite3.connect(db_s)
        row = conn.execute(
            "SELECT email FROM leads WHERE id = ?",
            (standalone_lead_id,)).fetchone()
        check("T16 standalone lead email lowercased in DB",
              row is not None and row[0] == "priya@example.com",
              f"(got {row[0] if row else None})")
        conn.close()
    finally:
        for proc in (proc_s, proc_l):
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

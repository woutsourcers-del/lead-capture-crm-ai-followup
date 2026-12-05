"""Configuration for the lead-capture API.

Every setting comes from the environment. No secrets are hardcoded
anywhere in this repo. Copy `.env.example` to `.env` and fill in the
values you get from the ZeroClick dashboard (after seller signup).
"""

from __future__ import annotations

import json
import os


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


# --- server -----------------------------------------------------------------
PORT = _env_int("PORT", 8080)
HOST = _env("HOST", "127.0.0.1")
DATA_DIR = _env("DATA_DIR", "data")

# --- AI draft ---------------------------------------------------------------
# Pollinations free text API (OpenAI-compatible).
# Anonymous (no key): 100 replies/day per IP. This VM shares an egress
# IP, so the anonymous quota can already be used up; the VPS has its own
# IP, so its quota is the service's own. A free API key from
# https://enter.pollinations.ai (GitHub sign-in, no card) removes the
# limit — set POLLINATIONS_API_KEY when you have one.
POLLINATIONS_BASE_URL = _env(
    "POLLINATIONS_BASE_URL", "https://text.pollinations.ai"
)
POLLINATIONS_MODEL = _env("POLLINATIONS_MODEL", "openai")
POLLINATIONS_API_KEY = _env("POLLINATIONS_API_KEY")
POLLINATIONS_TIMEOUT = _env_float("POLLINATIONS_TIMEOUT", 60.0)

# --- ZeroClick --------------------------------------------------------------
# Base URL for the ZeroClick usage API (allowance check + usage reports).
# Default is the public API host from the ZeroClick docs.
ZEROCLICK_USAGE_URL = _env(
    "ZEROCLICK_USAGE_URL", "https://api.zeroclick.io"
).rstrip("/")

# Signing secret(s) for verifying the zc-signature header.
# Single-secret form: ZEROCLICK_SIGNING_SECRET + ZEROCLICK_SIGNING_KID.
# Rotation form: ZEROCLICK_SIGNING_SECRETS as a JSON map {"hsec_...": "zcsec_..."}.
# When no signing secret is configured, the service runs in standalone mode:
# the guard, allowance check and usage reporting are all skipped (with a
# log line) so the API can be tested without a ZeroClick account.
ZEROCLICK_SIGNING_SECRET = _env("ZEROCLICK_SIGNING_SECRET")
ZEROCLICK_SIGNING_KID = _env("ZEROCLICK_SIGNING_KID", "hsec_test")
ZEROCLICK_SIGNING_SECRETS = _env("ZEROCLICK_SIGNING_SECRETS")

# Usage API keys (from the ZeroClick dashboard, Implementation tab).
# A single both-scopes key can be given as ZEROCLICK_API_KEY and backfills
# both; otherwise use the split read/write keys.
ZEROCLICK_API_KEY = _env("ZEROCLICK_API_KEY")
ZEROCLICK_USAGE_READ_KEY = _env("ZEROCLICK_USAGE_READ_KEY") or ZEROCLICK_API_KEY
ZEROCLICK_USAGE_WRITE_KEY = _env("ZEROCLICK_USAGE_WRITE_KEY") or ZEROCLICK_API_KEY

# Service and meter slugs as configured in the ZeroClick seller dashboard.
ZEROCLICK_SERVICE_SLUG = _env("ZEROCLICK_SERVICE_SLUG", "lead-capture")
ZEROCLICK_METER_SLUG = _env("ZEROCLICK_METER_SLUG", "leads")

# Allowance outage policy: "allow" (default, serve anyway), "deny" (503).
ZEROCLICK_ALLOWANCE_POLICY = _env("ZEROCLICK_ALLOWANCE_POLICY", "allow").lower()
if ZEROCLICK_ALLOWANCE_POLICY not in ("allow", "deny"):
    ZEROCLICK_ALLOWANCE_POLICY = "allow"

# Usage settlement: "header" (default, zc-usage response header),
# "async" (POST /v1/usage after the response), "off" (no settlement).
ZEROCLICK_USAGE_MODE = _env("ZEROCLICK_USAGE_MODE", "header").lower()
if ZEROCLICK_USAGE_MODE not in ("header", "async", "off"):
    ZEROCLICK_USAGE_MODE = "header"

ZEROCLICK_CHECK_TIMEOUT = _env_float("ZEROCLICK_CHECK_TIMEOUT", 1.5)
ZEROCLICK_TOLERANCE_SECONDS = _env_int("ZEROCLICK_TOLERANCE_SECONDS", 300)


def signing_secrets() -> dict[str, str]:
    """Return the configured kid -> secret map (empty in standalone mode)."""
    if ZEROCLICK_SIGNING_SECRETS:
        try:
            parsed = json.loads(ZEROCLICK_SIGNING_SECRETS)
            if isinstance(parsed, dict) and parsed:
                return {str(k): str(v) for k, v in parsed.items()}
        except (ValueError, TypeError):
            pass
    if ZEROCLICK_SIGNING_SECRET:
        return {ZEROCLICK_SIGNING_KID: ZEROCLICK_SIGNING_SECRET}
    return {}


LIVE_MODE = bool(signing_secrets())

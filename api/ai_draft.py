"""AI follow-up draft generation.

Primary: the Pollinations free text API (OpenAI-compatible, no key).
``POST {base}/openai/v1/chat/completions`` with model ``openai``.
Verified live 2026-12-05: HTTP 200, returns a normal chat-completion
JSON (served as gpt-oss-20b). It can be slow (~10s) and occasionally
fails on the first attempt, so the timeout is generous and any failure
falls back to a clearly-labelled template draft.

The prompts mirror the n8n workflow's AI agent node (system message +
user prompt), adapted to the API's lead fields (company / interest).
No email is sent anywhere in v1; the draft is returned in the response
and stored alongside the lead.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

SYSTEM_MESSAGE = (
    "You are a helpful B2B sales assistant. Write warm, concise "
    "follow-up messages. Never invent prices, dates, discounts or "
    "commitments."
)


def _prompt_for(lead: dict) -> str:
    who = lead["name"]
    context = lead["company"] or lead["interest"] or "your business"
    detail = f"who works at {lead['company']}" if lead["company"] else ""
    interest = lead["interest"] or f"what we can do for {context}"
    phone = lead["phone"] or "not provided"
    return (
        f"Write a short, friendly, personalised follow-up message for "
        f"{who} {detail}, who is interested in {interest}. "
        f"Their email is {lead['email']} and phone is {phone}. "
        f"Keep it under 120 words, mention their interest by name, "
        f"suggest one clear next step, and sign off as the sales team. "
        f"Do not invent prices, dates or promises."
    )


def _template_draft(lead: dict) -> str:
    interest = lead["interest"] or (f"working with {lead['company']}" if lead["company"] else "your enquiry")
    company = f" at {lead['company']}" if lead["company"] else ""
    return (
        f"Hi {lead['name']},\n\n"
        f"Thanks for reaching out about {interest}{company}. "
        f"I'd love to understand what you're looking for and show you "
        f"how we can help.\n\n"
        f"Would a short call this week work for you? Just reply to this "
        f"email with a time that suits, and we'll take it from there.\n\n"
        f"Best regards,\nThe Sales Team"
    )


def draft_follow_up(
    lead: dict, *, base_url: str, model: str = "openai", timeout: float = 60.0,
    retries: int = 3, api_key: str = "",
) -> tuple[str, str]:
    """Draft a follow-up message for a lead.

    Returns ``(draft, source)`` where source is ``"pollinations"`` or
    ``"template"`` (fallback). The Pollinations endpoint occasionally
    drops a connection (the egress proxy / upstream closes it without a
    response), so transient failures are retried up to ``retries`` times
    with a 1s backoff before falling back to the template. When
    ``api_key`` is set it is sent as ``Authorization: Bearer``; without
    it the anonymous free tier applies (100 replies/day per IP).
    """
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_MESSAGE},
            {"role": "user", "content": _prompt_for(lead)},
        ],
    }
    url = base_url.rstrip("/") + "/openai/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "lead-capture-api/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    for attempt in range(1, retries + 1):
        try:
            request = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers=headers,
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"].strip()
            if content:
                return content, "pollinations"
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
                OSError, ValueError, KeyError, IndexError) as exc:
            # ConnectionResetError / RemoteDisconnected surface as
            # URLError/OSError subclasses; a 4xx is not transient, but
            # retrying it once is harmless and keeps the code simple.
            if attempt < retries:
                time.sleep(1.0)
                continue
            return _template_draft(lead), "template"
    return _template_draft(lead), "template"

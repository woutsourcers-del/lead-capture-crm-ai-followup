# Lead Capture → CRM → AI Follow-up (n8n)

An n8n demo workflow that captures a lead from a webhook, validates and
normalises it, saves it to a CRM (HubSpot — with a Google Sheets fallback),
drafts a personalised follow-up with an AI agent, emails that follow-up,
and logs everything to Google Sheets.

> **No real credentials are included.** Every credential reference in
> `lead-capture-crm-ai-followup.json` is an obvious placeholder
> (`YOUR_*`). You must create your own credentials in n8n — see
> [Configure credentials](#configure-credentials).

## What it does

1. Receives a lead via webhook — `name`, `phone`, `email`, `interest`.
2. Validates and normalises the lead (trims strings, lowercases the
   email, rejects missing/invalid fields).
3. Saves the lead to HubSpot if it is configured; otherwise logs it to a
   Google Sheet (the fallback branch).
4. Drafts a short, personalised follow-up message with an AI agent
   (OpenAI) based on the lead's interest.
5. Emails that follow-up to the lead.
6. Logs the lead, the AI draft and the send status to Google Sheets.
7. Any workflow error is caught by the Error Trigger and logged to a
   Google Sheet.

## Architecture

```mermaid
flowchart TD
    A[Lead Capture Webhook] --> B[Validate & Normalize Lead]
    B --> C{HubSpot Configured?}
    C -->|Yes| D[Create/Update Contact in HubSpot]
    C -->|No| E[Fallback: Log Lead to Google Sheets]
    D --> F[Draft Personalized Follow-up - AI Agent]
    E --> F
    F --> G[Send Follow-up Email - Gmail]
    G --> H[Log Lead & Follow-up to Google Sheets]
    I[Error Trigger] --> J[Log Error to Google Sheets]
```

## Prerequisites

- [n8n](https://n8n.io/) — self-hosted or n8n Cloud (workflow JSON
  imports into either).
- A HubSpot account **OR** a Google Sheet — HubSpot is optional. If you
  don't configure HubSpot, the workflow uses the Google Sheets fallback.
- An OpenAI API key (for the AI agent / chat model).
- A Gmail account (for sending the follow-up), or swap the Gmail node
  for SMTP — see [Customising](#customising).
- A Google Sheet with two tabs: `Leads` and `Errors`
  (create them first; the Sheets nodes append rows to them).

## How to import it into n8n

1. In n8n, go to **Workflows**.
2. Click **⋯ → Import from file** (or **Import**).
3. Select `lead-capture-crm-ai-followup.json`.
4. The workflow opens inactive (`active: false`). Review the nodes,
   configure the credentials below, then toggle it **Active** — or run
   it manually first with **Execute workflow** and a test payload.

Test payload (POST to the webhook URL n8n shows on the Webhook node):

```json
{
  "name": "Priya Sharma",
  "phone": "+91 98765 43210",
  "email": "priya@example.com",
  "interest": "smart lockers for a residential complex"
}
```

## Configure credentials

Create each credential in n8n (**Credentials → New**) and select it on
the matching node. The placeholders in the JSON file are:

| Placeholder in the file | Node(s) | Replace with |
| --- | --- | --- |
| `YOUR_HUBSPOT_CREDENTIAL_ID` / "HubSpot (placeholder — add your own)" | Create/Update Contact in HubSpot | Your HubSpot API credential |
| `YOUR_GOOGLE_SHEETS_CREDENTIAL_ID` / "Google Sheets (placeholder — add your own)" | Fallback: Log Lead to Google Sheets; Log Lead & Follow-up to Google Sheets; Log Error to Google Sheets | Your Google Sheets OAuth2 credential |
| `YOUR_OPENAI_CREDENTIAL_ID` / "OpenAI (placeholder — add your own)" | OpenAI Chat Model (placeholder) | Your OpenAI API credential |
| `YOUR_GMAIL_CREDENTIAL_ID` / "Gmail (placeholder — add your own)" | Send Follow-up Email | Your Gmail OAuth2 credential |
| `YOUR_GOOGLE_SHEET_ID` | All three Google Sheets nodes | The ID / URL of your Google Sheet (the `Leads` and `Errors` tabs) |
| `YOUR_WEBHOOK_ID` | Lead Capture Webhook | Leave it — n8n assigns a webhook ID on import |

Also: the **Validate & Normalize Lead** node sets
`hubspotConfigured: false` by default, so the workflow uses the Google
Sheets fallback until you configure HubSpot. Once HubSpot is set up,
change that value to `true` in the Code node (or set it from your
incoming payload / an environment variable).

## What each node does

| Node | Type | What it does |
| --- | --- | --- |
| Lead Capture Webhook | `n8n-nodes-base.webhook` | POST trigger; receives `name`, `phone`, `email`, `interest` at `/lead-capture`. |
| Validate & Normalize Lead | `n8n-nodes-base.code` | Trims strings, lowercases the email, checks required fields and email format; throws on invalid input. |
| HubSpot Configured? | `n8n-nodes-base.if` | True → HubSpot branch; False → Google Sheets fallback branch. |
| Create/Update Contact in HubSpot | `n8n-nodes-base.hubspot` | Upserts the contact in HubSpot by email. |
| Fallback: Log Lead to Google Sheets | `n8n-nodes-base.googleSheets` | Appends the lead to the `Leads` tab when HubSpot is not configured. |
| Draft Personalized Follow-up (AI Agent) | `@n8n/n8n-nodes-langchain.agent` | Drafts a short, personalised follow-up based on the lead's interest. |
| OpenAI Chat Model (placeholder) | `@n8n/n8n-nodes-langchain.lmChatOpenAi` | The language model behind the AI agent (`gpt-4o-mini`). |
| Send Follow-up Email | `n8n-nodes-base.gmail` | Emails the AI draft to the lead. |
| Log Lead & Follow-up to Google Sheets | `n8n-nodes-base.googleSheets` | Appends the lead, AI draft and send status to the `Leads` tab. |
| Error Trigger | `n8n-nodes-base.errorTrigger` | Starts the error branch when any node in the workflow fails. |
| Log Error to Google Sheets | `n8n-nodes-base.googleSheets` | Appends the workflow, node, error and timestamp to the `Errors` tab. |

## Customising

- **No HubSpot?** Leave `hubspotConfigured: false` — the Sheets
  fallback handles lead capture, and you can delete the HubSpot node.
- **No Gmail?** Replace the Gmail node with an SMTP node
  (`n8n-nodes-base.emailSend`) and your SMTP credentials.
- **Different model?** Change the model on the OpenAI Chat Model node
  (e.g. `gpt-4o`).
- **Different CRM?** Swap the HubSpot node for Pipedrive, Salesforce or
  another CRM node; the IF/fallback pattern stays the same.

## Security note

All credentials in this repo are placeholders. Never commit a real API
key, token or password. If you use a `.env` file locally for n8n, it is
ignored — see `.gitignore`.

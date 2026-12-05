# Deploy — lead-capture API to the Oracle VPS

Target: `always-free-vps` (Oracle Cloud, ap-mumbai-1), Ubuntu 24.04,
`/home/ubuntu/lead-capture-api`, systemd service
`lead-capture-api.service`. Same pattern as the AI trading bot deploy.

> **SSH from the build VM is blocked** (egress proxy). Every step
> below runs in Oracle Cloud Shell from the user's browser, with the
> user signed in to Oracle Cloud themselves — exactly like the
> trading-bot deploy on 2026-12-04.
>
> **There is no deploy script on purpose.** Nothing in this repo may
> delete `data/` — the SQLite lead log must survive redeploys. Copy
> changed files only, never wipe the directory.

## 1. Get the files onto the VPS

From the build VM, make a tarball (excluding runtime data):

```bash
cd ~/workspace/lead-capture-api
tar --exclude=data --exclude=__pycache__ -czf /tmp/lead-capture-api.tar.gz .
```

Upload it to the VPS the same way as the trading-bot update (remote
storage link, then download it inside Cloud Shell), or use
`scp` from the user's own machine. Then in Cloud Shell:

```bash
mkdir -p /home/ubuntu/lead-capture-api
tar -xzf lead-capture-api.tar.gz -C /home/ubuntu/lead-capture-api
cd /home/ubuntu/lead-capture-api
ls -la   # app.py, config.py, zc_guard.py, zc_client.py, leads.py,
         # ai_draft.py, tests/, .env.example, lead-capture-api.service
```

On later updates, extract the tarball over the same directory. The
extract never touches `data/` (it is excluded from the tarball), so
the lead log survives.

## 2. Create `.env` on the VPS (never in the repo)

```bash
cp .env.example .env
nano .env
```

Fill in, as a minimum:

```ini
PORT=8080
HOST=127.0.0.1
DATA_DIR=data
ZEROCLICK_SIGNING_SECRET=zcsec_...        # from ZeroClick dashboard
ZEROCLICK_SIGNING_KID=hsec_...            # shown next to the secret
ZEROCLICK_USAGE_READ_KEY=zc_...           # usage:read scope
ZEROCLICK_USAGE_WRITE_KEY=zc_...          # usage:write scope
ZEROCLICK_SERVICE_SLUG=lead-capture
ZEROCLICK_METER_SLUG=leads
# POLLINATIONS_API_KEY=...                # optional free key, see README
```

All of the ZeroClick values come from seller signup (dashboard at
dashboard.zeroclick.io, Implementation tab). Until they are set, the
service starts in **standalone mode** — guard disabled. Do not expose
standalone mode publicly.

## 3. Install the systemd service

```bash
sudo cp lead-capture-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable lead-capture-api
sudo systemctl start lead-capture-api
sudo systemctl status lead-capture-api --no-pager
```

Check the log:

```bash
journalctl -u lead-capture-api -n 50 --no-pager
# expect: "starting on 127.0.0.1:8080 (mode=live, ...)"
#         "guard enabled (kid=hsec_..., ...)"
```

Health check (from the VPS):

```bash
curl -s http://127.0.0.1:8080/health
# {"status": "ok", "service": "lead-capture-api", "version": "1.0.0", "mode": "live"}
```

## 4. Make it public (HTTPS)

The service binds `127.0.0.1` only. ZeroClick must reach it from the
internet, so put it behind one of these (pick one):

- **Caddy** (simplest): `caddy reverse-proxy --from
  api.yourdomain.com --to 127.0.0.1:8080` — automatic TLS.
- **nginx** with a Let's Encrypt certificate, proxying to
  `127.0.0.1:8080`.
- **Cloudflare Tunnel** (`cloudflared tunnel`) — no open ports, no
  certificate management.

Then set the public HTTPS URL as the service's upstream URL in the
ZeroClick dashboard, and run one signed test through the ZeroClick pay
URL (allowance check + `zc-usage` settlement) before announcing it.

## 5. Redeploys

```bash
# from the build VM: rebuild the tarball, upload, then in Cloud Shell:
tar -xzf lead-capture-api.tar.gz -C /home/ubuntu/lead-capture-api
sudo systemctl restart lead-capture-api
sudo systemctl status lead-capture-api --no-pager
```

Never `rm -rf` the directory, never delete `data/`. To back up the
lead log: `cp data/leads.db ~/leads-backup-$(date +%F).db`.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `mode=standalone` in the log | `ZEROCLICK_SIGNING_SECRET` empty/missing in `.env` |
| `401 invalid_zeroclick_signature` on every call | Wrong secret, or `ZEROCLICK_SIGNING_KID` does not match the dashboard kid character for character |
| `allowance_status: not_checked` | No usage read key configured (fine for testing, not for live) |
| `draft_source: template` on every lead | Pollinations anonymous quota used up (100/day/IP) — set `POLLINATIONS_API_KEY`, or wait for the 00:00 UTC reset |
| Service fails to start | Check `journalctl -u lead-capture-api`; usually a bad `.env` line or a port already in use |

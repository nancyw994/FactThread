# FactThread — running and deploying the check server

Status: **local, single-user tool.** Nothing here has been deployed anywhere. This guide covers the local
setup, the hardening switches added in Slice 14, data and retention, migrations, and what would still be
needed before exposing the server to other people.

## 1. Local setup

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env          # fill GROQ_API_KEY; keep paid/OpenRouter off
.venv/bin/python -u web/check_server.py --port 8124
# open http://127.0.0.1:8124/chat  (also /article, /check)
```

The server binds to **127.0.0.1 only**. Keys are read server-side from `.env` / the process environment and
never reach the browser, the SQLite store, exports or logs.

## 2. Hardening switches (Slice 14; `web/security.py`)

| Variable | Default | Effect |
|---|---|---|
| `FACTTHREAD_AUTH` | `off` | `token` turns on bearer-token auth and per-object ownership |
| `FACTTHREAD_AUTH_TOKENS_FILE` | — | required with `token`: JSON `{"<sha256(token)>": "<user id>"}`; only hashes are stored |
| `FACTTHREAD_RATE_LIMIT_PER_MIN` | `30` | token bucket per user (auth on) or client address (auth off) for requests that start work; `0` disables |
| `FACTTHREAD_ALLOWED_HOSTS` | — | extra `Host` names accepted (comma-separated), e.g. a reverse-proxy name; `127.0.0.1`, `localhost`, `[::1]` are always allowed |
| `FACTTHREAD_RETENTION_DAYS` | — | on start, delete history older than N days (see §4) |
| `FACTTHREAD_PAGE_CACHE_TTL_HOURS` | `24` (server only) | reuse a saved page copy for at most N hours, then read it again; `0`/`off` = never expire (offline replay); other tools default to never |
| `FACTTHREAD_RETRIEVAL_CONCURRENCY` / `FACTTHREAD_JUDGE_CONCURRENCY` | `3` / `1` | Slice 13 caps; keep judge at 1 on the Groq free tier |
| `FACTTHREAD_MODE` | `deep` | default mode for single-claim runs (`quick`, `deep`, `research`) |

Always on (no switch):

* **Host check** (421 for any other `Host`) — blocks DNS-rebinding pages from talking to the local server.
* **Same-origin check** on POST/DELETE (403 when `Origin`/`Referer` is another site or `null`).
* **JSON only**: a POST body must be `Content-Type: application/json` (415 otherwise), so a cross-site
  page cannot send a "simple" form request; uploads use `application/octet-stream` plus `X-Filename`.
* **IDs** in paths must match `[A-Za-z0-9_-]{1,80}` (404 otherwise).
* **Headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  COOP/CORP same-origin, a restrictive `Permissions-Policy`, and on HTML a CSP (`default-src 'self'`,
  `frame-ancestors 'none'`, `object-src 'none'`, `base-uri 'none'`; inline script/style are allowed because
  the pages are single files).
* **Errors**: an unexpected exception returns `500 {"error": "服务器内部错误…"}`, never a stack trace.
* **Logs**: one access line per request on stderr (`[access] METHOD /path STATUS ms user=…`, no query
  string, no body) and exception traces, both passed through `security.redact`, which removes
  `gsk_…`, `sk-…`, `csk-…`, `xai-…`, bearer tokens and `key=/token=/password=` values.
* **Fetching**: SSRF guard (`pipeline/safe_fetch.py`, architecture §5.1) now also runs curl with `-q`
  (no `~/.curlrc`), `--noproxy '*'` and an environment without proxy variables, so a configured proxy can
  no longer resolve names and bypass the pinned address.
* **Input limits** (unchanged from earlier slices): JSON body ≤ 100 kB, claim ≤ 4 000 chars, article
  ≤ 12 000 chars, uploads ≤ 10 MB / 50 pages / 40 MP in a sandboxed child process, ≤ 3 article claims per batch.

### Creating tokens

```bash
python3 - <<'PY'
import hashlib, json, secrets
token = secrets.token_urlsafe(32)
print("give this to the user once:", token)
print(json.dumps({hashlib.sha256(token.encode()).hexdigest(): "alice"}))
PY
# put the JSON object into e.g. ~/.factthread/tokens.json (chmod 600), then
FACTTHREAD_AUTH=token FACTTHREAD_AUTH_TOKENS_FILE=~/.factthread/tokens.json .venv/bin/python -u web/check_server.py --port 8124
```

Clients send `Authorization: Bearer <token>` (or a `factthread_token` cookie). With auth on:
conversations, runs, articles and uploads belong to the user whose request created them
(`owners` table); another user's object answers **404**, not 403; the conversation list only shows
your own; a repeat claim, article or idempotency key is never reused across users. Objects created
before auth was turned on have no owner and are not reachable with auth on (turn auth off to see them).
The bundled pages do not have a login form yet: with auth on, use a browser extension or a reverse
proxy that injects the header, or the API directly.

## 3. Data

| Path (gitignored) | Contents |
|---|---|
| `data/web/factthread.db` | SQLite: conversations, messages, runs, events, feedback, owners |
| `data/web/jobs/`, `data/web/runs/` | per-run checkpoints and page caches |
| `data/web/articles/` | saved article extractions and checks |
| `data/web/uploads/` | extracted text of uploaded files (the binary is not kept) |
| `data/dev/url/cache/` | shared page cache, `model_cooldown.json` (provider retry deadlines) |

Backups: stop the server (or use `sqlite3 data/web/factthread.db ".backup out.db"`) and copy `data/web/`.

## 4. Retention and deletion

* Per object: `DELETE /api/conversations/{id}` and `DELETE /api/runs/{id}` remove rows, events,
  checkpoints, per-run caches and an upload no longer referenced (Slice 12).
* Bulk: `.venv/bin/python web/check_server.py --purge-older-than-days 30 --dry-run` reports, without
  `--dry-run` deletes, and exits. It removes conversations not updated, and stand-alone runs not created,
  within N days, plus older unreferenced article and upload files; running work is never removed. Run it
  while the server is stopped (a running server keeps its in-memory copy until restart), or set
  `FACTTHREAD_RETENTION_DAYS=N` so the server applies it at start.
* Page cache: `FACTTHREAD_PAGE_CACHE_TTL_HOURS` decides when a saved copy is read again (Slice 15). `.venv/bin/python web/check_server.py --purge-expired-pages --dry-run` reports, without `--dry-run` deletes, expired copies that no saved run or article uses (a copy a saved run read is kept so its citations can still be re-audited).
* Not covered: browser `localStorage`
  history on `/chat` is cleared from the browser.

## 5. Migrations

`web/store.py` keeps `PRAGMA user_version` (`SCHEMA_VERSION`). Changes so far are additive and run on
open with `CREATE TABLE IF NOT EXISTS`:

| Version | Change |
|---|---|
| 1 | Slice 12: conversations, messages, runs, events, feedback |
| 2 | Slice 14: `owners(kind, id, owner)` |

No column was renamed or dropped, so an older database opens unchanged. A future non-additive change
must ship a step keyed on `user_version` and a backup note here.

## 6. Accessibility check

`scripts/a11y_audit.mjs` runs axe-core 4.10.2 (WCAG 2.0/2.1 A and AA plus best-practice rules) in headless
Chrome against `/chat`, `/article` and `/check` in light and dark mode. Install the tools outside the repo
(see the script header), start a server on a scratch data directory, and run it. Result on 2026-11-28
(`data/dev/eval/20261128T035900Z/a11y/results.json`): **0 violations on all six page/scheme pairs** after
adding header/region landmarks to `/chat`; `color-contrast` is "incomplete" on 1–3 nodes per page (icon-only
glyphs and elements axe could not resolve the background for) and needs a manual check. Limits: only the
initial, empty state of each page was audited (no rendered claim cards, dialogs or error states); no screen
reader test was done.

## 7. Before exposing it beyond localhost (not done)

* TLS and a reverse proxy (e.g. Caddy or nginx) in front, passing the proxy's host in
  `FACTTHREAD_ALLOWED_HOSTS`; the server itself still binds 127.0.0.1.
* `FACTTHREAD_AUTH=token`, a login flow in the pages, token rotation, and an admin path for objects
  without an owner.
* A per-user model budget: the rate limit counts requests, not tokens, and all users share one free-tier
  provider quota and cooldown.
* Terms/robots handling for fetched pages, a privacy notice (claims and page text go to DuckDuckGo and the
  model provider), and log rotation.
* Retire the legacy `web/server.py` (its fetcher can fall back to `r.jina.ai`; architecture §5.2).

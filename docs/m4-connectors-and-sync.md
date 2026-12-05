# M4 — Broker connectors and the nightly sync

Status: **approved** 5 December 2026 (Zerodha + Groww, sync inside the server) and built in the M4 pull
request. This describes what shipped.

## Goal

Your holdings stay fresh without you doing anything most days. Every night hisaab fetches new
statements, reads any new CAS, asks your broker what you hold, fetches prices and revalues everything.
In the morning one card tells you what happened and what, if anything, needs you.

## What M4 delivers

1. **Broker connectors** that read your demat holdings straight from the broker, daily, instead of
   waiting for next month's CDSL/NSDL CAS.
2. **A nightly sync** that runs inside the server (no cron needed), catches up if the machine was
   asleep, and is also available as `hisaab sync` for people who prefer cron.
3. **Sync status** in the app: last run, next run, what each step did, and a "needs you" list
   (for example "Kite: log in to refresh").

## Brokers

| Broker | Cost to you | Can the nightly run do it alone? | In M4 |
|---|---|---|---|
| **Zerodha (Kite Connect Personal)** | Free (no market data, which we don't need) | **No.** Zerodha requires a browser login once a day; automating it breaks their terms. One tap on "Log in to Kite" gives a token valid until 6 AM the next morning, and hisaab syncs right after. | ✓ |
| **Groww (Trade API)** | ₹499/month + GST subscription | **Yes.** API key plus a TOTP seed; hisaab makes the daily token itself. | ✓ |
| Dhan | Free | Yes, but needs your **PIN and TOTP seed**, which is your full login | Later |
| Angel One (SmartAPI) | Free | Yes, but needs your **PIN and TOTP seed** | Later |
| Upstox | Free | Only with a static IP for its long-lived token, else daily login | Later |

Zerodha and Groww are the two largest brokers in India by active clients. Each broker is a small
client class behind one interface (`BrokerClient`), so adding Dhan or Angel One later is a single file
plus tests.

**Not connectors, on purpose**

- **Account Aggregator** (Setu, Finvu…) needs an RBI-licensed FIU. A self-hosted app can't be one.
- **EPFO, NPS, banks** have no personal APIs. Statements keep arriving through the postbox (M2), and
  M5 reads bank and card statements.
- **Equity trade history** isn't available historically through these APIs (Kite only returns today's
  trades). Capital gains (M8) will read the broker's tradebook export instead.

### What a broker sync writes

- Holdings for **today** on the broker's demat account (units from the broker), priced at the latest
  NSE/BSE close or AMFI NAV. If no market price exists yet, the broker's own last price is used and
  labelled "broker"; Groww gives no price, so its holdings wait for the price step.
- Kite also returns **Coin mutual funds**. They sit in the demat, so they belong to the demat account
  (the CDSL/NSDL CAS lists them there too). CAMS/KFintech statements only show folio units, so the same
  fund in a folio is a separate lot and both count. When a broker doesn't report funds (Groww's API has
  none; Kite with funds turned off), the demat's funds from its previous day are carried forward.
- **No double counting with your CAS.** Your monthly CDSL/NSDL CAS already makes a "Demat · ZERODHA…"
  account. The broker connection links to that same account, so a broker sync just adds a newer day to
  it. If exactly one demat account matches the broker's name, the link is made automatically;
  otherwise hisaab creates one and asks you to pick in Settings. A CAS arriving later for a
  broker-made account adopts it instead of creating a second one.
- The broker's client id is never stored, only a one-way hash, like account numbers today.

## Secrets

Everything secret lives in the existing encrypted store (Fernet, `HISAAB_SECRET_KEY`), never in config,
logs, errors or API responses. The API only says whether each one is set.

| Secret name | What |
|---|---|
| `broker.<id>.api_secret` | Kite app's API secret |
| `broker.<id>.api_key` | Groww API key |
| `broker.<id>.totp_seed` | Groww TOTP seed (hisaab computes codes itself, RFC 6238, no extra library) |
| `broker.<id>.access_token` | Today's session token and its expiry |

Safety rails:

- Broker HTTP goes through an **allowlist**: only the token endpoints and the read endpoints
  (holdings, MF holdings, profile). An order URL can't be called even by mistake.
- Errors are fixed text plus a status code, never the broker's reply, so a token can't leak into the
  UI or logs. The Kite callback's `request_token` is stripped from the access log.
- Settings says plainly: these credentials **can place trades**. hisaab only reads, but anyone with your
  database and `HISAAB_SECRET_KEY` gets that power. Revoke keys you stop using.
- The Kite login uses a single-use `state` tied to your session, so another site can't complete a login
  into your hisaab.

## The nightly sync

**Steps, in order.** A step that fails is recorded and the rest still run.

1. **Postbox**: every enabled mail, Drive and folder connection (M2).
2. **CAS**: read any new CAS into holdings (if `HISAAB_AUTO_IMPORT_CAS` is on).
3. **Brokers**: every enabled broker connection with a usable session.
4. **Prices**: AMFI NAVs and NSE/BSE closes (M3).
5. **Revalue**: today's value for every holdings account, so net worth and charts move.

**When it runs.** The server runs it at `HISAAB_SYNC_TIME` (default `02:30`, in `HISAAB_TIMEZONE`).
By then the day's bhavcopy and NAVs are out, and a Kite login from the previous day is still valid. If
the server was off or asleep at that time, it catches up a couple of minutes after it starts.
`HISAAB_SYNC_ENABLED=false` turns it off.

**Only one at a time.** A lease row in the database stops the server and a `hisaab sync` from cron
running together, even across machines sharing one Postgres or MySQL. A heartbeat renews it during
long steps; a run that loses it anyway stops at the next step. If the nightly run is turned away
because another sync holds the lease, the server retries every 15 minutes (up to 12 times) until a
whole run has happened. Only a whole run (every step, every connection) counts as the night's sync:
a Fetch now for one broker or `hisaab sync --only prices` doesn't. "Sync now" on the Postbox goes
through the same path.

**What you see.**

- Settings → **Sync**: last run with each step's result, next run, recent runs, Run now.
- Home → **Needs you**: a broker that needs a login, a key that stopped working, a link to choose, or a
  run where a step failed.
- Investments: "Synced at …".

Every run is a row in `sync_runs` (trigger, status, per-step results). The last 200 are kept.
hisaab sends no notifications outward: there's no cloud to send them from.

**Command line.** `hisaab sync` runs the same steps (`--only`, `--skip`, `--broker`, `--status`).
Exit code 0 when everything worked or only needs you, 1 when a step failed, 75 when another sync holds
the lease. `make ingest prices` keeps working.

## Schema (migration 0005)

- `broker_connections`: kind, name, linked `account_id`, non-secret config (Kite API key, include MF),
  enabled, hashed identity, session expiry, `needs` (login | secret | link | subscription), last
  run/ok/error/summary.
- `sync_runs`: trigger (schedule | catchup | manual | postbox | login | cli), status
  (running | ok | partial | failed | skipped), started/finished, owner, steps (JSON), summary.
- `locks`: name, owner, acquired/expires. Acquired by an atomic insert-or-take-over-if-expired that
  behaves the same on SQLite, Postgres and MySQL.
- `holdings.source` (`cas` | `broker`) so a value always says where it came from, and `broker` as a
  price source.

## API

- `GET /api/sync`, `GET /api/sync/runs`, `POST /api/sync/run`
- `GET /api/brokers/kinds`, `GET|POST /api/brokers`, `PATCH|DELETE /api/brokers/{id}`,
  `POST /api/brokers/{id}/run`
- `POST /api/brokers/{id}/kite/login` → the Zerodha login URL; `GET /api/brokers/kite/callback`
  (the redirect URL you register in your Kite app: `http://127.0.0.1:8000/api/brokers/kite/callback`,
  or `https://<your domain>/api/brokers/kite/callback` behind Caddy)

## Tests

All offline: fake broker HTTP, RFC 6238 test vectors for TOTP, the scheduler driven by an injected
clock, the lease raced from two threads, the migration on SQLite, Postgres and MySQL in CI, and a
leak test that makes fake brokers echo tokens and checks they appear nowhere (errors, run history, API,
logs).

## Acceptance

- [ ] Add a Kite connection, log in, and holdings for today appear on the existing demat account
      without doubling net worth.
- [ ] Add a Groww connection; the nightly run refreshes it with nobody touching anything.
- [ ] Stop the server over 02:30; on start it catches up once.
- [ ] `hisaab sync` while the server is syncing exits 75 and changes nothing.
- [ ] A broker that rejects its token shows up under Needs you with a link to fix it.
- [ ] No secret appears in any log line, error, run record or API response.

## Loose ends carried from M3

These need your real data, so they stay open and don't block M4:

- Run `hisaab cas-compat` on a real CAS and record the result in `docs/cas-compatibility.md`.
- Check a live price fetch (`hisaab prices`) against your own holdings.

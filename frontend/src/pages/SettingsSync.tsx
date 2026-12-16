import { type FormEvent, useEffect, useState } from "react";

import { type Broker, type BrokerKind, client, ok, type SyncRun } from "../api/client";
import { Chip, Drawer, ErrorBox, Field, Loading } from "../components/ui";
import { shortDate, todayISO } from "../format";
import { useAsync } from "../hooks";

type Msg = { text: string; tone: "acc" | "down" | "warn" } | null;
const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function when(iso: string | null | undefined): string {
  if (!iso) return "never";
  const d = new Date(iso);
  const time = d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false });
  return `${shortDate(todayISO(d))}, ${time}`;
}

const STEP_LABEL: Record<string, string> = {
  postbox: "Statements",
  cas: "CAS",
  statements: "Bank and card",
  categories: "Categories",
  recurring: "Recurring",
  brokers: "Brokers",
  prices: "Prices",
  revalue: "Values",
};
const STEP_TONE: Record<SyncRun["steps"][number]["status"], "acc" | "warn" | "down" | "plain"> = {
  ok: "acc",
  warn: "warn",
  needs_you: "warn",
  error: "down",
  skipped: "plain",
};
const RUN_LABEL: Record<SyncRun["status"], string> = {
  running: "Running",
  ok: "Synced",
  partial: "Partly synced",
  failed: "Failed",
  skipped: "Skipped",
};
const TRIGGER_LABEL: Record<string, string> = {
  schedule: "nightly",
  catchup: "catch-up",
  manual: "you",
  postbox: "postbox",
  login: "Kite login",
  cli: "command line",
};

/** Messages for the redirect back from Zerodha's login page. */
export function kiteReturnMessage(query: URLSearchParams): Msg {
  const r = query.get("kite");
  if (!r) return null;
  if (r === "ok") return { text: "Logged in to Kite. Fetching your holdings now.", tone: "acc" };
  const why: Record<string, string> = {
    state: "That Kite login had expired or didn’t start here. Press “Log in to Kite” again.",
    denied: "Kite login was cancelled.",
    logged_out: "Log in to hisaab first, then press “Log in to Kite” again.",
    secret: "Add the Kite app’s API secret, then log in again.",
    exchange: "Kite didn’t accept the login. Check the API key and secret, then try again.",
    other_account: "That was a different Zerodha account from the one this connection reads.",
  };
  return { text: why[query.get("reason") ?? ""] ?? "Kite login didn’t work. Try again.", tone: "down" };
}

/** The nightly sync: when it runs, what the last run did, and Run now. */
export function SyncCard() {
  const status = useAsync(() => ok(client.GET("/api/sync")), []);
  const runs = useAsync(() => ok(client.GET("/api/sync/runs", { params: { query: { limit: 8 } } })), []);
  const [msg, setMsg] = useState<Msg>(null);
  const running = status.data?.running ?? false;

  useEffect(() => {
    if (!running) return;
    const t = window.setInterval(() => {
      status.reload();
      runs.reload();
    }, 2000);
    return () => window.clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [running]);

  async function runNow() {
    setMsg(null);
    try {
      await ok(client.POST("/api/sync/run", { params: { query: { wait: false } } }));
      status.reload();
    } catch (e) {
      setMsg({ text: errText(e), tone: "down" });
    }
  }

  const s = status.data;
  const last = s?.last_run;
  return (
    <section id="sync" className="card s6 stack" aria-labelledby="sync-h" style={{ alignSelf: "start" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <h2 id="sync-h" className="d h2">
          Nightly sync
        </h2>
        <button type="button" className="btns" disabled={running} onClick={() => void runNow()}>
          {running ? "Syncing…" : "Run now"}
        </button>
      </div>
      <p className="body" style={{ margin: 0 }}>
        Every night hisaab fetches new statements, reads any new CAS, asks your brokers what you hold, fetches prices
        and revalues everything. If this computer was off, it catches up when it starts.
      </p>
      {status.error && <ErrorBox message={status.error} onRetry={status.reload} />}
      {!s && !status.error && <Loading />}
      {s && (
        <>
          <span className="sub">
            {s.enabled
              ? `Next run ${when(s.next_run_at)} (daily at ${s.time}, ${s.timezone}).`
              : "Turned off on this server (HISAAB_SYNC_ENABLED=false). Run hisaab sync from cron instead."}
          </span>
          {running && (
            <Chip tone="acc" style={{ alignSelf: "flex-start" }}>
              <span role="status">{s.current ?? "Syncing"}…</span>
            </Chip>
          )}
          {last && (
            <div className="stack" style={{ gap: 6 }}>
              <span style={{ fontSize: 15, fontWeight: 600 }}>
                {RUN_LABEL[last.status]} {when(last.started_at)}{" "}
                <span className="sub">
                  · started by {TRIGGER_LABEL[last.trigger] ?? last.trigger}
                  {last.full ? "" : " · partial"}
                </span>
              </span>
              {last.steps.map((st) => (
                <div key={st.step} style={{ display: "grid", gridTemplateColumns: "96px minmax(0,1fr)", gap: 8, alignItems: "baseline" }}>
                  <Chip tone={STEP_TONE[st.status]}>{STEP_LABEL[st.step] ?? st.step}</Chip>
                  <span className="sub" style={{ overflowWrap: "anywhere" }}>
                    {st.text}
                  </span>
                </div>
              ))}
            </div>
          )}
          {!last && <span className="sub">No sync has run yet.</span>}
          {runs.data && runs.data.length > 1 && (
            <details>
              <summary className="sub" style={{ cursor: "pointer" }}>
                Earlier runs
              </summary>
              <div className="stack" style={{ gap: 4, marginTop: 8 }}>
                {runs.data.slice(1).map((r) => (
                  <span key={r.id} className="sub">
                    {when(r.started_at)} · {RUN_LABEL[r.status]} · {TRIGGER_LABEL[r.trigger] ?? r.trigger}
                    {r.full ? "" : " (partial)"}
                    {r.summary ? ` · ${r.summary}` : ""}
                  </span>
                ))}
              </div>
            </details>
          )}
        </>
      )}
      {msg && (
        <Chip tone={msg.tone} style={{ alignSelf: "flex-start", whiteSpace: "normal" }}>
          <span role="status">{msg.text}</span>
        </Chip>
      )}
    </section>
  );
}

const NEEDS_TEXT: Record<NonNullable<Broker["needs"]>, string> = {
  login: "Log in to refresh",
  secret: "Keys need attention",
  link: "Choose its demat account",
  subscription: "API subscription inactive",
};

/** Broker connections: Zerodha (Kite) and Groww. Keys are write-only. */
export function Brokers({ initialMsg }: { initialMsg?: Msg }) {
  const list = useAsync(() => ok(client.GET("/api/brokers")), []);
  const kinds = useAsync(() => ok(client.GET("/api/brokers/kinds")), []);
  const accounts = useAsync(() => ok(client.GET("/api/accounts")), []);
  const [adding, setAdding] = useState<BrokerKind | null>(null);
  const [msg, setMsg] = useState<Msg>(initialMsg ?? null);

  async function act(fn: () => Promise<unknown>, done?: string) {
    setMsg(null);
    try {
      await fn();
      if (done) setMsg({ text: done, tone: "acc" });
      list.reload();
    } catch (err) {
      setMsg({ text: errText(err), tone: "down" });
    }
  }

  async function kiteLogin(b: Broker) {
    setMsg(null);
    try {
      const r = await ok(client.POST("/api/brokers/{broker_id}/kite/login", { params: { path: { broker_id: b.id } } }));
      window.location.assign(r.login_url);
    } catch (err) {
      setMsg({ text: errText(err), tone: "down" });
    }
  }

  const holdingsAccounts = (accounts.data ?? []).filter((a) => a.tracking === "holdings" && !a.archived);

  return (
    <section id="brokers" className="card s6 stack" aria-labelledby="brk-h" style={{ alignSelf: "start" }}>
      <h2 id="brk-h" className="d h2">
        Brokers
      </h2>
      <p className="body" style={{ margin: 0 }}>
        Read your demat holdings straight from your broker every day, instead of waiting for next month’s CAS. They land
        on the same demat account your CAS made, so nothing is counted twice. hisaab only ever reads.
      </p>
      {list.error && <ErrorBox message={list.error} onRetry={list.reload} />}
      {list.data?.map((b) => {
        const kind = kinds.data?.find((k) => k.kind === b.kind);
        return (
          <div key={b.id} className="conn">
            <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
              <span style={{ fontSize: 15, fontWeight: 600 }}>
                {b.name} {!b.enabled && <Chip>Paused</Chip>}
              </span>
              <span className="sub">{kind?.label ?? b.kind}</span>
            </div>
            {b.needs && (
              <Chip tone="warn" style={{ alignSelf: "flex-start" }}>
                {NEEDS_TEXT[b.needs]}
              </Chip>
            )}
            {b.kind === "kite" && (
              <span className="sub">
                {b.session_valid_until ? `Logged in until ${when(b.session_valid_until)}.` : "Not logged in today."} Zerodha asks
                for a login once a day; tonight’s sync uses it if it’s still valid.
              </span>
            )}
            {b.last_error ? (
              <Chip tone="down" style={{ alignSelf: "flex-start", whiteSpace: "normal" }}>
                {b.last_error}
              </Chip>
            ) : (
              <span className="sub">
                Last fetched {when(b.last_ok_at)}
                {b.last_summary ? ` · ${b.last_summary}` : ""}
              </span>
            )}
            <Field label="Writes into" hint={b.needs === "link" ? "More than one demat account could be this broker’s. Pick the right one." : undefined}>
              {(id) => (
                <select
                  id={id}
                  className="field"
                  value={b.account_id ?? ""}
                  onChange={(e) =>
                    e.target.value &&
                    void act(
                      () => ok(client.PATCH("/api/brokers/{broker_id}", { params: { path: { broker_id: b.id } }, body: { account_id: Number(e.target.value) } })),
                      "Linked.",
                    )
                  }
                >
                  {!b.account_id && <option value="">Decided at the first sync</option>}
                  {holdingsAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              )}
            </Field>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {b.kind === "kite" && (
                <button type="button" className="btnp" onClick={() => void kiteLogin(b)}>
                  Log in to Kite
                </button>
              )}
              {(b.kind !== "kite" || b.session_valid_until) && (
                <button
                  type="button"
                  className="btns"
                  onClick={() =>
                    void act(
                      () => ok(client.POST("/api/brokers/{broker_id}/run", { params: { path: { broker_id: b.id }, query: { wait: true } } })),
                      "Fetched.",
                    )
                  }
                >
                  Fetch now
                </button>
              )}
              <button
                type="button"
                className="btns"
                onClick={() => void act(() => ok(client.PATCH("/api/brokers/{broker_id}", { params: { path: { broker_id: b.id } }, body: { enabled: !b.enabled } })))}
              >
                {b.enabled ? "Pause" : "Resume"}
              </button>
              <button
                type="button"
                className="btns"
                onClick={() =>
                  window.confirm(`Remove ${b.name} and its saved keys? The account and its history stay.`) &&
                  void act(() => ok(client.DELETE("/api/brokers/{broker_id}", { params: { path: { broker_id: b.id } } })))
                }
              >
                Remove
              </button>
            </div>
            {b.kind === "kite" && b.redirect_url && (
              <span className="sub" style={{ overflowWrap: "anywhere" }}>
                Redirect URL for your Kite app: <code>{b.redirect_url}</code>
              </span>
            )}
          </div>
        );
      })}
      {kinds.data && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {kinds.data.map((k) => (
            <button key={k.kind} type="button" className="btns" onClick={() => setAdding(k)}>
              Add {k.label}
            </button>
          ))}
        </div>
      )}
      {msg && (
        <Chip tone={msg.tone} style={{ alignSelf: "flex-start", whiteSpace: "normal" }}>
          <span role="status">{msg.text}</span>
        </Chip>
      )}
      {adding && (
        <BrokerForm
          kind={adding}
          onClose={() => setAdding(null)}
          onSaved={(b) => {
            setAdding(null);
            list.reload();
            setMsg({
              text: b.kind === "kite" ? "Saved. Now press “Log in to Kite”." : "Saved. It’ll fetch tonight, or press Fetch now.",
              tone: "acc",
            });
          }}
        />
      )}
    </section>
  );
}

function BrokerForm({ kind, onClose, onSaved }: { kind: BrokerKind; onClose: () => void; onSaved: (b: Broker) => void }) {
  const [name, setName] = useState(kind.label);
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [seed, setSeed] = useState("");
  const [includeMf, setIncludeMf] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const redirect = `${window.location.origin}/api/brokers/kite/callback`;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const isKite = kind.kind === "kite";
      const secrets: Record<string, string> = isKite ? { api_secret: apiSecret } : { api_key: apiKey, totp_seed: seed };
      const config: Record<string, unknown> = isKite ? { api_key: apiKey, include_mf: includeMf } : {};
      const body = { kind: kind.kind, name, config, secrets, enabled: true };
      onSaved(await ok(client.POST("/api/brokers", { body })));
    } catch (e2) {
      setErr(errText(e2));
      setBusy(false);
    }
  }

  return (
    <Drawer title={`Add ${kind.label}`} onClose={onClose}>
      <form className="stack" onSubmit={submit} autoComplete="off">
        <p className="sub" style={{ margin: 0 }}>
          {kind.cost_note}
        </p>
        <Field label="Name">{(id) => <input id={id} className="field" required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
        {kind.kind === "kite" ? (
          <>
            <p className="sub" style={{ margin: 0 }}>
              At developers.kite.trade, create a <strong>Personal</strong> app. Set its redirect URL to <code>{redirect}</code>, then
              copy the API key and secret here.
            </p>
            <Field label="API key">{(id) => <input id={id} className="field" required value={apiKey} onChange={(e) => setApiKey(e.target.value)} />}</Field>
            <Field label="API secret">
              {(id) => <input id={id} className="field" type="password" autoComplete="new-password" required value={apiSecret} onChange={(e) => setApiSecret(e.target.value)} />}
            </Field>
            <label style={{ display: "flex", gap: 10, alignItems: "center", fontSize: 14 }}>
              <input type="checkbox" checked={includeMf} onChange={(e) => setIncludeMf(e.target.checked)} />
              Include Coin mutual funds (skipped if your CAMS/KFintech CAS already has them)
            </label>
          </>
        ) : (
          <>
            <p className="sub" style={{ margin: 0 }}>
              In Groww, open Trade API, and create an API key with <strong>TOTP</strong>. Paste the key, and the TOTP key Groww shows as
              text under the QR code (or the otpauth:// link). hisaab makes each day’s token itself.
            </p>
            <Field label="API key">
              {(id) => <input id={id} className="field" type="password" autoComplete="new-password" required value={apiKey} onChange={(e) => setApiKey(e.target.value)} />}
            </Field>
            <Field label="TOTP key">
              {(id) => <input id={id} className="field" type="password" autoComplete="new-password" required value={seed} onChange={(e) => setSeed(e.target.value)} />}
            </Field>
          </>
        )}
        <Chip tone="warn" style={{ alignSelf: "flex-start", whiteSpace: "normal" }}>
          These keys can place trades. hisaab only reads holdings and refuses every other call, and stores them encrypted. Anyone with
          your database and secret key could use them, so revoke them at the broker if you stop using hisaab.
        </Chip>
        {err && (
          <Chip tone="down" style={{ alignSelf: "flex-start", whiteSpace: "normal" }}>
            {err}
          </Chip>
        )}
        <button type="submit" className="btnp" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </button>
      </form>
    </Drawer>
  );
}

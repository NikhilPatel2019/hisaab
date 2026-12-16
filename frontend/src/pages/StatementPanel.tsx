import { type FormEvent, useState } from "react";

import { client, type Doc, ok, type Statement, type StatementDetail } from "../api/client";
import { Amount, Chip, ErrorBox, Field, Loading } from "../components/ui";
import { money, shortDate } from "../format";
import { useAsync } from "../hooks";
import { Link } from "../router";

type Tone = "up" | "down" | "warn" | "acc" | "plain";
type Row = StatementDetail["rows"][number];

export const STATEMENT_STATUS: Record<Statement["status"], { label: string; tone: Tone }> = {
  posted: { label: "✓ In the ledger", tone: "up" },
  waiting: { label: "Ready to post", tone: "acc" },
  mismatch: { label: "Doesn’t add up", tone: "down" },
  needs_account: { label: "Which account?", tone: "warn" },
  ambiguous: { label: "Rows in doubt", tone: "warn" },
  scan: { label: "A scan", tone: "warn" },
  failed: { label: "Couldn’t read", tone: "down" },
};

const ROW_BADGE: Record<Row["status"], { label: string; tone: Tone }> = {
  new: { label: "New", tone: "acc" },
  added: { label: "Added", tone: "up" },
  matched: { label: "Already in ledger", tone: "plain" },
  ambiguous: { label: "Needs you", tone: "warn" },
};

/** "1 Nov – 30 Nov 2026" or what we know of it. */
export function periodLabel(s: Pick<Statement, "period_start" | "period_end">): string {
  if (s.period_start && s.period_end) return `${shortDate(s.period_start)} – ${shortDate(s.period_end)}`;
  if (s.period_end) return `to ${shortDate(s.period_end)}`;
  return "Period not printed";
}

/** What a doc's statement panel shows: read it, check it, post it, undo it. */
export function StatementPanel({ doc, onChanged }: { doc: Doc; onChanged: () => void }) {
  const list = useAsync(() => ok(client.GET("/api/statements", { params: { query: { document_id: doc.id } } })), [doc.id]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; tone: "acc" | "down" } | null>(null);

  async function readNow() {
    setBusy(true);
    setMsg(null);
    try {
      await ok(client.POST("/api/statements/read", { body: { document_id: doc.id } }));
      list.reload();
      onChanged();
    } catch (err) {
      setMsg({ text: err instanceof Error ? err.message : String(err), tone: "down" });
    } finally {
      setBusy(false);
    }
  }

  if (list.error) return <ErrorBox message={list.error} onRetry={list.reload} />;
  if (!list.data) return <Loading />;
  const si = list.data[0];
  if (!si)
    return (
      <div className="card stack" style={{ padding: 20, gap: 12 }}>
        <h3 className="d" style={{ margin: 0, fontSize: 17, fontWeight: 700 }}>
          Statement
        </h3>
        <span className="sub">Not read yet. The nightly sync reads it, or read it now.</span>
        {msg && <Chip tone={msg.tone}>{msg.text}</Chip>}
        <button type="button" className="btnp" disabled={busy} onClick={() => void readNow()} style={{ alignSelf: "flex-start" }}>
          {busy ? "Reading…" : "Read it now"}
        </button>
      </div>
    );
  return (
    <StatementView
      key={`${si.id}|${si.status}|${si.updated_at}`}
      id={si.id}
      onChanged={() => {
        list.reload();
        onChanged();
      }}
    />
  );
}

function StatementView({ id, onChanged }: { id: number; onChanged: () => void }) {
  const detail = useAsync(() => ok(client.GET("/api/statements/{statement_id}", { params: { path: { statement_id: id } } })), [id]);
  const [choices, setChoices] = useState<Record<number, string>>({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; tone: "acc" | "down" } | null>(null);
  const [showRows, setShowRows] = useState(false);

  async function act(fn: () => Promise<unknown>, done: string) {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      setMsg({ text: done, tone: "acc" });
      onChanged();
    } catch (err) {
      setMsg({ text: err instanceof Error ? err.message : String(err), tone: "down" });
    } finally {
      setBusy(false);
    }
  }

  if (detail.error) return <ErrorBox message={detail.error} onRetry={detail.reload} />;
  if (!detail.data) return <Loading />;
  const s = detail.data;
  const st = STATEMENT_STATUS[s.status];
  const path = { params: { path: { statement_id: s.id } } };
  const doubt = s.rows.filter((r) => r.status === "ambiguous");
  const answered = doubt.every((r) => choices[r.n] !== undefined);
  const canPost = s.status === "waiting" || s.status === "ambiguous" || s.status === "mismatch";

  function post(force = false) {
    if (force && !window.confirm("This statement doesn’t add up. Post it anyway?")) return;
    const body = {
      force,
      choices: doubt.map((r) => ({ row: r.n, txn_id: choices[r.n] ? Number(choices[r.n]) : null })),
    };
    void act(() => ok(client.POST("/api/statements/{statement_id}/post", { ...path, body })), "Posted.");
  }

  function undo() {
    if (!window.confirm("Take this statement’s rows out of the ledger? Rows that were already there stay.")) return;
    void act(() => ok(client.DELETE("/api/statements/{statement_id}/import", path)), "Undone.");
  }

  return (
    <div className="stack" style={{ gap: 14 }}>
      <div className="card stack" style={{ padding: 20, gap: 10 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
          <h3 className="d" style={{ margin: 0, fontSize: 17, fontWeight: 700 }}>
            {s.kind === "card" ? "Card statement" : "Bank statement"}
          </h3>
          <Chip tone={st.tone}>{st.label}</Chip>
        </div>
        <dl className="facts">
          <dt>Period</dt>
          <dd>{periodLabel(s)}</dd>
          {s.account_id && (
            <>
              <dt>Account</dt>
              <dd>
                <Link href={`/accounts/${s.account_id}`} className="lnk">
                  {s.account_name}
                </Link>
                {s.mask ? ` · ••${s.mask}` : ""}
              </dd>
            </>
          )}
          {s.kind === "bank" && s.opening_paise !== null && s.closing_paise !== null && (
            <>
              <dt>Balance</dt>
              <dd className="n">
                {money(s.opening_paise, { exact: true })} → {money(s.closing_paise, { exact: true })}
              </dd>
            </>
          )}
          {s.kind === "card" && s.total_due_paise !== null && (
            <>
              <dt>Total due</dt>
              <dd className="n">
                {money(s.total_due_paise, { exact: true })}
                {s.due_date ? ` by ${shortDate(s.due_date)}` : ""}
                {s.minimum_due_paise !== null ? ` · minimum ${money(s.minimum_due_paise, { exact: true })}` : ""}
              </dd>
            </>
          )}
          <dt>Rows</dt>
          <dd>
            {s.rows_found}
            {s.status === "posted" ? ` · ${s.rows_added} added, ${s.rows_matched} already in the ledger` : ""}
          </dd>
          {s.format && (
            <>
              <dt>Read as</dt>
              <dd>
                {s.format === "generic" ? "Generic layout" : s.format} v{s.format_version}
              </dd>
            </>
          )}
        </dl>
        {s.check && (
          <Chip tone={s.check.ok ? "up" : s.check.checked ? "down" : "warn"} style={{ alignSelf: "flex-start" }}>
            {s.check.ok
              ? "✓ Adds up to the paisa"
              : `✗ ${s.check.message}${s.check.diff_paise ? ` Off by ${money(Math.abs(s.check.diff_paise), { exact: true })}.` : ""}`}
          </Chip>
        )}
        {s.read_error && <Chip tone="down">{s.read_error}</Chip>}
        {s.message && s.status !== "posted" && s.message !== s.check?.message && <span className="sub">{s.message}</span>}
        {s.status === "posted" && s.statement_balance_paise !== null && s.ledger_balance_paise !== null && (
          <span className="sub">
            {s.statement_balance_paise === s.ledger_balance_paise
              ? "Your ledger matches the statement’s last day."
              : `Your ledger is ${money(Math.abs(s.ledger_balance_paise - s.statement_balance_paise), { exact: true })} ${
                  s.ledger_balance_paise > s.statement_balance_paise ? "above" : "below"
                } the statement’s last day.`}
          </span>
        )}
      </div>

      {s.status === "needs_account" && <AccountPicker statement={s} onDone={onChanged} />}

      {doubt.length > 0 && s.status !== "posted" && (
        <div className="card stack" style={{ padding: 20, gap: 12 }}>
          <h3 className="d" style={{ margin: 0, fontSize: 17, fontWeight: 700 }}>
            Already in your ledger?
          </h3>
          {doubt.map((r) => (
            <Field key={r.n} label={`Row ${r.n}: ${shortDate(r.posted_on)} · ${r.description} · ${money(r.amount_paise, { sign: true })}`}>
              {(fid) => (
                <select id={fid} className="field" value={choices[r.n] ?? "-"} onChange={(e) => setChoices({ ...choices, [r.n]: e.target.value })}>
                  <option value="-" disabled>
                    Choose…
                  </option>
                  <option value="">It’s new, add it</option>
                  {r.candidates.map((c) => (
                    <option key={c.id} value={c.id}>
                      Same as {shortDate(c.posted_on)} · {c.description}
                    </option>
                  ))}
                </select>
              )}
            </Field>
          ))}
        </div>
      )}

      {msg && (
        <Chip tone={msg.tone} style={{ alignSelf: "flex-start" }}>
          <span role="status">{msg.text}</span>
        </Chip>
      )}
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
        {canPost && s.status !== "mismatch" && (
          <button type="button" className="btnp" disabled={busy || !answered} onClick={() => post()}>
            Post to ledger
          </button>
        )}
        {s.status === "mismatch" && (
          <button type="button" className="btns" disabled={busy || !answered} onClick={() => post(true)}>
            Post anyway
          </button>
        )}
        {s.status !== "posted" && (
          <button
            type="button"
            className="btns"
            disabled={busy}
            onClick={() => void act(() => ok(client.POST("/api/statements/{statement_id}/reread", path)), "Read again.")}
          >
            Read again
          </button>
        )}
        {s.status === "posted" && (
          <button type="button" className="btns" disabled={busy} onClick={undo}>
            Undo
          </button>
        )}
        {s.rows.length > 0 && (
          <button type="button" className="btns" aria-expanded={showRows} onClick={() => setShowRows(!showRows)}>
            {showRows ? "Hide rows" : `Show ${s.rows.length} rows`}
          </button>
        )}
      </div>

      {showRows && (
        <table className="tbl" aria-label="Statement rows">
          <thead>
            <tr>
              <th style={{ width: 56 }}>Date</th>
              <th>Narration</th>
              <th className="num">Amount</th>
            </tr>
          </thead>
          <tbody>
            {s.rows.map((r) => (
              <tr key={r.n}>
                <td className="n" style={{ whiteSpace: "nowrap" }}>
                  {shortDate(r.posted_on)}
                </td>
                <td style={{ overflowWrap: "anywhere", fontSize: 13 }}>{r.description}</td>
                <td className="num" style={{ verticalAlign: "top" }}>
                  <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 4 }}>
                    <Amount paise={r.amount_paise} strong={false} />
                    <Chip tone={ROW_BADGE[r.status].tone} style={{ fontSize: 11, padding: "2px 8px" }}>
                      {ROW_BADGE[r.status].label}
                    </Chip>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {s.unmatched.length > 0 && (
        <p className="sub" style={{ margin: 0 }}>
          {s.unmatched.length} ledger row{s.unmatched.length === 1 ? "" : "s"} in this period {s.unmatched.length === 1 ? "isn’t" : "aren’t"} on the
          statement. Nothing was deleted; check them in{" "}
          <Link href={`/transactions?account=${s.account_id}`} className="lnk">
            Transactions
          </Link>
          .
        </p>
      )}
    </div>
  );
}

function AccountPicker({ statement, onDone }: { statement: Statement; onDone: () => void }) {
  const accounts = useAsync(() => ok(client.GET("/api/accounts")), []);
  const [accountId, setAccountId] = useState("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const wanted = statement.kind === "card" ? "credit_card" : "bank";
  const choices = (accounts.data ?? []).filter((a) => !a.archived && a.tracking === "transactions");

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      await ok(
        client.POST("/api/statements/{statement_id}/account", {
          params: { path: { statement_id: statement.id } },
          body: accountId ? { account_id: Number(accountId) } : { create: { name: name.trim(), kind: wanted } },
        }),
      );
      onDone();
    } catch (error) {
      setErr(error instanceof Error ? error.message : String(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card stack" onSubmit={submit} style={{ padding: 20, gap: 12 }}>
      <h3 className="d" style={{ margin: 0, fontSize: 17, fontWeight: 700 }}>
        Which account is this?
      </h3>
      <span className="sub">
        {statement.mask ? `It ends in ${statement.mask}. ` : ""}Next month’s statement goes to the same account by itself.
      </span>
      <Field label="Account">
        {(fid) => (
          <select id={fid} className="field" value={accountId} onChange={(e) => setAccountId(e.target.value)}>
            <option value="">A new account…</option>
            {choices.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        )}
      </Field>
      {!accountId && (
        <Field label="New account’s name">
          {(fid) => (
            <input
              id={fid}
              className="field"
              maxLength={100}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={statement.kind === "card" ? "Rewards card" : "Salary account"}
            />
          )}
        </Field>
      )}
      {err && <Chip tone="down">{err}</Chip>}
      <button type="submit" className="btnp" disabled={busy || (!accountId && !name.trim())} style={{ alignSelf: "flex-start" }}>
        {busy ? "Saving…" : "Use this account"}
      </button>
    </form>
  );
}

/** On an account page: the latest posted statement against the ledger, and a card's bill. */
export function LastStatement({ accountId, card }: { accountId: number; card: boolean }) {
  const latest = useAsync(
    () => ok(client.GET("/api/statements", { params: { query: { account_id: accountId, status: "posted", limit: 1 } } })),
    [accountId],
  );
  const dues = useAsync(
    () => (card ? ok(client.GET("/api/accounts/{account_id}/dues", { params: { path: { account_id: accountId } } })) : Promise.resolve(null)),
    [accountId, card],
  );
  const s = latest.data?.[0];
  const d = dues.data;
  if (!s && !d?.total_due_paise) return null;
  const diff = s && s.statement_balance_paise !== null && s.ledger_balance_paise !== null ? s.ledger_balance_paise - s.statement_balance_paise : null;
  return (
    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
      {s && s.period_end && (
        <Link href={`/postbox?doc=${s.document_id}`} className="lnk" style={{ fontSize: 14 }}>
          Last statement {shortDate(s.period_end)}
          {diff === null ? "" : diff === 0 ? " · matches" : ` · ledger ${diff > 0 ? "above" : "below"} by ${money(Math.abs(diff), { exact: true })}`}
        </Link>
      )}
      {d && d.total_due_paise !== null && (
        <Chip tone={d.status === "paid" ? "up" : d.total_due_paise > 0 ? (d.overdue ? "down" : "warn") : "plain"}>
          {d.total_due_paise > 0
            ? `${money(d.total_due_paise, { exact: true })} due${d.due_date ? ` by ${shortDate(d.due_date)}` : ""}${
                d.minimum_due_paise ? ` · minimum ${money(d.minimum_due_paise, { exact: true })}` : ""
              }`
            : "Nothing due on the last bill"}
        </Chip>
      )}
      {d && d.total_due_paise !== null && d.total_due_paise > 0 && d.status && d.status !== "nothing_due" && (
        <Chip tone={d.status === "paid" ? "up" : d.overdue ? "down" : "warn"}>
          {d.status === "paid"
            ? "✓ Paid"
            : d.status === "part_paid"
              ? `Part paid: ${money(d.paid_paise ?? 0, { exact: true })}${d.overdue ? " · overdue" : ""}`
              : d.overdue
                ? "Not paid · overdue"
                : "Not paid yet"}
        </Chip>
      )}
    </div>
  );
}

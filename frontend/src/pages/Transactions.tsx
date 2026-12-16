import { type FormEvent, useEffect, useState } from "react";

import { type Account, type ApplyOut, type Category, client, ok, type Txn } from "../api/client";
import { Amount, Chip, Drawer, ErrorBox, Field, Loading, PageHead } from "../components/ui";
import { money, parseRupees, shortDate, todayISO } from "../format";
import { useAsync } from "../hooks";
import { Link, navigate, useLocation } from "../router";

const KIND_LABEL: Record<string, string> = {
  expense: "Spending",
  income: "Income",
  transfer: "Between your accounts",
  investment: "Investing",
};

export function useCategories() {
  return useAsync(() => ok(client.GET("/api/categories")), []);
}

export function CategorySelect({
  categories,
  value,
  onChange,
  id,
  small,
  label,
}: {
  categories: Category[];
  value: number | null | undefined;
  onChange: (id: number | null) => void;
  id?: string;
  small?: boolean;
  label?: string;
}) {
  return (
    <select
      id={id}
      aria-label={label}
      className={`field${small ? " sm" : ""}`}
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}
      style={{ color: value ? "var(--ink)" : "var(--warn-ink)" }}
    >
      <option value="">Not sorted yet</option>
      {pickerGroups(categories, value).map(([label, list]) => (
        <optgroup key={label} label={label}>
          {list.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

/** The top level of spending categories, in the order reports use. */
export const GROUP_ORDER = ["Food", "Home", "Bills", "Transport", "Shopping", "Health", "Lifestyle", "Family", "Money", "Other"];

/** Picker sections: spending by group, then income, transfers and investing. Hidden categories
 * stay out, except the one a row already has. */
export function pickerGroups(categories: Category[], value?: number | null): [string, Category[]][] {
  const shown = categories.filter((c) => !c.hidden || c.id === value);
  const out: [string, Category[]][] = [];
  const spend = shown.filter((c) => c.kind === "expense");
  const groups = [...GROUP_ORDER, ...new Set(spend.map((c) => c.group_name ?? "Other").filter((g) => !GROUP_ORDER.includes(g)))];
  for (const g of groups) {
    const list = spend.filter((c) => (c.group_name ?? "Other") === g);
    if (list.length) out.push([`Spending · ${g}`, list]);
  }
  for (const kind of ["income", "transfer", "investment"]) {
    const list = shown.filter((c) => c.kind === kind);
    if (list.length) out.push([KIND_LABEL[kind], list]);
  }
  return out;
}

/** "Groceries +32 · Food delivery −4" */
export function deltaText(r: ApplyOut): string {
  return r.deltas.map((d) => `${d.category} ${d.delta > 0 ? "+" : "−"}${Math.abs(d.delta)}`).join(" · ");
}

/** "Re-run category rules": shows what would change, and changes it only when you say so. */
export function RerunRules({ onDone, label = "Re-run category rules" }: { onDone?: () => void; label?: string }) {
  const [preview, setPreview] = useState<ApplyOut | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  async function look() {
    setErr(null);
    setDone(null);
    setBusy(true);
    try {
      setPreview(await ok(client.POST("/api/rules/apply", { params: { query: { dry_run: true } } })));
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function apply() {
    setBusy(true);
    try {
      const r = await ok(client.POST("/api/rules/apply", { params: { query: { dry_run: false } } }));
      setPreview(null);
      setDone(r.changed ? `${r.changed} row${r.changed === 1 ? "" : "s"} changed.` : "Nothing needed changing.");
      onDone?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button type="button" className="btns" disabled={busy} onClick={look}>
        {busy && !preview ? "Checking…" : label}
      </button>
      {(err || done) && (
        <Chip tone={err ? "down" : "acc"} style={{ alignSelf: "center" }}>
          <span role="status">{err ?? done}</span>
        </Chip>
      )}
      {preview && (
        <Drawer title="Re-run category rules" onClose={() => setPreview(null)}>
          <div className="stack">
            <p className="body" style={{ margin: 0 }}>
              Rows you sorted yourself are never changed. Of the {preview.checked} rows the rules look after:
            </p>
            {preview.changed === 0 && preview.rule_changes === 0 ? (
              <Chip tone="acc" style={{ alignSelf: "flex-start" }}>
                Nothing would change.
              </Chip>
            ) : (
              <ul className="body" style={{ margin: 0, paddingLeft: 18 }}>
                <li>
                  {preview.changed} row{preview.changed === 1 ? "" : "s"} would change category
                </li>
                {preview.deltas.map((d) => (
                  <li key={d.category}>
                    {d.category} <strong className="n">{d.delta > 0 ? `+${d.delta}` : `−${Math.abs(d.delta)}`}</strong>
                  </li>
                ))}
                {preview.rule_changes > 0 && (
                  <li>
                    {preview.rule_changes} row{preview.rule_changes === 1 ? "" : "s"} keep their category but change rule
                  </li>
                )}
                {preview.pairs > 0 && (
                  <li>
                    {preview.pairs} new transfer pair{preview.pairs === 1 ? "" : "s"}
                  </li>
                )}
              </ul>
            )}
            <span className="sub">
              Afterwards {preview.sorted} sorted, {preview.unsorted} not sorted yet.
            </span>
            <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
              <button type="button" className="btns" onClick={() => setPreview(null)}>
                Cancel
              </button>
              <button type="button" className="btnp" disabled={busy || (preview.changed === 0 && preview.rule_changes === 0 && preview.pairs === 0)} onClick={apply}>
                {busy ? "Applying…" : "Apply these changes"}
              </button>
            </div>
          </div>
        </Drawer>
      )}
    </>
  );
}

/** Why a row has its category, in a few words under the picker. */
export function WhyTag({ t }: { t: Txn }) {
  if (!t.why) return null;
  const tone = t.category_source === "manual" ? "var(--ink2)" : t.category_source === "transfer" ? "var(--acc-ink)" : "var(--ink3)";
  return (
    <div className="sub" style={{ fontSize: 11, marginTop: 3, color: tone, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 220 }} title={t.why}>
      {t.category_source === "manual" ? "Set by you" : t.why}
    </div>
  );
}

/** A small "recurring" tag on rows linked to a confirmed series; it opens the series. */
export function RecurringTag({ t }: { t: Txn }) {
  if (!t.recurring_id || !t.recurring) return null;
  return (
    <Link
      href={`/recurring?series=${t.recurring_id}`}
      className="chip"
      title={`Part of ${t.recurring}`}
      onClick={(e) => e.stopPropagation()}
      style={{ background: "var(--acc-tint)", color: "var(--acc-ink)", fontSize: 11, padding: "2px 8px", marginTop: 4, display: "inline-block" }}
    >
      recurring
    </Link>
  );
}

type LinkedQuery = {
  date_from?: string;
  date_to?: string;
  group?: string;
  payee_key?: string;
  direction?: "in" | "out";
  spending?: boolean;
  recurring_id?: number;
};

/** Read ?from=&to=&group=&payee_key=&direction=&spending=1&recurring= into the API query, with a label. */
function linkedFilters(query: URLSearchParams): { query: LinkedQuery; label: string | null } {
  const out: LinkedQuery = {};
  const parts: string[] = [];
  const from = query.get("from");
  const to = query.get("to");
  if (from) out.date_from = from;
  if (to) out.date_to = to;
  if (from || to) parts.push(from && to ? `${shortDate(from)} – ${shortDate(to)}` : from ? `from ${shortDate(from)}` : `to ${shortDate(to ?? "")}`);
  const group = query.get("group");
  if (group) {
    out.group = group;
    parts.push(group);
  }
  const payee = query.get("payee_key");
  if (payee) {
    out.payee_key = payee;
    parts.push(query.get("payee") ?? "one payee");
  }
  const dir = query.get("direction");
  if (dir === "in" || dir === "out") {
    out.direction = dir;
    parts.push(dir === "in" ? "money in" : "money out");
  }
  if (query.get("spending") === "1") {
    out.spending = true;
    parts.push("spending only");
  }
  const rec = query.get("recurring");
  if (rec && /^\d+$/.test(rec)) {
    out.recurring_id = Number(rec);
    parts.push(query.get("series") ?? "one recurring payment");
  }
  return { query: out, label: parts.length ? parts.join(" · ") : null };
}

const PAGE = 50;

export function TxnTable({ accountId, onChanged }: { accountId?: number; onChanged?: () => void }) {
  const { query } = useLocation();
  const [q, setQ] = useState(query.get("q") ?? "");
  const [debounced, setDebounced] = useState(q);
  const [account, setAccount] = useState<number | null>(accountId ?? (query.get("account") ? Number(query.get("account")) : null));
  const [category, setCategory] = useState<number | null>(query.get("category") ? Number(query.get("category")) : null);
  const [uncat, setUncat] = useState(query.get("uncategorised") === "1");
  const [limit, setLimit] = useState(PAGE);
  const [editing, setEditing] = useState<Txn | null>(null);
  const [adding, setAdding] = useState(query.get("new") === "1");
  // Filters other pages link in with (Spending, Recurring): shown as one chip, cleared together.
  const [linked, setLinked] = useState(() => linkedFilters(query));
  // After a category change: "also the other N from this payee?"
  const [prompt, setPrompt] = useState<{ txn: Txn; n: number } | null>(null);
  const [flash, setFlash] = useState<string | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setDebounced(q), 250);
    return () => clearTimeout(t);
  }, [q]);

  const cats = useCategories();
  const accounts = useAsync(() => ok(client.GET("/api/accounts")), []);
  const page = useAsync(
    () =>
      ok(
        client.GET("/api/transactions", {
          params: {
            query: {
              q: debounced || undefined,
              account_id: account ?? undefined,
              category_id: category ?? undefined,
              uncategorised: uncat || undefined,
              ...linked.query,
              limit,
            },
          },
        }),
      ),
    [debounced, account, category, uncat, limit, linked],
  );

  async function setTxnCategory(t: Txn, id: number | null) {
    setFlash(null);
    const r = await ok(client.PATCH("/api/transactions/{txn_id}", { params: { path: { txn_id: t.id } }, body: { category_id: id } }));
    setPrompt(r.others_same_payee ? { txn: r, n: r.others_same_payee } : null);
    page.reload();
    onChanged?.();
  }

  async function alsoTheOthers() {
    if (!prompt) return;
    const { txn } = prompt;
    setPrompt(null);
    try {
      const r = await ok(
        client.PATCH("/api/transactions/{txn_id}", {
          params: { path: { txn_id: txn.id } },
          body: { category_id: txn.category_id, make_rule: true },
        }),
      );
      setFlash(`Sorted ${r.learned ?? 0} more as ${txn.category}, and made a rule for new ones. Change it in Settings → Rules.`);
      page.reload();
      onChanged?.();
    } catch (e) {
      setFlash(e instanceof Error ? e.message : String(e));
    }
  }

  const txnAccounts = (accounts.data ?? []).filter((a) => a.tracking === "transactions");
  return (
    <section className="card" aria-label="Transactions" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
        <input
          className="field sm"
          type="search"
          aria-label="Search transactions"
          placeholder="Search description, payee or notes"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setLimit(PAGE);
          }}
          style={{ flex: "1 1 240px", width: "auto" }}
        />
        {accountId === undefined && (
          <select className="field sm" aria-label="Account" value={account ?? ""} onChange={(e) => setAccount(e.target.value ? Number(e.target.value) : null)} style={{ width: "auto", minWidth: 180 }}>
            <option value="">All accounts</option>
            {txnAccounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        )}
        <select
          className="field sm"
          aria-label="Category"
          value={uncat ? "none" : (category ?? "")}
          onChange={(e) => {
            const v = e.target.value;
            setUncat(v === "none");
            setCategory(v && v !== "none" ? Number(v) : null);
            setLimit(PAGE);
          }}
          style={{ width: "auto", minWidth: 180 }}
        >
          <option value="">All categories</option>
          <option value="none">Not sorted yet</option>
          {(cats.data ?? []).map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
        <button type="button" className="btnp" onClick={() => setAdding(true)} style={{ minHeight: 38 }}>
          Add
        </button>
      </div>

      {linked.label && (
        <Chip tone="acc" style={{ alignSelf: "flex-start", display: "inline-flex", gap: 8, alignItems: "center" }}>
          <span>{linked.label}</span>
          <button
            type="button"
            className="lnk"
            aria-label="Clear this filter"
            onClick={() => {
              setLinked(linkedFilters(new URLSearchParams()));
              navigate(location.pathname);
            }}
            style={{ background: "none", border: 0, padding: 0, cursor: "pointer", color: "inherit", fontWeight: 700 }}
          >
            ✕
          </button>
        </Chip>
      )}
      {prompt && (
        <div className="card" role="status" style={{ background: "var(--acc-tint)", display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap", padding: "12px 16px" }}>
          <span className="body" style={{ flex: "1 1 260px" }}>
            Also sort the other {prompt.n} from <strong>{prompt.txn.payee || "this payee"}</strong> as <strong>{prompt.txn.category}</strong>, and future
            ones?
          </span>
          <button type="button" className="btnp" onClick={alsoTheOthers}>
            Yes, all {prompt.n + 1}
          </button>
          <button type="button" className="btns" onClick={() => setPrompt(null)}>
            Just this one
          </button>
        </div>
      )}
      {flash && (
        <Chip tone="acc" style={{ alignSelf: "flex-start" }}>
          <span role="status">{flash}</span>
        </Chip>
      )}
      {page.error && <ErrorBox message={page.error} onRetry={page.reload} />}
      {!page.data ? (
        <Loading />
      ) : (
        <>
          <div className="sub" aria-live="polite">
            {page.data.total} transaction{page.data.total === 1 ? "" : "s"} · net {money(page.data.sum_paise, { sign: true })}
          </div>
          {page.data.total === 0 ? (
            <p className="body">Nothing here yet.</p>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="tbl">
                <thead>
                  <tr>
                    <th style={{ width: 90 }}>Date</th>
                    <th>Description</th>
                    {accountId === undefined && <th className="hide-sm">Account</th>}
                    <th style={{ width: 220 }}>Category</th>
                    <th className="num">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {page.data.items.map((t) => (
                    <tr key={t.id} className="clickable" onClick={(e) => (e.target as HTMLElement).tagName !== "SELECT" && setEditing(t)}>
                      <td className="n" style={{ color: "var(--ink3)", whiteSpace: "nowrap" }}>
                        {shortDate(t.posted_on)}
                      </td>
                      <td style={{ maxWidth: 380 }}>
                        <div style={{ fontWeight: 500 }}>{t.payee || t.description}</div>
                        {t.payee && (
                          <div className="sub" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: 12 }}>
                            {t.description}
                          </div>
                        )}
                      </td>
                      {accountId === undefined && (
                        <td className="hide-sm" style={{ color: "var(--ink3)" }}>
                          {t.account}
                        </td>
                      )}
                      <td onClick={(e) => e.stopPropagation()}>
                        <CategorySelect small categories={cats.data ?? []} value={t.category_id} onChange={(id) => setTxnCategory(t, id)} label={`Category for ${t.payee || t.description}`} />
                        <WhyTag t={t} />
                        <RecurringTag t={t} />
                      </td>
                      <td className="num">
                        <Amount paise={t.amount_paise} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {page.data.items.length < page.data.total && (
            <button type="button" className="btns" style={{ alignSelf: "center" }} onClick={() => setLimit((l) => Math.min(500, l + PAGE * 2))}>
              Show more
            </button>
          )}
        </>
      )}

      {(editing || adding) && (
        <TxnForm
          existing={editing ?? undefined}
          accounts={txnAccounts}
          categories={cats.data ?? []}
          defaultAccount={account ?? undefined}
          onClose={() => {
            setEditing(null);
            setAdding(false);
            if (query.get("new")) navigate(location.pathname);
          }}
          onSaved={() => {
            setEditing(null);
            setAdding(false);
            page.reload();
            onChanged?.();
          }}
          onUnpaired={() => {
            setEditing(null);
            page.reload();
            onChanged?.();
          }}
        />
      )}
    </section>
  );
}

function TxnForm({
  existing,
  accounts,
  categories,
  defaultAccount,
  onClose,
  onSaved,
  onUnpaired,
}: {
  existing?: Txn;
  accounts: Account[];
  categories: Category[];
  defaultAccount?: number;
  onClose: () => void;
  onSaved: () => void;
  onUnpaired?: () => void;
}) {
  const [accountId, setAccountId] = useState<number | null>(existing?.account_id ?? defaultAccount ?? accounts[0]?.id ?? null);
  const [postedOn, setPostedOn] = useState(existing?.posted_on ?? todayISO());
  const [direction, setDirection] = useState<"out" | "in">(existing && existing.amount_paise > 0 ? "in" : "out");
  const [amount, setAmount] = useState(existing ? String(Math.abs(existing.amount_paise) / 100) : "");
  const [description, setDescription] = useState(existing?.description ?? "");
  const [payee, setPayee] = useState(existing?.payee ?? "");
  const [category, setCategory] = useState<number | null>(existing?.category_id ?? null);
  const [notes, setNotes] = useState(existing?.notes ?? "");
  const [err, setErr] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const paise = parseRupees(amount);
    if (paise === null || paise === 0) return setErr("Type an amount, like 450 or 1,250.50.");
    const signed = direction === "out" ? -Math.abs(paise) : Math.abs(paise);
    try {
      if (existing) {
        await ok(
          client.PATCH("/api/transactions/{txn_id}", {
            params: { path: { txn_id: existing.id } },
            body: { posted_on: postedOn, amount_paise: signed, description, payee: payee || null, category_id: category, notes: notes || null },
          }),
        );
      } else {
        if (accountId === null) return setErr("Add an account first.");
        await ok(
          client.POST("/api/transactions", {
            body: { account_id: accountId, posted_on: postedOn, amount_paise: signed, description, payee: payee || null, category_id: category, notes: notes || null },
          }),
        );
      }
      onSaved();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function unpair() {
    if (!existing) return;
    try {
      await ok(client.DELETE("/api/transactions/{txn_id}/pair", { params: { path: { txn_id: existing.id } } }));
      onUnpaired?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function remove() {
    if (!existing || !window.confirm("Delete this transaction?")) return;
    await ok(client.DELETE("/api/transactions/{txn_id}", { params: { path: { txn_id: existing.id } } }));
    onSaved();
  }

  return (
    <Drawer title={existing ? "Transaction" : "Add a transaction"} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        {!existing && (
          <Field label="Account">
            {(id) => (
              <select id={id} className="field" value={accountId ?? ""} onChange={(e) => setAccountId(Number(e.target.value))} required>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            )}
          </Field>
        )}
        {existing && <span className="sub">{existing.account} · from {existing.source === "csv" ? "a CSV import" : existing.source}</span>}
        {existing?.why && (
          <div className="sub" style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
            <span>
              Category: {existing.category_source === "manual" ? "set by you, rules never change it" : existing.why}
            </span>
          </div>
        )}
        {existing?.transfer_peer_id && (
          <div className="sub" style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
            <span>Paired with a {existing.amount_paise < 0 ? "credit in" : "debit in"} {existing.peer_account ?? "another account"}.</span>
            <button type="button" className="btns" style={{ minHeight: 30, padding: "4px 10px" }} onClick={unpair}>
              Not a transfer: unpair
            </button>
          </div>
        )}
        <div className="seg" role="group" aria-label="Direction" style={{ alignSelf: "flex-start" }}>
          <button type="button" aria-pressed={direction === "out"} onClick={() => setDirection("out")}>
            Money out
          </button>
          <button type="button" aria-pressed={direction === "in"} onClick={() => setDirection("in")}>
            Money in
          </button>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <Field label="Amount (₹)">{(id) => <input id={id} className="field" inputMode="decimal" required value={amount} onChange={(e) => setAmount(e.target.value)} />}</Field>
          <Field label="Date">{(id) => <input id={id} className="field" type="date" required value={postedOn} onChange={(e) => setPostedOn(e.target.value)} />}</Field>
        </div>
        <Field label="Description">{(id) => <input id={id} className="field" required maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} />}</Field>
        <Field label="Payee (optional)">{(id) => <input id={id} className="field" maxLength={200} value={payee} onChange={(e) => setPayee(e.target.value)} />}</Field>
        <Field label="Category">{(id) => <CategorySelect id={id} categories={categories} value={category} onChange={setCategory} />}</Field>
        <Field label="Notes (optional)">{(id) => <textarea id={id} className="field" value={notes} onChange={(e) => setNotes(e.target.value)} />}</Field>
        {err && (
          <Chip tone="down" style={{ alignSelf: "flex-start" }}>
            {err}
          </Chip>
        )}
        <div style={{ display: "flex", gap: 10, justifyContent: "space-between" }}>
          {existing ? (
            <button type="button" className="btns" onClick={remove}>
              Delete
            </button>
          ) : (
            <span />
          )}
          <button type="submit" className="btnp">
            {existing ? "Save" : "Add"}
          </button>
        </div>
      </form>
    </Drawer>
  );
}

export function Transactions() {
  const [tick, setTick] = useState(0);
  return (
    <>
      <PageHead
        title="Transactions"
        sub="Everything from every transaction-tracked account. Click a row to edit it."
        actions={
          <>
            <Link href="/sort" className="btns">
              Sort by payee
            </Link>
            <RerunRules onDone={() => setTick((t) => t + 1)} />
          </>
        }
      />
      <TxnTable key={tick} />
    </>
  );
}

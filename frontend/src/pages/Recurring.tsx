import { type FormEvent, useEffect, useRef, useState } from "react";

import { type Category, client, ok, type Series } from "../api/client";
import { Chip, Drawer, Empty, ErrorBox, Field, Loading, PageHead } from "../components/ui";
import { money, parseRupees, shortDate } from "../format";
import { useAsync } from "../hooks";
import { Link, navigate, useLocation } from "../router";
import { CategorySelect, useCategories } from "./Transactions";

type Kind = Series["kind"];
type Rhythm = Series["rhythm"];

const KINDS: [Kind, string][] = [
  ["investments", "Investments"],
  ["home", "Home"],
  ["bills", "Bills"],
  ["subscriptions", "Subscriptions"],
  ["family", "Family"],
  ["income", "Income"],
  ["other", "Other"],
];
const KIND_LABEL = Object.fromEntries(KINDS) as Record<Kind, string>;

const RHYTHMS: [Rhythm, string][] = [
  ["weekly", "Weekly"],
  ["monthly", "Monthly"],
  ["days", "Every N days"],
  ["quarterly", "Quarterly"],
  ["halfyearly", "Every 6 months"],
  ["yearly", "Yearly"],
];

function amountText(s: Series): string {
  if (!s.varies) return money(s.amount_paise, { exact: false });
  if (s.amount_min_paise && s.amount_max_paise && s.amount_min_paise !== s.amount_max_paise)
    return `${money(s.amount_min_paise, { exact: false })}–${money(s.amount_max_paise, { exact: false })}`;
  return `about ${money(s.amount_paise, { exact: false })}`;
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function Recurring() {
  const { query } = useLocation();
  const list = useAsync(() => ok(client.GET("/api/recurring")), []);
  const cats = useCategories();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<Series | null>(null);
  const openId = query.get("series") ? Number(query.get("series")) : null;
  const autoRan = useRef(false);

  async function detect() {
    setBusy(true);
    setErr(null);
    try {
      const r = await ok(client.POST("/api/recurring/detect", { params: { query: { dry_run: false } } }));
      setNote(r.text);
      list.reload();
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  }

  // The first visit looks for them by itself, so the page never starts empty for no reason.
  useEffect(() => {
    if (!autoRan.current && list.data && list.data.detected_at === null && list.data.series.length === 0) {
      autoRan.current = true;
      void detect();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list.data]);

  async function act(s: Series, what: "dismiss" | "end" | "reopen") {
    setErr(null);
    try {
      const path = { params: { path: { series_id: s.id } } };
      if (what === "dismiss") await ok(client.POST("/api/recurring/{series_id}/dismiss", path));
      else if (what === "end") await ok(client.POST("/api/recurring/{series_id}/end", path));
      else await ok(client.POST("/api/recurring/{series_id}/reopen", path));
      list.reload();
    } catch (e) {
      setErr(errText(e));
    }
  }

  async function clearFlag(s: Series) {
    setErr(null);
    try {
      await ok(client.PATCH("/api/recurring/{series_id}", { params: { path: { series_id: s.id } }, body: { clear_flag: true } }));
      list.reload();
    } catch (e) {
      setErr(errText(e));
    }
  }

  async function join(s: Series) {
    if (!s.continues_from_id) return;
    setErr(null);
    try {
      const r = await ok(
        client.POST("/api/recurring/{series_id}/join", {
          params: { path: { series_id: s.id } },
          body: { other_id: s.continues_from_id, chain: true },
        }),
      );
      setNote(`Joined: ${r.series.name} now has ${r.series.payments} payments from ${r.series.payee_keys.length} payees.`);
      list.reload();
    } catch (e) {
      setErr(errText(e));
    }
  }

  if (list.error) return <ErrorBox message={list.error} onRetry={list.reload} />;
  if (!list.data) return <Loading />;
  const d = list.data;
  const all = d.series;
  const suggested = all.filter((s) => s.status === "suggested" && s.state !== "stopped");
  const oldOnes = all.filter((s) => s.status === "suggested" && s.state === "stopped");
  const look = all.filter((s) => (s.status === "active" || s.status === "ended") && s.flag);
  const active = all.filter((s) => s.status === "active" && !s.flag);
  const ended = all.filter((s) => s.status === "ended" && !s.flag);
  const invested = d.by_kind.find((k) => k.kind === "investments")?.monthly_paise ?? 0;

  return (
    <>
      <PageHead
        cap="Recurring"
        title={`${money(d.monthly_out_paise, { exact: false })} a month on a schedule`}
        sub={
          <>
            {invested > 0 && <>{money(invested, { exact: false })} of it is investing. </>}
            {d.monthly_in_paise > 0 && <>{money(d.monthly_in_paise, { exact: false })} a month comes in. </>}
            {d.detected_at ? `Last looked ${shortDate(d.detected_at.slice(0, 10))}.` : "Not looked yet."}
          </>
        }
        actions={
          <button type="button" className="btns" disabled={busy} onClick={detect}>
            {busy ? "Looking…" : "Look again"}
          </button>
        }
      />

      {(note || err) && (
        <Chip tone={err ? "down" : "acc"} style={{ alignSelf: "flex-start", marginBottom: 16, display: "inline-block" }}>
          <span role="status">{err ?? note}</span>
        </Chip>
      )}

      {d.by_kind.length > 0 && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 16, marginBottom: 20 }}>
          {d.by_kind.map((k) => (
            <div key={k.kind} className="card" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <span className="cap">{k.label}</span>
              <span className="d n" style={{ fontSize: 24, fontWeight: 800 }}>
                {money(k.monthly_paise, { exact: false })}
              </span>
              <span className="sub">
                a month · {k.series} {k.series === 1 ? "payment" : "payments"}
              </span>
            </div>
          ))}
        </div>
      )}

      {all.length === 0 && !busy && (
        <Empty title="Nothing on a schedule yet">
          Hisaab looks for payments that repeat — SIPs, rent, subscriptions, salary — once there are a few months of
          transactions. Bring in more statements, then look again.
        </Empty>
      )}

      <div className="stack">
        {suggested.length > 0 && (
          <section className="card" aria-labelledby="rc-sug">
            <SectionHead id="rc-sug" title="Suggested" count={suggested.length} sub="Found in your ledger. Confirm the ones that are real; only those are tracked." />
            {suggested.map((s) => (
              <SeriesRow key={s.id} s={s}>
                <button type="button" className="btnp" onClick={() => setConfirming(s)}>
                  Confirm
                </button>
                <button type="button" className="btns" onClick={() => act(s, "dismiss")}>
                  Not recurring
                </button>
              </SeriesRow>
            ))}
          </section>
        )}

        {look.length > 0 && (
          <section className="card" aria-labelledby="rc-look">
            <SectionHead id="rc-look" title="Needs a look" count={look.length} />
            {look.map((s) => (
              <SeriesRow key={s.id} s={s} why={whyText(s)}>
                {s.flag === "continues" && s.continues_from_id && (
                  <>
                    <button type="button" className="btnp" onClick={() => join(s)}>
                      Yes, same thing
                    </button>
                    <button type="button" className="btns" onClick={() => clearFlag(s)}>
                      No
                    </button>
                  </>
                )}
                {s.flag === "missed" && s.status === "active" && (
                  <>
                    <button type="button" className="btns" onClick={() => act(s, "end")}>
                      It ended
                    </button>
                    <button type="button" className="btns" onClick={() => clearFlag(s)}>
                      OK
                    </button>
                  </>
                )}
                {(s.flag === "missed" || s.flag === "resumed") && s.status === "ended" && (
                  <>
                    <button type="button" className="btns" onClick={() => act(s, "reopen")}>
                      Bring back
                    </button>
                    <button type="button" className="btns" onClick={() => clearFlag(s)}>
                      {s.flag === "missed" ? "Yes, it ended" : "OK"}
                    </button>
                  </>
                )}
                {(s.flag === "price_changed" || (s.flag === "resumed" && s.status === "active")) && (
                  <button type="button" className="btns" onClick={() => clearFlag(s)}>
                    OK
                  </button>
                )}
              </SeriesRow>
            ))}
          </section>
        )}

        {KINDS.map(([k, label]) => {
          const mine = active.filter((s) => s.kind === k);
          if (!mine.length) return null;
          const total = mine.reduce((a, s) => a + s.monthly_paise, 0);
          return (
            <section key={k} className="card" aria-labelledby={`rc-${k}`}>
              <SectionHead id={`rc-${k}`} title={label} count={mine.length} sub={`${money(total, { exact: false })} a month`} />
              {mine.map((s) => (
                <SeriesRow key={s.id} s={s} />
              ))}
            </section>
          );
        })}

        {oldOnes.length > 0 && (
          <details className="card">
            <summary style={{ cursor: "pointer", fontWeight: 600 }}>
              {oldOnes.length} that stopped a while ago
              <span className="sub" style={{ fontWeight: 400 }}> — add them as ended to keep their history together</span>
            </summary>
            {oldOnes.map((s) => (
              <SeriesRow key={s.id} s={s}>
                <button type="button" className="btns" onClick={() => setConfirming(s)}>
                  Add as ended
                </button>
                <button type="button" className="btns" onClick={() => act(s, "dismiss")}>
                  Not recurring
                </button>
              </SeriesRow>
            ))}
          </details>
        )}

        {ended.length > 0 && (
          <details className="card">
            <summary style={{ cursor: "pointer", fontWeight: 600 }}>{ended.length} ended</summary>
            {ended.map((s) => (
              <SeriesRow key={s.id} s={s}>
                <button type="button" className="btns" onClick={() => act(s, "reopen")}>
                  Bring back
                </button>
              </SeriesRow>
            ))}
          </details>
        )}
      </div>

      {confirming && (
        <ConfirmDrawer
          s={confirming}
          categories={cats.data ?? []}
          onClose={() => setConfirming(null)}
          onDone={(text) => {
            setConfirming(null);
            setNote(text);
            list.reload();
          }}
        />
      )}
      {openId !== null && (
        <SeriesDrawer
          id={openId}
          categories={cats.data ?? []}
          onClose={() => navigate("/recurring")}
          onChanged={list.reload}
        />
      )}
    </>
  );
}

function whyText(s: Series): string {
  switch (s.flag) {
    case "missed":
      return s.status === "ended" ? "Stopped: two payments didn’t come. Has it ended?" : `Missed: expected ${s.next_due_on ? shortDate(s.next_due_on) : "by now"}.`;
    case "price_changed":
      return `The amount changed: last ${s.last_amount_paise ? money(s.last_amount_paise) : "payment"} against ${amountText(s)}.`;
    case "continues":
      return `Maybe continues ${s.continues_from ?? "an earlier one"} under a new payee.`;
    case "resumed":
      return "A payment came after it ended.";
    default:
      return "";
  }
}

function SectionHead({ id, title, count, sub }: { id: string; title: string; count: number; sub?: string }) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 12, flexWrap: "wrap", marginBottom: 6 }}>
      <span style={{ display: "flex", gap: 10, alignItems: "center" }}>
        <h2 id={id} className="d h2">
          {title}
        </h2>
        <Chip>{count}</Chip>
      </span>
      {sub && <span className="sub">{sub}</span>}
    </div>
  );
}

function StateChip({ s }: { s: Series }) {
  if (s.status === "ended") return <Chip>ended</Chip>;
  if (s.status === "suggested") return s.state === "stopped" ? <Chip>stopped</Chip> : null;
  if (s.state === "missed") return <Chip tone="warn">missed</Chip>;
  if (s.state === "stopped") return <Chip tone="warn">stopped</Chip>;
  return <Chip tone="up">on track</Chip>;
}

function SeriesRow({ s, why, children }: { s: Series; why?: string; children?: React.ReactNode }) {
  return (
    <div style={{ display: "grid", gridTemplateColumns: "minmax(0,1fr) auto", gap: 12, alignItems: "center", padding: "12px 0", borderBottom: "1px solid var(--sep)" }}>
      <Link href={`/recurring?series=${s.id}`} className="row-link" style={{ display: "flex", flexDirection: "column", gap: 3, padding: 0, borderBottom: "none", minWidth: 0 }}>
        <span style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <span style={{ fontSize: 15, fontWeight: 600 }}>{s.name}</span>
          <StateChip s={s} />
          {s.direction === "in" && <Chip tone="up">money in</Chip>}
        </span>
        <span className="sub">
          {s.rhythm_label} · {amountText(s)}
          {s.next_due_on && s.status === "active" ? ` · next ${shortDate(s.next_due_on)}` : ""}
          {s.last_paid_on ? ` · last ${shortDate(s.last_paid_on)}` : ""} · {s.payments} payment{s.payments === 1 ? "" : "s"}
          {s.category ? ` · ${s.category}` : ""}
        </span>
        {why && (
          <span className="sub" style={{ color: "var(--warn-ink)" }}>
            {why}
          </span>
        )}
      </Link>
      <span style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "flex-end", alignItems: "center" }}>
        {!children && (
          <span className="n" style={{ fontWeight: 600 }}>
            {money(s.monthly_paise, { exact: false })}
            <span className="sub"> /mo</span>
          </span>
        )}
        {children}
      </span>
    </div>
  );
}

function ConfirmDrawer({ s, categories, onClose, onDone }: { s: Series; categories: Category[]; onClose: () => void; onDone: (text: string) => void }) {
  const [name, setName] = useState(s.name);
  const [kind, setKind] = useState<Kind>(s.kind);
  const [category, setCategory] = useState<number | null>(s.category_id);
  const [move, setMove] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const moved = category !== s.category_id && category !== null;
  const invest = categories.filter((c) => c.kind === "investment" && !c.hidden);
  const stopped = s.state === "stopped";

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const r = await ok(
        client.POST("/api/recurring/{series_id}/confirm", {
          params: { path: { series_id: s.id } },
          body: { name, kind, category_id: category, move_rows: moved && move },
        }),
      );
      onDone(
        `${r.series.name} is ${r.series.status === "ended" ? "kept as ended" : "tracked"}` +
          (r.moved ? `; moved ${r.moved} payment${r.moved === 1 ? "" : "s"} to ${r.series.category}, and future ones.` : "."),
      );
    } catch (e2) {
      setErr(errText(e2));
      setBusy(false);
    }
  }

  return (
    <Drawer title={stopped ? "Add as ended" : "Confirm"} onClose={onClose}>
      <form onSubmit={submit} className="stack">
        <p className="body" style={{ margin: 0 }}>
          {s.rhythm_label} · {amountText(s)} · {s.payments} payments so far.
        </p>
        <Field label="Name">{(id) => <input id={id} className="field" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}</Field>
        <Field label="Kind">
          {(id) => (
            <select id={id} className="field" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
              {KINDS.map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label="Category" hint={s.category ? `Its payments are sorted as ${s.category} now.` : "Its payments aren’t sorted yet."}>
          {(id) => <CategorySelect id={id} categories={categories} value={category} onChange={setCategory} />}
        </Field>
        {kind === "investments" && invest.length > 0 && !invest.some((c) => c.id === category) && (
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {invest.slice(0, 3).map((c) => (
              <button
                key={c.id}
                type="button"
                className="btns"
                onClick={() => {
                  setCategory(c.id);
                  setMove(true);
                }}
              >
                Confirm as {c.name}
              </button>
            ))}
          </div>
        )}
        {moved && (
          <label style={{ display: "flex", gap: 10, alignItems: "flex-start", fontSize: 14 }}>
            <input type="checkbox" checked={move} onChange={(e) => setMove(e.target.checked)} style={{ marginTop: 3 }} />
            <span>
              Also move its {s.payments} payments, and future ones, to this category. Ones you sorted yourself stay as they are; a rule on this payee
              and amount does it from now on.
            </span>
          </label>
        )}
        {err && <ErrorBox message={err} />}
        <div style={{ display: "flex", gap: 10 }}>
          <button type="submit" className="btnp" disabled={busy || !name.trim()}>
            {busy ? "Saving…" : stopped ? "Add as ended" : "Confirm"}
          </button>
          <button type="button" className="btns" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </Drawer>
  );
}

function SeriesDrawer({ id, categories, onClose, onChanged }: { id: number; categories: Category[]; onClose: () => void; onChanged: () => void }) {
  const data = useAsync(() => ok(client.GET("/api/recurring/{series_id}/payments", { params: { path: { series_id: id } } })), [id]);
  const [editing, setEditing] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const reload = () => {
    data.reload();
    onChanged();
  };

  async function act(what: "end" | "reopen" | "delete") {
    setErr(null);
    try {
      const path = { params: { path: { series_id: id } } };
      if (what === "end") await ok(client.POST("/api/recurring/{series_id}/end", path));
      else if (what === "reopen") await ok(client.POST("/api/recurring/{series_id}/reopen", path));
      else {
        if (!window.confirm("Forget this series? Its payments stay in your ledger.")) return;
        await ok(client.DELETE("/api/recurring/{series_id}", path));
        onChanged();
        onClose();
        return;
      }
      reload();
    } catch (e) {
      setErr(errText(e));
    }
  }

  const s = data.data?.series;
  return (
    <Drawer title={s?.name ?? "Recurring payment"} onClose={onClose}>
      {data.error && <ErrorBox message={data.error} onRetry={data.reload} />}
      {!data.data || !s ? (
        <Loading />
      ) : editing ? (
        <EditForm s={s} categories={categories} onCancel={() => setEditing(false)} onSaved={() => { setEditing(false); reload(); }} />
      ) : (
        <div className="stack">
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <StateChip s={s} />
            <Chip>{KIND_LABEL[s.kind]}</Chip>
            {s.category && <Chip>{s.category}</Chip>}
          </div>
          <p className="body" style={{ margin: 0 }}>
            {s.rhythm_label} · {amountText(s)} · {money(s.monthly_paise, { exact: false })} a month
            {s.account ? ` · from ${s.account}` : ""}
          </p>
          {s.flag && <p className="sub" style={{ margin: 0, color: "var(--warn-ink)" }}>{whyText(s)}</p>}

          {data.data.expected.length > 0 && s.status === "active" && (
            <div>
              <h3 className="cap" style={{ margin: "0 0 6px" }}>
                Expected next
              </h3>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                {data.data.expected.map((e) => (
                  <Chip key={e}>{shortDate(e)}</Chip>
                ))}
              </div>
            </div>
          )}

          <div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
              <h3 className="cap" style={{ margin: "0 0 6px" }}>
                {data.data.payments.length} payment{data.data.payments.length === 1 ? "" : "s"}
              </h3>
              {s.status !== "suggested" && (
                <Link href={`/transactions?recurring=${s.id}&series=${encodeURIComponent(s.name)}`} className="lnk" style={{ fontSize: 13 }}>
                  In Transactions
                </Link>
              )}
            </div>
            {data.data.payments.map((p) => (
              <div key={p.id} style={{ display: "grid", gridTemplateColumns: "90px minmax(0,1fr) auto", gap: 10, padding: "8px 0", borderBottom: "1px solid var(--sep)", fontSize: 14 }}>
                <span className="n" style={{ color: "var(--ink3)" }}>
                  {shortDate(p.posted_on)}
                </span>
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={p.description}>
                  {p.payee || p.description}
                </span>
                <span className="n" style={{ fontWeight: 600 }}>
                  {money(Math.abs(p.amount_paise))}
                </span>
              </div>
            ))}
          </div>

          {err && <ErrorBox message={err} />}
          <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
            <button type="button" className="btnp" onClick={() => setEditing(true)}>
              Edit
            </button>
            {s.status === "active" && (
              <button type="button" className="btns" onClick={() => act("end")}>
                It ended
              </button>
            )}
            {(s.status === "ended" || s.status === "dismissed") && (
              <button type="button" className="btns" onClick={() => act("reopen")}>
                Bring back
              </button>
            )}
            <button type="button" className="btns" onClick={() => act("delete")}>
              Forget it
            </button>
          </div>
        </div>
      )}
    </Drawer>
  );
}

function EditForm({ s, categories, onCancel, onSaved }: { s: Series; categories: Category[]; onCancel: () => void; onSaved: () => void }) {
  const [name, setName] = useState(s.name);
  const [kind, setKind] = useState<Kind>(s.kind);
  const [amount, setAmount] = useState(String(s.amount_paise / 100));
  const [varies, setVaries] = useState(s.varies);
  const [rhythm, setRhythm] = useState<Rhythm>(s.rhythm);
  const [everyDays, setEveryDays] = useState(String(s.every_days ?? 28));
  const [day, setDay] = useState(s.day_of_month ? String(s.day_of_month) : "");
  const [next, setNext] = useState(s.next_due_on ?? "");
  const [category, setCategory] = useState<number | null>(s.category_id);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const paise = parseRupees(amount);
    if (paise === null || paise <= 0) {
      setErr("Type an amount, like 1,499.");
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      await ok(
        client.PATCH("/api/recurring/{series_id}", {
          params: { path: { series_id: s.id } },
          body: {
            name,
            kind,
            amount_paise: paise,
            varies,
            rhythm,
            every_days: rhythm === "days" ? Number(everyDays) || 28 : undefined,
            day_of_month: day ? Number(day) : undefined,
            next_due_on: next || undefined,
            category_id: category ?? undefined,
            clear_flag: false,
          },
        }),
      );
      onSaved();
    } catch (e2) {
      setErr(errText(e2));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="stack">
      <Field label="Name">{(id) => <input id={id} className="field" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}</Field>
      <Field label="Kind">
        {(id) => (
          <select id={id} className="field" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
            {KINDS.map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field label="Amount (₹)">{(id) => <input id={id} className="field" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />}</Field>
      <label style={{ display: "flex", gap: 10, alignItems: "center", fontSize: 14 }}>
        <input type="checkbox" checked={varies} onChange={(e) => setVaries(e.target.checked)} />
        The amount varies
      </label>
      <Field label="How often">
        {(id) => (
          <select id={id} className="field" value={rhythm} onChange={(e) => setRhythm(e.target.value as Rhythm)}>
            {RHYTHMS.map(([r, label]) => (
              <option key={r} value={r}>
                {label}
              </option>
            ))}
          </select>
        )}
      </Field>
      {rhythm === "days" && (
        <Field label="Every how many days">{(id) => <input id={id} className="field" inputMode="numeric" value={everyDays} onChange={(e) => setEveryDays(e.target.value)} />}</Field>
      )}
      {rhythm !== "weekly" && rhythm !== "days" && (
        <Field label="Day of the month">{(id) => <input id={id} className="field" inputMode="numeric" value={day} onChange={(e) => setDay(e.target.value.replace(/\D/g, "").slice(0, 2))} />}</Field>
      )}
      <Field label="Next due">{(id) => <input id={id} className="field" type="date" value={next} onChange={(e) => setNext(e.target.value)} />}</Field>
      <Field label="Category">{(id) => <CategorySelect id={id} categories={categories} value={category} onChange={setCategory} />}</Field>
      {err && <ErrorBox message={err} />}
      <div style={{ display: "flex", gap: 10 }}>
        <button type="submit" className="btnp" disabled={busy || !name.trim()}>
          {busy ? "Saving…" : "Save"}
        </button>
        <button type="button" className="btns" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

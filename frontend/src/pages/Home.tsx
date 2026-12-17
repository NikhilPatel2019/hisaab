import { useState } from "react";

import { client, type Dashboard, type DocStats, type Flag, type NeedItem, ok, type Upcoming } from "../api/client";
import { BarChart, LineChart } from "../components/Charts";
import { Amount, Chip, Delta, Empty, ErrorBox, Loading, PageHead } from "../components/ui";
import { compact, longDate, money, monthLabel, shortDate } from "../format";
import { useAsync } from "../hooks";
import { Link, navigate } from "../router";

function greeting(): string {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

export function Home() {
  const [range, setRange] = useState<6 | 12>(12);
  const dash = useAsync(() => ok(client.GET("/api/dashboard", { params: { query: { months: 12 } } })), []);
  const docs = useAsync(() => ok(client.GET("/api/documents/stats")), []);
  const sync = useAsync(() => ok(client.GET("/api/sync")), []);

  if (dash.error) return <ErrorBox message={dash.error} onRetry={dash.reload} />;
  if (!dash.data) return <Loading />;
  const d = dash.data;
  if (!d.has_data) return <Welcome onLoaded={dash.reload} />;

  const series = d.series.slice(-range);
  const flows = d.cashflow.slice(-6);
  const owed = d.groups.filter((g) => g.total_paise < 0);

  return (
    <>
      <PageHead
        cap={longDate(d.as_of)}
        title={greeting()}
        actions={
          <>
            <Link href="/transactions?new=1" className="btns">
              Add a transaction
            </Link>
            <Link href="/import" className="btnp">
              Import a statement
            </Link>
          </>
        }
      />

      <div className="grid">
        <section className="hero s8" aria-labelledby="nw" style={{ display: "flex", flexDirection: "column", gap: 18 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap" }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <span id="nw" className="cap">
                Net worth
              </span>
              <span className="d n" style={{ fontSize: 56, fontWeight: 800, letterSpacing: -2, lineHeight: 1 }}>
                {money(d.net_worth_paise, { exact: false })}
              </span>
              <Delta paise={d.change_this_month_paise} suffix="this month" />
            </div>
            <div className="seg" role="group" aria-label="Range">
              {([6, 12] as const).map((r) => (
                <button key={r} type="button" aria-pressed={range === r} onClick={() => setRange(r)}>
                  {r === 6 ? "6M" : "1Y"}
                </button>
              ))}
            </div>
          </div>
          <LineChart
            labels={series.map((p) => monthLabel(p.on.slice(0, 7)))}
            tipTitle={(i) => (i === series.length - 1 ? `Today, ${shortDate(series[i].on)}` : shortDate(series[i].on))}
            series={[{ label: "Net worth", color: "var(--acc)", area: true, values: series.map((p) => p.net_worth_paise) }]}
            format={(v) => money(v, { exact: false })}
            axisFormat={compact}
            ariaLabel={`Net worth over the last ${series.length} months, now ${money(d.net_worth_paise)}`}
          />
        </section>

        <NeedsYou d={d} docs={docs.data} sync={sync.data?.needs_you} />

        <TaxCard />

        {(d.flags ?? []).length > 0 && <Flags flags={d.flags ?? []} />}

        <div className="s12" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))", gap: 20 }}>
          {d.groups.map((g) => (
            <Link key={g.key} href="/accounts" className="card row-link" style={{ display: "flex", flexDirection: "column", gap: 8, alignItems: "flex-start", borderBottom: "1px solid var(--line)" }}>
              <span className="cap">{g.total_paise < 0 ? `${g.label} owed` : g.label}</span>
              <span className="d n" style={{ fontSize: 28, fontWeight: 800 }}>
                {money(Math.abs(g.total_paise), { exact: false })}
              </span>
              <span className="sub">
                {g.accounts} account{g.accounts === 1 ? "" : "s"}
              </span>
            </Link>
          ))}
        </div>

        <section className="card s7" aria-labelledby="pace" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
            <h2 id="pace" className="d h2">
              {monthLabel(d.as_of.slice(0, 7), true)} so far
            </h2>
            <Link href="/spending" className="lnk">
              See spending
            </Link>
          </div>
          <div style={{ display: "flex", alignItems: "baseline", gap: 10, flexWrap: "wrap" }}>
            <span className="d n" style={{ fontSize: 34, fontWeight: 800 }}>
              {money(d.month_spent_paise, { exact: false })}
            </span>
            <span className="sub" style={{ fontSize: 14 }}>
              spent · {money(d.last_month_same_day_paise, { exact: false })} by this day last month
            </span>
          </div>
          <LineChart
            height={170}
            labels={d.pace.map((p) => String(p.day))}
            tipTitle={(i) => `Day ${d.pace[i].day}`}
            series={[
              { label: "This month", color: "var(--acc)", values: d.pace.map((p) => p.this_month_paise ?? null) },
              { label: "Last month", color: "var(--ink4)", dashed: true, values: d.pace.map((p) => p.last_month_paise ?? null) },
            ]}
            format={(v) => money(v, { exact: false })}
            axisFormat={compact}
            ariaLabel="Spending so far this month compared with last month, day by day"
          />
        </section>

        <section className="card s5" aria-labelledby="where">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginBottom: 12 }}>
            <h2 id="where" className="d h2">
              Where it went this month
            </h2>
            <Link href="/spending" className="lnk">
              Spending
            </Link>
          </div>
          {d.top_categories.length === 0 && <p className="sub">No spending yet this month.</p>}
          {d.top_categories.map((c) => {
            const max = d.top_categories[0].spent_paise || 1;
            const unsorted = c.category_id === null || c.category_id === undefined;
            return (
              <Link key={c.name} href={unsorted ? "/sort" : "/spending"} className="row-link" style={{ gridTemplateColumns: "minmax(0,1fr) auto", padding: "10px 4px", borderBottom: "1px solid var(--sep)" }}>
                <span style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <span style={{ fontSize: 14, fontWeight: 500 }}>{c.name}</span>
                  <span style={{ height: 6, borderRadius: 999, background: "var(--well)" }}>
                    <span style={{ display: "block", height: 6, borderRadius: 999, width: `${(c.spent_paise / max) * 100}%`, background: c.category_id ? "var(--acc)" : "var(--warn)" }} />
                  </span>
                </span>
                <span className="n" style={{ fontWeight: 600 }}>
                  {money(c.spent_paise, { exact: false })}
                </span>
              </Link>
            );
          })}
        </section>

        {d.upcoming && <UpcomingCard u={d.upcoming} />}

        <section className="card s6" aria-labelledby="recent">
          <h2 id="recent" className="d h2" style={{ marginBottom: 8 }}>
            Latest
          </h2>
          {d.recent.map((t) => (
            <div key={t.id} style={{ display: "grid", gridTemplateColumns: "minmax(0,1fr) auto", gap: 12, alignItems: "center", padding: "10px 0", borderBottom: "1px solid var(--sep)" }}>
              <span style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
                <span style={{ fontSize: 14, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t.payee || t.description}</span>
                <span className="sub">
                  {shortDate(t.posted_on)} · {t.category ?? "Not sorted yet"}
                </span>
              </span>
              <Amount paise={t.amount_paise} />
            </div>
          ))}
        </section>

        <section className="card s12" aria-labelledby="flow" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <h2 id="flow" className="d h2">
            Money in and out
          </h2>
          <BarChart
            labels={flows.map((m) => monthLabel(m.month))}
            tipTitle={(i) => monthLabel(flows[i].month, true)}
            series={[
              { label: "Income", color: "var(--c1)", values: flows.map((m) => m.income_paise) },
              { label: "Spent", color: "var(--c2)", values: flows.map((m) => m.spent_paise) },
              { label: "Invested", color: "var(--c3)", values: flows.map((m) => m.invested_paise) },
            ]}
            format={(v) => money(v, { exact: false })}
            axisFormat={compact}
            ariaLabel="Income, spending and investing for the last six months"
          />
          <span className="sub">Transfers between your own accounts and card bill payments aren’t counted twice.</span>
        </section>

        {owed.length > 0 && <span className="sub s12">Card balances are what you owe now; they aren’t losses.</span>}
      </div>
    </>
  );
}

const SYNC_SUB: Record<NeedItem["kind"], string> = {
  login: "Zerodha asks for a login once a day.",
  secret: "Check the keys in Settings.",
  link: "Pick which demat account it is, so nothing is counted twice.",
  subscription: "Renew the broker’s API plan, or pause the connection.",
  failed_run: "See what happened in Settings.",
  statement_mismatch: "Its rows don’t reach its own totals. Look before posting it.",
  statement_needs_account: "Pick its account once; next month’s goes there by itself.",
  statement_ambiguous: "Say whether those rows are already in your ledger.",
  statement_scan: "Scans can’t be read. Download the e-statement instead.",
  statement_differs: "The ledger and the statement disagree on its last day.",
  tax_units: "A bonus, split or missing year of trades. See the checks on the Tax page.",
  tax_sip: "Money went to a SIP but no fund units turned up.",
};

/** Tax on Home: from January to March (harvest and the 15 March instalment), or whenever the
 *  estimate is missing something. Otherwise it stays out of the way. */
function TaxCard() {
  const s = useAsync(() => ok(client.GET("/api/tax/summary")), []);
  const d = s.data;
  if (!d) return null;
  const month = new Date().getMonth() + 1;
  const season = month >= 1 && month <= 3;
  if (!season && d.missing.length === 0) return null;
  const chosen = d.regimes.find((r) => r.regime === d.chosen);
  const n = d.next_instalment;
  return (
    <section className="card s6 stack" aria-labelledby="home-tax">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h2 id="home-tax" className="d h2">
          Tax {d.year}
        </h2>
        <Link href="/tax" className="sub">
          Open
        </Link>
      </div>
      <span className="d n" style={{ fontSize: 28, fontWeight: 800 }}>
        {money(chosen?.total_paise ?? 0, { exact: false })}
      </span>
      <span className="sub">
        Estimated, {d.chosen} regime · {money(d.to_pay_paise, { exact: false })} still to pay
      </span>
      {season && d.gains.exemption_left_paise > 0 && (
        <span className="body">
          {money(d.gains.exemption_left_paise, { exact: false })} of tax-free long-term gain left before 31 March.
        </span>
      )}
      {n && (
        <Chip tone="warn" style={{ alignSelf: "flex-start" }}>
          {money(n.short_paise, { exact: false })} advance tax by {shortDate(n.due)}
        </Chip>
      )}
      {d.missing.slice(0, 2).map((m) => (
        <span key={m.key} className="sub">
          Missing: {m.title}
        </span>
      ))}
    </section>
  );
}

function NeedsYou({ d, docs, sync }: { d: Dashboard; docs?: DocStats; sync?: NeedItem[] }) {
  const items: { href: string; title: string; sub: string; tone: "acc" | "warn" }[] = [];
  for (const n of sync ?? []) items.push({ href: n.href, title: n.title, sub: SYNC_SUB[n.kind], tone: "warn" });
  const waiting = docs ? docs.needs_password + docs.needs_review : 0;
  if (docs && waiting > 0)
    items.push({
      href: "/postbox?f=need",
      title: `${waiting} statement${waiting === 1 ? "" : "s"} in the postbox`,
      sub: docs.needs_password
        ? `${docs.needs_password} locked: add a password once and they open.`
        : `Tell us what ${waiting === 1 ? "it is" : "they are"}; we’ll remember.`,
      tone: "warn",
    });
  if (d.uncategorised > 0)
    items.push({
      href: "/sort",
      title: `Sort ${d.uncategorised} transaction${d.uncategorised === 1 ? "" : "s"}`,
      sub: "Grouped by payee: one pick sorts every row from it, now and later.",
      tone: "acc",
    });
  for (const a of d.stale_accounts.slice(0, 3))
    items.push({
      href: `/accounts/${a.id}`,
      title: `Update ${a.name}`,
      sub: a.last_update ? `Last value from ${shortDate(a.last_update)}.` : "No value recorded yet.",
      tone: "warn",
    });
  return (
    <section className="card s4" aria-labelledby="ny" style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
        <h2 id="ny" className="d h2">
          Needs you
        </h2>
        <Chip>{items.length}</Chip>
      </div>
      {items.length === 0 && <p className="body">All clear. Nothing waiting.</p>}
      {items.map((it) => (
        <Link key={it.href + it.title} href={it.href} className="row-link" style={{ gridTemplateColumns: "10px minmax(0,1fr)", padding: "12px 8px", margin: "0 -8px", borderRadius: 12, borderBottom: "none" }}>
          <span style={{ width: 10, height: 10, borderRadius: 999, background: it.tone === "warn" ? "var(--warn)" : "var(--acc)" }} />
          <span style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <span style={{ fontSize: 15, fontWeight: 600 }}>{it.title}</span>
            <span className="sub">{it.sub}</span>
          </span>
        </Link>
      ))}
    </section>
  );
}

function Welcome({ onLoaded }: { onLoaded: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  async function loadDemo() {
    setBusy(true);
    try {
      await ok(client.POST("/api/demo"));
      onLoaded();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }
  return (
    <div className="stack">
      <PageHead cap="Welcome" title="Let’s set up your books" />
      <Empty
        title="Your money stays home."
        actions={
          <>
            <button type="button" className="btnp" onClick={() => navigate("/accounts?new=1")}>
              Add your first account
            </button>
            <Link href="/import" className="btns">
              Import a CSV
            </Link>
            <button type="button" className="btns" disabled={busy} onClick={loadDemo}>
              {busy ? "Loading…" : "Look around with demo data"}
            </button>
          </>
        }
      >
        Add the accounts you have — banks, cards, investments, EPF — then bring in transactions from a CSV export,
        or type them in. Demo data is a made-up household you can remove in one click from Settings.
      </Empty>
      {err && <ErrorBox message={err} />}
    </div>
  );
}

function UpcomingCard({ u }: { u: Upcoming }) {
  const shown = u.items.slice(0, 8);
  const state: Record<string, { text: string; tone: "up" | "warn" | "down" | "plain" }> = {
    missed: { text: "missed", tone: "warn" },
    unpaid: { text: "unpaid", tone: "warn" },
    part_paid: { text: "part paid", tone: "warn" },
    paid: { text: "paid", tone: "up" },
    nothing_due: { text: "nothing due", tone: "plain" },
  };
  return (
    <section className="card s6" aria-labelledby="upc" style={{ display: "flex", flexDirection: "column" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 12, marginBottom: 4 }}>
        <h2 id="upc" className="d h2">
          Upcoming {u.days} days
        </h2>
        <Link href="/recurring" className="lnk">
          Recurring
        </Link>
      </div>
      <span className="sub" style={{ marginBottom: 8 }}>
        {money(u.out_paise, { exact: false })} going out{u.in_paise > 0 ? ` · ${money(u.in_paise, { exact: false })} coming in` : ""}
      </span>
      {u.items.length === 0 && (
        <p className="body">
          Nothing scheduled. Confirm recurring payments on the <Link href="/recurring" className="lnk">Recurring</Link> page and they show here.
        </p>
      )}
      {shown.map((it) => {
        const st = state[it.state];
        const href = it.source === "card" ? `/accounts/${it.account_id}` : `/recurring?series=${it.series_id}`;
        return (
          <Link key={`${it.source}-${it.series_id ?? it.account_id}-${it.due_on}`} href={href} className="row-link" style={{ gridTemplateColumns: "84px minmax(0,1fr) auto", padding: "10px 4px", borderBottom: "1px solid var(--sep)", alignItems: "center" }}>
            <span className="n sub" style={{ whiteSpace: "nowrap" }}>
              {shortDate(it.due_on)}
            </span>
            <span style={{ display: "flex", gap: 8, alignItems: "center", minWidth: 0, flexWrap: "wrap" }}>
              <span style={{ fontSize: 14, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{it.name}</span>
              {st && <Chip tone={st.tone}>{st.text}</Chip>}
            </span>
            <span className="n" style={{ fontWeight: 600, color: it.direction === "in" ? "var(--up)" : "var(--ink)", whiteSpace: "nowrap" }}>
              {it.direction === "in" ? "+" : ""}
              {it.varies ? "~" : ""}
              {money(it.amount_paise, { exact: false })}
            </span>
          </Link>
        );
      })}
      {u.items.length > shown.length && (
        <Link href="/recurring" className="lnk" style={{ marginTop: 8, fontSize: 13 }}>
          {u.items.length - shown.length} more
        </Link>
      )}
    </section>
  );
}

/** One line per thing that changed or didn't happen: a missed SIP, a new price, an unpaid card bill. */
function Flags({ flags }: { flags: Flag[] }) {
  return (
    <div className="s12" role="list" aria-label="Recurring payments to look at" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {flags.map((f) => (
        <Link
          key={`${f.kind}-${f.series_id ?? f.account_id}`}
          role="listitem"
          href={f.href}
          className="card row-link"
          style={{ gridTemplateColumns: "10px minmax(0,1fr) auto", padding: "10px 16px", alignItems: "center", borderBottom: "1px solid var(--line)" }}
        >
          <span style={{ width: 10, height: 10, borderRadius: 999, background: f.kind === "price_changed" || f.kind === "continues" ? "var(--acc)" : "var(--warn)" }} />
          <span style={{ fontSize: 14 }}>{f.text}</span>
          <span className="lnk" style={{ fontSize: 13 }}>
            Look
          </span>
        </Link>
      ))}
    </div>
  );
}

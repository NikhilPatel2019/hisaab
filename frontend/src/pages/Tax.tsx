import { Fragment, useState } from "react";

import { client, ok, type S } from "../api/client";
import { Chip, Empty, ErrorBox, Loading, PageHead } from "../components/ui";
import { money, shortDate } from "../format";
import { useAsync } from "../hooks";
import { unitsLabel } from "../invest";
import { Link, navigate, useLocation } from "../router";

type Summary = S["SummaryOut"];
type Regime = S["RegimeOut"];
type Sale = S["SaleOut"];
type Held = S["HeldOut"];

const REGIME: Record<string, string> = { new: "New regime", old: "Old regime" };
const PAY_KIND: Record<string, string> = {
  tds: "TDS",
  advance_tax: "Advance tax",
  self_assessment: "Self-assessment",
};

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

function Money({ paise, signed = false }: { paise: number; signed?: boolean }) {
  return (
    <span className="n" style={{ color: signed && paise < 0 ? "var(--down-ink)" : undefined }}>
      {money(paise, { exact: false })}
    </span>
  );
}

function Gain({ paise }: { paise: number | null | undefined }) {
  if (paise === null || paise === undefined) return <span className="sub">—</span>;
  return (
    <span className="n" style={{ fontWeight: 600, color: paise >= 0 ? "var(--up)" : "var(--down-ink)" }}>
      {paise > 0 ? "+" : ""}
      {money(paise, { exact: false })}
    </span>
  );
}

function Term({ term }: { term: string | null | undefined }) {
  if (!term) return <Chip>unknown</Chip>;
  return <Chip tone={term === "long" ? "up" : "warn"}>{term === "long" ? "Long term" : "Short term"}</Chip>;
}

export function Tax() {
  const { query } = useLocation();
  const year = query.get("year") ?? undefined;
  const s = useAsync(() => ok(client.GET("/api/tax/summary", { params: { query: { year } } })), [year]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function recalc() {
    setBusy(true);
    setErr(null);
    try {
      await ok(client.POST("/api/tax/refresh", { params: { query: { wait: true } } }));
      s.reload();
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  }

  if (s.error) return <ErrorBox message={s.error} onRetry={s.reload} />;
  if (!s.data) return <Loading />;
  const d = s.data;
  const chosen = d.regimes.find((r) => r.regime === d.chosen)!;
  const other = d.regimes.find((r) => r.regime !== d.chosen)!;

  return (
    <>
      <PageHead
        cap={`Tax · ${d.year}`}
        title={`Estimated tax ${money(chosen.total_paise, { exact: false })}`}
        sub={
          <>
            {REGIME[d.chosen]}
            {d.regime_pref === "auto" ? " (cheaper)" : " (your choice)"}; the {REGIME[other.regime].toLowerCase()} would be{" "}
            {money(other.total_paise, { exact: false })}
            {d.saving_paise > 0 ? `, ${money(d.saving_paise, { exact: false })} more` : ""}. Nothing is filed or paid
            from here.
          </>
        }
        actions={
          <>
            <select
              className="field sm"
              aria-label="Tax year"
              value={d.year}
              onChange={(e) => navigate(`/tax?year=${e.target.value}`)}
            >
              {d.years.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
            <a className="btns" href={`/api/tax/export?year=${d.year}`} download>
              Gains CSV
            </a>
            <button type="button" className="btns" disabled={busy} onClick={recalc}>
              {busy ? "Working…" : "Work out again"}
            </button>
          </>
        }
      />
      {err && <ErrorBox message={err} />}
      {d.notes.length > 0 && (
        <p className="sub" style={{ margin: 0 }}>
          {d.notes.join(" ")}
        </p>
      )}
      <div className="grid">
        <PayCard d={d} chosen={chosen} />
        <MissingCard d={d} />
        <RegimesCard d={d} />
        <GainsCard d={d} />
        <Realised year={d.year} />
        <HarvestCard year={d.year} />
        <Unrealised year={d.year} />
        <ChecksCard year={d.year} />
      </div>
    </>
  );
}

function PayCard({ d, chosen }: { d: Summary; chosen: Regime }) {
  const n = d.next_instalment;
  return (
    <section className="card s8 stack" aria-labelledby="tax-pay">
      <h2 id="tax-pay" className="d h2">
        Paid and to pay
      </h2>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 16 }}>
        {(
          [
            ["Tax for the year", chosen.total_paise],
            ["TDS", d.tds_paise],
            ["Paid", d.paid_paise],
            ["Still to pay", d.to_pay_paise],
          ] as const
        ).map(([label, v]) => (
          <div key={label} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="cap">{label}</span>
            <span className="d n" style={{ fontSize: 24, fontWeight: 800 }}>
              {money(v, { exact: false })}
            </span>
          </div>
        ))}
      </div>
      {d.advance_applies && n ? (
        <Chip tone="warn" style={{ alignSelf: "flex-start", whiteSpace: "normal" }}>
          Next advance-tax instalment: {money(n.short_paise, { exact: false })} by {shortDate(n.due)} ({n.cumulative_pct}% of the
          year&apos;s tax after TDS, less what you&apos;ve paid)
        </Chip>
      ) : (
        <span className="sub">
          {d.advance_applies
            ? "Advance tax is up to date for the instalments so far."
            : "No advance tax due: tax after TDS is under ₹10,000 (or you're a senior with no business income)."}
        </span>
      )}
      {d.advance_applies && (
        <table className="tbl" aria-label="Advance tax instalments">
          <thead>
            <tr>
              <th>Due</th>
              <th className="num">By then</th>
              <th className="num">Paid by then</th>
              <th className="num">Short</th>
            </tr>
          </thead>
          <tbody>
            {d.instalments.map((i) => (
              <tr key={i.due}>
                <td>
                  {shortDate(i.due)} <span className="sub">· {i.cumulative_pct}%</span>
                </td>
                <td className="num">
                  <Money paise={i.due_paise} />
                </td>
                <td className="num">
                  <Money paise={i.paid_paise} />
                </td>
                <td className="num">{i.short_paise ? <Money paise={i.short_paise} /> : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {d.payments.length > 0 && (
        <div className="sub">
          {d.payments.map((p, i) => (
            <span key={i}>
              {i > 0 && " · "}
              {PAY_KIND[p.kind] ?? p.kind} {money(p.amount_paise, { exact: false })}
              {p.on ? ` on ${shortDate(p.on)}` : ""}
              {p.source === "ledger" ? " (from your ledger)" : ""}
            </span>
          ))}
        </div>
      )}
      <Link href="/settings#tax" className="sub">
        Add salary from Form 16, TDS, payments and deductions in Settings → Tax
      </Link>
    </section>
  );
}

function MissingCard({ d }: { d: Summary }) {
  return (
    <section className="card s4 stack" aria-labelledby="tax-missing">
      <h2 id="tax-missing" className="d h2">
        Missing data <span className="sub">{d.missing.length}</span>
      </h2>
      {d.missing.length === 0 && <p className="body">Nothing missing that hisaab knows of.</p>}
      {d.missing.map((m) => (
        <div key={m.key} style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          <span style={{ fontWeight: 600 }}>{m.title}</span>
          <span className="sub">{m.how}</span>
        </div>
      ))}
    </section>
  );
}

function RegimesCard({ d }: { d: Summary }) {
  return (
    <section className="card s12" aria-labelledby="tax-regimes">
      <h2 id="tax-regimes" className="d h2" style={{ marginBottom: 12 }}>
        Both regimes, worked out
      </h2>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 24 }}>
        {d.regimes.map((r) => (
          <div key={r.regime} style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <span style={{ fontWeight: 700 }}>{REGIME[r.regime]}</span>
              {r.regime === d.chosen && <Chip tone="acc">used</Chip>}
            </div>
            {r.lines.map((l, i) => (
              <div key={i} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                <span className="sub">{l.label}</span>
                <Money paise={l.amount_paise} signed />
              </div>
            ))}
            <div style={{ borderTop: "1px solid var(--line)", margin: "4px 0" }} />
            {(
              [
                ["Taxable income", r.taxable_income_paise],
                ["Tax at slab rates", r.slab_tax_paise],
                ["Tax on special-rate gains", r.special_tax_paise],
                ["Rebate / relief", -r.rebate_paise],
                ["Surcharge", r.surcharge_paise],
                ["Health and education cess", r.cess_paise],
              ] as const
            )
              .filter(([, v]) => v !== 0)
              .map(([label, v]) => (
                <div key={label} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
                  <span className="sub">{label}</span>
                  <Money paise={v} signed />
                </div>
              ))}
            <div style={{ display: "flex", justifyContent: "space-between", fontWeight: 700 }}>
              <span>Tax</span>
              <Money paise={r.total_paise} />
            </div>
            {r.notes.map((n) => (
              <span key={n} className="sub" style={{ fontSize: 12 }}>
                {n}
              </span>
            ))}
          </div>
        ))}
      </div>
      <p className="sub" style={{ marginBottom: 0 }}>
        Salary {d.salary_source === "form16" ? "from Form 16" : d.salary_source === "ledger" ? "is take-home plus TDS you entered" : "not found"};
        interest, dividends and other income from your ledger&apos;s categories.
      </p>
    </section>
  );
}

function GainsCard({ d }: { d: Summary }) {
  const g = d.gains;
  return (
    <section className="card s12 stack" aria-labelledby="tax-gains">
      <h2 id="tax-gains" className="d h2">
        Capital gains this year
      </h2>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 16 }}>
        {(
          [
            ["Short-term gains", g.short_paise],
            ["Long-term gains", g.long_paise],
            ["Losses", g.losses_paise],
            ["Tax-free long-term left", g.exemption_left_paise],
          ] as const
        ).map(([label, v]) => (
          <div key={label} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="cap">{label}</span>
            <span className="d n" style={{ fontSize: 22, fontWeight: 800 }}>
              {money(v, { exact: false })}
            </span>
          </div>
        ))}
      </div>
      {g.set_off.length > 0 && (
        <span className="sub">
          {g.set_off.map((l) => `${l.label} ${money(l.amount_paise, { exact: false })}`).join(" · ")}
        </span>
      )}
      {(g.carry_st_paise > 0 || g.carry_lt_paise > 0) && (
        <Chip tone="acc" style={{ alignSelf: "flex-start" }}>
          Losses to carry forward (8 years, if you file on time): short term {money(g.carry_st_paise, { exact: false })}, long
          term {money(g.carry_lt_paise, { exact: false })}
        </Chip>
      )}
    </section>
  );
}

function Realised({ year }: { year: string }) {
  const g = useAsync(() => ok(client.GET("/api/tax/gains", { params: { query: { year, kind: "realised" } } })), [year]);
  const [open, setOpen] = useState<number | null>(null);
  if (g.error) return <ErrorBox message={g.error} onRetry={g.reload} />;
  if (!g.data) return <Loading />;
  const sales = g.data.sales;
  return (
    <section className="card s12" aria-labelledby="tax-sales" style={{ padding: "24px 28px" }}>
      <h2 id="tax-sales" className="d h2" style={{ marginBottom: 12 }}>
        Sales <span className="sub">{sales.length}</span>
      </h2>
      {sales.length === 0 ? (
        <p className="body">No sales in {year}.</p>
      ) : (
        <table className="tbl" aria-label="Sales this year">
          <thead>
            <tr>
              <th>Sold</th>
              <th className="hide-sm">On</th>
              <th className="num hide-sm">Units</th>
              <th className="num hide-sm">Sale value</th>
              <th className="num hide-sm">Cost</th>
              <th className="num">Gain</th>
              <th>Term</th>
            </tr>
          </thead>
          <tbody>
            {sales.map((s) => (
              <Fragment key={s.id}>
                <tr onClick={() => setOpen(open === s.id ? null : s.id)} style={{ cursor: "pointer" }}>
                  <td>
                    <button type="button" className="sr-only" aria-expanded={open === s.id}>
                      Show lots
                    </button>
                    <div style={{ fontWeight: 500 }}>{s.name}</div>
                    <div className="sub" style={{ fontSize: 12 }}>
                      {s.class_label} · {s.account}
                      {s.notes.length > 0 && <> · {s.notes.join(", ")}</>}
                    </div>
                  </td>
                  <td className="hide-sm">{shortDate(s.sell_date)}</td>
                  <td className="num hide-sm">{unitsLabel(s.units)}</td>
                  <td className="num hide-sm">
                    <Money paise={s.sale_paise} />
                  </td>
                  <td className="num hide-sm">
                    <Money paise={s.cost_paise} />
                  </td>
                  <td className="num">
                    <Gain paise={s.gain_paise} />
                  </td>
                  <td>
                    {s.terms.map((t) => (
                      <Term key={t} term={t} />
                    ))}
                  </td>
                </tr>
                {open === s.id && (
                  <tr>
                    <td colSpan={7}>
                      <SaleLots s={s} />
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function SaleLots({ s }: { s: Sale }) {
  return (
    <table className="tbl" aria-label={`Lots used by the sale of ${s.name}`} style={{ background: "var(--well)", borderRadius: 12 }}>
      <thead>
        <tr>
          <th>Bought</th>
          <th className="num">Units</th>
          <th className="num">Held</th>
          <th className="num">Cost</th>
          <th className="num">Sale</th>
          <th className="num hide-sm">Charges</th>
          <th className="num">Gain</th>
          <th>Rate</th>
        </tr>
      </thead>
      <tbody>
        {s.lots.map((l, i) => (
          <tr key={i}>
            <td>{l.buy_date ? shortDate(l.buy_date) : <Chip tone="warn">no purchase found</Chip>}</td>
            <td className="num">{unitsLabel(l.units)}</td>
            <td className="num">{l.holding_days !== null && l.holding_days !== undefined ? `${l.holding_days} days` : "—"}</td>
            <td className="num">
              <Money paise={l.cost_paise ?? 0} />
            </td>
            <td className="num">
              <Money paise={l.sale_paise ?? 0} />
            </td>
            <td className="num hide-sm">
              <Money paise={l.charges_paise ?? 0} />
              {(l.stt_paise ?? 0) > 0 && <div className="sub" style={{ fontSize: 12 }}>STT {money(l.stt_paise ?? 0)} (not deducted)</div>}
            </td>
            <td className="num">
              <Gain paise={l.gain_paise} />
            </td>
            <td>
              <Term term={l.term} />{" "}
              <span className="sub">
                {l.rate}
                {l.section && l.section !== "slab" ? ` · s.${l.section}` : ""}
              </span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function HarvestCard({ year }: { year: string }) {
  const h = useAsync(() => ok(client.GET("/api/tax/harvest", { params: { query: { year } } })), [year]);
  if (h.error) return <ErrorBox message={h.error} onRetry={h.reload} />;
  if (!h.data) return <Loading />;
  const d = h.data;
  return (
    <section className="card s12 stack" aria-labelledby="tax-harvest">
      <h2 id="tax-harvest" className="d h2">
        Harvest
      </h2>
      <span className="body">
        {money(d.left_paise, { exact: false })} of tax-free long-term equity gain left in {d.year} (of{" "}
        {money(d.exemption_paise, { exact: false })}).
        {d.in_year ? " It's lost on 31 March if unused: selling and buying back resets your cost upward for free." : ""}
      </span>
      {d.in_year && d.picks.length > 0 && (
        <>
          <span className="cap">Lots that would use it (oldest first, as FIFO sells them)</span>
          {d.picks.map((p) => (
            <div key={`${p.account_id}-${p.instrument_id}`} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
              <span>
                Sell {unitsLabel(p.units)} {p.name} <span className="sub">· {p.account}</span>
              </span>
              <Gain paise={p.gain_paise} />
            </div>
          ))}
        </>
      )}
      {d.soon.length > 0 && (
        <>
          <span className="cap">Turning long term in the next 60 days</span>
          {d.soon.map((x, i) => (
            <div key={i} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
              <span>
                {x.name} ({unitsLabel(x.units)} units): wait {x.days} days, till {shortDate(x.long_term_on)}
              </span>
              <span className="sub">saves about {money(x.saves_paise, { exact: false })}</span>
            </div>
          ))}
        </>
      )}
      {d.losses.length > 0 && (
        <>
          <span className="cap">Losses you could book</span>
          {d.losses.slice(0, 8).map((x, i) => (
            <div key={i} style={{ display: "flex", justifyContent: "space-between", gap: 12 }}>
              <span>
                {x.name} ({unitsLabel(x.units)} units{x.buy_date ? `, bought ${shortDate(x.buy_date)}` : ""}){" "}
                <Term term={x.term} />
              </span>
              <Gain paise={-x.loss_paise} />
            </div>
          ))}
        </>
      )}
      <span className="sub">Suggestions only: hisaab can&apos;t place orders.</span>
    </section>
  );
}

function Unrealised({ year }: { year: string }) {
  const g = useAsync(() => ok(client.GET("/api/tax/gains", { params: { query: { year, kind: "unrealised" } } })), [year]);
  if (g.error) return <ErrorBox message={g.error} onRetry={g.reload} />;
  if (!g.data) return <Loading />;
  const held: Held[] = g.data.held;
  return (
    <section className="card s12" aria-labelledby="tax-held" style={{ padding: "24px 28px" }}>
      <h2 id="tax-held" className="d h2" style={{ marginBottom: 12 }}>
        Still held <span className="sub">{held.length}</span>
      </h2>
      {held.length === 0 ? (
        <Empty title="No lots yet">Holdings appear here once their trades or fund transactions are in.</Empty>
      ) : (
        <table className="tbl" aria-label="Gains in what you hold">
          <thead>
            <tr>
              <th>Holding</th>
              <th className="num hide-sm">Cost</th>
              <th className="num">Worth now</th>
              <th className="num">Short-term gain</th>
              <th className="num">Long-term gain</th>
              <th className="hide-sm">Next long term</th>
            </tr>
          </thead>
          <tbody>
            {held.map((h) => (
              <tr key={`${h.account_id}-${h.instrument_id}`}>
                <td>
                  <div style={{ fontWeight: 500 }}>{h.name}</div>
                  <div className="sub" style={{ fontSize: 12 }}>
                    {h.class_label} · {h.lots.length} lot{h.lots.length === 1 ? "" : "s"}
                    {h.approximate && " · approximate"}
                  </div>
                </td>
                <td className="num hide-sm">{h.cost_paise === null || h.cost_paise === undefined ? "—" : <Money paise={h.cost_paise} />}</td>
                <td className="num">
                  <Money paise={h.value_paise} />
                </td>
                <td className="num">{h.approximate ? "—" : <Gain paise={h.short_gain_paise} />}</td>
                <td className="num">{h.approximate ? "—" : <Gain paise={h.long_gain_paise} />}</td>
                <td className="hide-sm">{h.next_long_term_on ? shortDate(h.next_long_term_on) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

function ChecksCard({ year }: { year: string }) {
  const c = useAsync(() => ok(client.GET("/api/tax/checks", { params: { query: { year } } })), [year]);
  if (c.error) return <ErrorBox message={c.error} onRetry={c.reload} />;
  if (!c.data) return <Loading />;
  const d = c.data;
  const crossBad = (d.crosscheck ?? []).filter((r) => !r.ok);
  return (
    <section id="checks" className="card s12 stack" aria-labelledby="tax-checks">
      <h2 id="tax-checks" className="d h2">
        Checks
      </h2>
      <span className="sub">{d.at ? `Last run ${shortDate(d.at.slice(0, 10))}.` : "Not run yet: use “Work out again”."}</span>
      <span style={{ fontWeight: 600 }}>
        Units: {d.mismatches.length === 0 ? "every holding with trades adds up." : `${d.mismatches.length} don't add up.`}
      </span>
      {d.mismatches.map((m) => (
        <div key={`${m.account_id}-${m.instrument_id}`} className="sub">
          {m.name}: {m.account} shows {m.held} on {shortDate(m.as_of)}, trades add up to {m.traded}. {m.hint}
        </div>
      ))}
      {d.no_trades > 0 && <span className="sub">{d.no_trades} holdings have no trades yet: their lots are approximate.</span>}
      <span style={{ fontWeight: 600 }}>
        SIPs: {d.sip_matched} of {d.sip_total} debits matched to fund units
        {d.sip_unchecked ? `, ${d.sip_unchecked} not checkable yet (no fund data for their dates)` : ""}.
      </span>
      {d.sip_flags.slice(0, 12).map((f) => (
        <Link key={f.transaction_id} href={`/transactions?from=${f.on}&to=${f.on}`} className="sub">
          {shortDate(f.on)} · {money(f.amount_paise)} · {f.text}
        </Link>
      ))}
      {d.crosscheck === null || d.crosscheck === undefined ? (
        <span className="sub">No broker Tax P&amp;L for {year} to cross-check with.</span>
      ) : (
        <span style={{ fontWeight: 600 }}>
          Broker&apos;s Tax P&amp;L: {d.crosscheck.length - crossBad.length} of {d.crosscheck.length} sales match within ₹1.
        </span>
      )}
      {crossBad.map((r) => (
        <div key={`${r.symbol}-${r.sell_date}`} className="sub">
          {r.symbol} sold {shortDate(r.sell_date)}: broker {r.broker_units} units, {money(r.broker_sell_paise)} / hisaab{" "}
          {r.our_units} units, {money(r.our_sell_paise)}. {r.reason}
        </div>
      ))}
      {d.issues.slice(0, 12).map((i, n) => (
        <div key={n} className="sub">
          {i.name}
          {i.on ? ` (${shortDate(i.on)})` : ""}: {i.text}
        </div>
      ))}
    </section>
  );
}

import { type FormEvent, useState } from "react";

import { client, ok, type S } from "../api/client";
import { Chip, ErrorBox, Field } from "../components/ui";
import { money, parseRupees, shortDate, todayISO } from "../format";
import { useAsync } from "../hooks";

type Entry = S["EntryOut"];
type Kind = Entry["kind"];
type Settings = S["SettingsOut"];

export const ENTRY_KINDS: [Kind, string, string][] = [
  ["salary_gross", "Gross salary (Form 16)", "Replaces take-home pay from your ledger."],
  ["tds", "TDS", "From Form 16, payslips or 26AS."],
  ["advance_tax", "Advance tax paid", "With the date it was paid."],
  ["self_assessment", "Self-assessment tax paid", ""],
  ["deduction_80c", "80C (PF, PPF, ELSS, insurance…)", "Old regime only; capped at ₹1.5 lakh."],
  ["deduction_80d", "80D (health insurance)", "Old regime only."],
  ["deduction_other", "Other deductions", "Old regime only."],
  ["other_income", "Other income", "Anything your ledger doesn't show."],
  ["loss_cf_st", "Short-term loss brought forward", "From earlier years' returns."],
  ["loss_cf_lt", "Long-term loss brought forward", "From earlier years' returns."],
];
const KIND_LABEL = Object.fromEntries(ENTRY_KINDS.map(([k, l]) => [k, l])) as Record<Kind, string>;

function thisYear(): string {
  const d = new Date();
  const first = d.getMonth() >= 3 ? d.getFullYear() : d.getFullYear() - 1;
  return `${first}-${String((first + 1) % 100).padStart(2, "0")}`;
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function TaxSettingsCard() {
  const st = useAsync(() => ok(client.GET("/api/tax/settings")), []);
  const [year, setYear] = useState(thisYear());
  const entries = useAsync(() => ok(client.GET("/api/tax/entries", { params: { query: { year } } })), [year]);
  const [kind, setKind] = useState<Kind>("salary_gross");
  const [amount, setAmount] = useState("");
  const [paidOn, setPaidOn] = useState("");
  const [note, setNote] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const first = Number(thisYear().slice(0, 4));
  const years = [0, 1, 2].map((n) => `${first - n}-${String((first - n + 1) % 100).padStart(2, "0")}`);

  async function save(next: Settings) {
    setErr(null);
    try {
      await ok(client.PUT("/api/tax/settings", { body: next }));
      st.reload();
      setMsg("Saved.");
    } catch (e) {
      setErr(errText(e));
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    setErr(null);
    const paise = parseRupees(amount);
    if (paise === null || paise < 0) {
      setErr("Type the amount in rupees, like 1,25,000.");
      return;
    }
    try {
      await ok(
        client.POST("/api/tax/entries", {
          body: { tax_year: year, kind, amount_paise: paise, paid_on: paidOn || null, note: note || null },
        }),
      );
      setAmount("");
      setPaidOn("");
      setNote("");
      entries.reload();
    } catch (e2) {
      setErr(errText(e2));
    }
  }

  async function remove(x: Entry) {
    if (!window.confirm(`Remove ${KIND_LABEL[x.kind]} of ${money(x.amount_paise)}?`)) return;
    try {
      await ok(client.DELETE("/api/tax/entries/{entry_id}", { params: { path: { entry_id: x.id } } }));
      entries.reload();
    } catch (e) {
      setErr(errText(e));
    }
  }

  const s = st.data;
  const needsDate = kind === "advance_tax" || kind === "self_assessment" || kind === "tds";
  return (
    <section id="tax" className="card s12 stack" aria-labelledby="tax-settings">
      <h2 id="tax-settings" className="d h2">
        Tax
      </h2>
      <p className="body" style={{ margin: 0 }}>
        Figures the ledger can&apos;t know, for the estimate on the Tax page. They stay on this machine.
      </p>
      {msg && (
        <Chip tone="acc" style={{ alignSelf: "flex-start" }}>
          {msg}
        </Chip>
      )}
      {err && <ErrorBox message={err} />}
      {s && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 16 }}>
          <Field label="Regime" hint="Automatic shows the cheaper one.">
            {(id) => (
              <select id={id} className="field" value={s.regime} onChange={(e) => save({ ...s, regime: e.target.value as Settings["regime"] })}>
                <option value="auto">Automatic (cheaper)</option>
                <option value="new">New regime</option>
                <option value="old">Old regime</option>
              </select>
            )}
          </Field>
          <Field label="Age" hint="Changes old-regime slabs and advance tax.">
            {(id) => (
              <select id={id} className="field" value={s.age_band} onChange={(e) => save({ ...s, age_band: e.target.value as Settings["age_band"] })}>
                <option value="below60">Under 60</option>
                <option value="60to80">60 to 79</option>
                <option value="80plus">80 or more</option>
              </select>
            )}
          </Field>
          <Field label="Residence">
            {(id) => (
              <select id={id} className="field" value={s.resident ? "yes" : "no"} onChange={(e) => save({ ...s, resident: e.target.value === "yes" })}>
                <option value="yes">Resident</option>
                <option value="no">Non-resident</option>
              </select>
            )}
          </Field>
        </div>
      )}

      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        <span style={{ fontWeight: 600 }}>Entries for</span>
        <div className="seg" role="group" aria-label="Tax year">
          {years.map((y) => (
            <button key={y} type="button" aria-pressed={year === y} onClick={() => setYear(y)}>
              {y}
            </button>
          ))}
        </div>
      </div>
      {entries.data && entries.data.length > 0 ? (
        <table className="tbl" aria-label={`Tax entries for ${year}`}>
          <tbody>
            {entries.data.map((x) => (
              <tr key={x.id}>
                <td>
                  {KIND_LABEL[x.kind]}
                  {x.note && <div className="sub">{x.note}</div>}
                </td>
                <td className="hide-sm">{x.paid_on ? shortDate(x.paid_on) : ""}</td>
                <td className="num">{money(x.amount_paise)}</td>
                <td className="num">
                  <button type="button" className="btns" onClick={() => remove(x)}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <span className="sub">Nothing entered for {year}.</span>
      )}
      <form onSubmit={add} style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 12, alignItems: "end" }}>
        <Field label="What" hint={ENTRY_KINDS.find(([k]) => k === kind)?.[2]}>
          {(id) => (
            <select id={id} className="field" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
              {ENTRY_KINDS.map(([k, l]) => (
                <option key={k} value={k}>
                  {l}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label="Amount (₹)">
          {(id) => <input id={id} className="field" inputMode="decimal" required value={amount} onChange={(e) => setAmount(e.target.value)} />}
        </Field>
        {needsDate && (
          <Field label="Paid on">
            {(id) => <input id={id} className="field" type="date" max={todayISO()} value={paidOn} onChange={(e) => setPaidOn(e.target.value)} />}
          </Field>
        )}
        <Field label="Note">
          {(id) => <input id={id} className="field" maxLength={200} value={note} onChange={(e) => setNote(e.target.value)} />}
        </Field>
        <button type="submit" className="btnp" style={{ alignSelf: "end" }}>
          Add for {year}
        </button>
      </form>
    </section>
  );
}

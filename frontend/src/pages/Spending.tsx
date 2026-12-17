import { useState } from "react";

import { client, ok, type SpendNode, type Spending as SpendingData } from "../api/client";
import { BarChart } from "../components/Charts";
import { Chip, Empty, ErrorBox, Loading, PageHead } from "../components/ui";
import { compact, money, monthLabel, shortDate, todayISO } from "../format";
import { useAsync } from "../hooks";
import { Link } from "../router";

const INVEST = "Investments";
const INCOME = "Income";
const NOT_SORTED = "Not sorted yet";

function monthRange(ym: string): [string, string] {
  const [y, m] = ym.split("-").map(Number);
  const last = new Date(y, m, 0).getDate();
  return [`${ym}-01`, `${ym}-${String(last).padStart(2, "0")}`];
}

function shiftMonth(ym: string, by: number): string {
  const [y, m] = ym.split("-").map(Number);
  const d = new Date(y, m - 1 + by, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

/** "vs usual" as words with ▲/▼, never colour alone. */
export function VsUsual({ spent, usual, money: isOut = true }: { spent: number; usual: number; money?: boolean }) {
  if (usual <= 0) return spent > 0 ? <Chip>new</Chip> : null;
  const diff = spent - usual;
  if (Math.abs(diff) <= usual * 0.05) return <Chip>about usual</Chip>;
  const more = diff > 0;
  // More spending is the thing to look at; more income is good news.
  const tone = more === isOut ? "warn" : "up";
  return (
    <Chip tone={tone}>
      {more ? "▲" : "▼"} {money(Math.abs(diff), { exact: false })} {more ? "above" : "below"} usual
    </Chip>
  );
}

export function Spending() {
  const thisMonth = todayISO().slice(0, 7);
  const [mode, setMode] = useState<"month" | "range">("month");
  const [month, setMonth] = useState(thisMonth);
  const [range, setRange] = useState<[string, string]>(() => monthRange(thisMonth));
  const [account, setAccount] = useState<number | null>(null);
  const [direction, setDirection] = useState<"out" | "in">("out");
  const [investments, setInvestments] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());

  const [from, to] = mode === "month" ? monthRange(month) : range;
  const accounts = useAsync(() => ok(client.GET("/api/accounts")), []);
  const data = useAsync(
    () =>
      ok(
        client.GET("/api/spending", {
          params: {
            query: {
              from,
              to,
              account_id: account ?? undefined,
              direction,
              include_investments: investments,
            },
          },
        }),
      ),
    [from, to, account, direction, investments],
  );

  const toggle = (key: string) =>
    setOpen((s) => {
      const n = new Set(s);
      if (n.has(key)) n.delete(key);
      else n.add(key);
      return n;
    });

  const txnAccounts = (accounts.data ?? []).filter((a) => a.tracking === "transactions");
  const d = data.data;
  const isOut = direction === "out";
  const title = mode === "month" ? monthLabel(month, true) : `${shortDate(from)} – ${shortDate(to)}`;

  return (
    <>
      <PageHead
        cap="Spending"
        title={title}
        sub={isOut ? "Expense categories and unsorted money out. Money back nets its category; transfers never count." : "Money in, by category."}
        actions={
          mode === "month" ? (
            <div className="seg" role="group" aria-label="Month">
              <button type="button" onClick={() => setMonth(shiftMonth(month, -1))} aria-label="Previous month">
                ‹ {monthLabel(shiftMonth(month, -1))}
              </button>
              <button type="button" aria-pressed={month === thisMonth} onClick={() => setMonth(thisMonth)}>
                This month
              </button>
              <button type="button" disabled={month >= thisMonth} onClick={() => setMonth(shiftMonth(month, 1))} aria-label="Next month">
                {monthLabel(shiftMonth(month, 1))} ›
              </button>
            </div>
          ) : undefined
        }
      />

      <div className="card" style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", marginBottom: 20 }}>
        <div className="seg" role="group" aria-label="Period">
          <button type="button" aria-pressed={mode === "month"} onClick={() => setMode("month")}>
            Month
          </button>
          <button
            type="button"
            aria-pressed={mode === "range"}
            onClick={() => {
              setRange(monthRange(month));
              setMode("range");
            }}
          >
            Range
          </button>
        </div>
        {mode === "range" && (
          <>
            <input className="field sm" type="date" aria-label="From" value={range[0]} max={range[1]} onChange={(e) => e.target.value && setRange([e.target.value, range[1]])} style={{ width: "auto" }} />
            <input className="field sm" type="date" aria-label="To" value={range[1]} min={range[0]} onChange={(e) => e.target.value && setRange([range[0], e.target.value])} style={{ width: "auto" }} />
          </>
        )}
        <select className="field sm" aria-label="Account" value={account ?? ""} onChange={(e) => setAccount(e.target.value ? Number(e.target.value) : null)} style={{ width: "auto", minWidth: 180 }}>
          <option value="">All accounts</option>
          {txnAccounts.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
        <div className="seg" role="group" aria-label="Direction">
          <button type="button" aria-pressed={isOut} onClick={() => setDirection("out")}>
            Money out
          </button>
          <button type="button" aria-pressed={!isOut} onClick={() => setDirection("in")}>
            Money in
          </button>
        </div>
        {isOut && (
          <label style={{ display: "inline-flex", gap: 8, alignItems: "center", fontSize: 14 }}>
            <input type="checkbox" checked={investments} onChange={(e) => setInvestments(e.target.checked)} />
            Include investments
          </label>
        )}
      </div>

      {data.error && <ErrorBox message={data.error} onRetry={data.reload} />}
      {!d ? <Loading /> : <Body d={d} account={account} selected={selected} onSelect={setSelected} open={open} onToggle={toggle} />}
    </>
  );
}

/** The Transactions link for a node: the same period, account and meaning as this page. */
function txnHref(d: SpendingData, account: number | null, node?: SpendNode, parent?: SpendNode): string {
  const p = new URLSearchParams({ from: d.date_from, to: d.date_to });
  if (account !== null) p.set("account", String(account));
  const group = node?.group ?? parent?.group ?? null;
  const special = group === INVEST || group === INCOME;
  if (d.direction === "in") p.set("direction", "in");
  else if (!special) p.set("spending", "1");
  else p.set("direction", "out");
  if (node?.level === "group" && !special) {
    if (node.label === NOT_SORTED) p.set("uncategorised", "1");
    else p.set("group", node.label);
  }
  if (node && node.level !== "group") {
    if (node.category_id != null) p.set("category", String(node.category_id));
    else p.set("uncategorised", "1");
  }
  if (node?.level === "payee" && node.payee_key) {
    p.set("payee_key", node.payee_key);
    p.set("payee", node.label);
  }
  return `/transactions?${p.toString()}`;
}

function find(nodes: SpendNode[], key: string | null): SpendNode | undefined {
  if (!key) return undefined;
  for (const n of nodes) {
    if (n.key === key) return n;
    const k = find(n.children ?? [], key);
    if (k) return k;
  }
  return undefined;
}

function Body({
  d,
  account,
  selected,
  onSelect,
  open,
  onToggle,
}: {
  d: SpendingData;
  account: number | null;
  selected: string | null;
  onSelect: (key: string | null) => void;
  open: Set<string>;
  onToggle: (key: string) => void;
}) {
  const isOut = d.direction === "out";
  const sel = find(d.nodes, selected);
  const chartValues = sel ? sel.series : d.total_series;
  const chartLabel = sel ? sel.label : isOut ? "All spending" : "All money in";
  const max = Math.max(1, ...d.nodes.map((n) => Math.max(n.spent_paise, n.usual_paise)));

  if (d.nodes.length === 0 && d.total_paise === 0 && d.invested_paise === 0)
    return (
      <Empty title={isOut ? "No spending in this period" : "No money in this period"}>
        Pick another month, or bring in a statement for it.
      </Empty>
    );

  return (
    <div className="grid">
      <section className="hero s8" aria-labelledby="sp-total" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <span id="sp-total" className="cap">
            {isOut ? "Spent" : "Came in"}
          </span>
          <span className="d n" style={{ fontSize: 52, fontWeight: 800, letterSpacing: -2, lineHeight: 1 }}>
            {money(d.total_paise, { exact: false })}
          </span>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <VsUsual spent={d.total_paise} usual={d.usual_paise} money={isOut} />
            {d.usual_paise > 0 && <span className="sub">usual {money(d.usual_paise, { exact: false })}</span>}
            {d.back_paise > 0 && isOut && <span className="sub">· {money(d.back_paise, { exact: false })} came back</span>}
            {isOut && d.invested_paise > 0 && <span className="sub">· {money(d.invested_paise, { exact: false })} invested{d.nodes.some((n) => n.label === INVEST) ? " (included)" : " (not counted)"}</span>}
          </div>
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <span className="sub">12 months · {chartLabel}</span>
          {sel && (
            <button type="button" className="lnk" onClick={() => onSelect(null)} style={{ background: "none", border: 0, cursor: "pointer" }}>
              Show all
            </button>
          )}
        </div>
        <BarChart
          height={190}
          labels={d.months.map((m) => monthLabel(m))}
          tipTitle={(i) => monthLabel(d.months[i], true)}
          series={[{ label: chartLabel, color: "var(--acc)", values: chartValues }]}
          format={(v) => money(v, { exact: false })}
          axisFormat={compact}
          ariaLabel={`${chartLabel}, month by month for the last 12 months`}
        />
      </section>

      <section className="card s4" aria-labelledby="sp-big">
        <h2 id="sp-big" className="d h2" style={{ marginBottom: 8 }}>
          Biggest payments
        </h2>
        {d.biggest.length === 0 && <p className="sub">Nothing in this period.</p>}
        {d.biggest.map((b) => (
          <Link
            key={b.id}
            href={`/transactions?from=${b.posted_on}&to=${b.posted_on}&q=${encodeURIComponent(b.payee || b.description.slice(0, 40))}`}
            className="row-link"
            style={{ gridTemplateColumns: "minmax(0,1fr) auto", padding: "10px 4px", borderBottom: "1px solid var(--sep)" }}
          >
            <span style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
              <span style={{ fontSize: 14, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{b.payee || b.description}</span>
              <span className="sub">
                {shortDate(b.posted_on)} · {b.category ?? NOT_SORTED}
              </span>
            </span>
            <span className="n" style={{ fontWeight: 600 }}>
              {money(Math.abs(b.amount_paise), { exact: false })}
            </span>
          </Link>
        ))}
      </section>

      <section className="card s12" aria-labelledby="sp-tree">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginBottom: 8, gap: 12, flexWrap: "wrap" }}>
          <h2 id="sp-tree" className="d h2">
            Where it {isOut ? "went" : "came from"}
          </h2>
          <Link href={txnHref(d, account)} className="lnk">
            See these transactions
          </Link>
        </div>
        <div role="tree" aria-label="Groups, categories and payees">
          {d.nodes.map((n) => (
            <NodeRow key={n.key} n={n} depth={0} max={max} d={d} account={account} selected={selected} onSelect={onSelect} open={open} onToggle={onToggle} />
          ))}
        </div>
      </section>
    </div>
  );
}

function NodeRow({
  n,
  parent,
  depth,
  max,
  d,
  account,
  selected,
  onSelect,
  open,
  onToggle,
}: {
  n: SpendNode;
  parent?: SpendNode;
  depth: number;
  max: number;
  d: SpendingData;
  account: number | null;
  selected: string | null;
  onSelect: (key: string | null) => void;
  open: Set<string>;
  onToggle: (key: string) => void;
}) {
  const kids = n.children ?? [];
  const isOpen = open.has(n.key);
  const isSel = selected === n.key;
  const isOut = d.direction === "out";
  const pct = (v: number) => `${Math.min(100, (v / max) * 100)}%`;
  return (
    <>
      <div
        role="treeitem"
        aria-level={depth + 1}
        aria-expanded={kids.length ? isOpen : undefined}
        aria-selected={isSel}
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(0,1fr) minmax(90px,auto)",
          gap: 12,
          alignItems: "center",
          padding: `10px 8px 10px ${8 + depth * 22}px`,
          borderBottom: "1px solid var(--sep)",
          borderRadius: 10,
          background: isSel ? "var(--acc-tint)" : undefined,
        }}
      >
        <button
          type="button"
          onClick={() => {
            onSelect(isSel ? null : n.key);
            if (kids.length) onToggle(n.key);
          }}
          style={{ display: "flex", flexDirection: "column", gap: 6, background: "none", border: 0, padding: 0, textAlign: "left", cursor: "pointer", color: "inherit", font: "inherit", minWidth: 0 }}
        >
          <span style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <span aria-hidden="true" style={{ width: 12, color: "var(--ink3)" }}>
              {kids.length ? (isOpen ? "▾" : "▸") : ""}
            </span>
            <span style={{ fontSize: depth === 0 ? 15 : 14, fontWeight: depth === 0 ? 600 : 500 }}>{n.label}</span>
            <VsUsual spent={n.spent_paise} usual={n.usual_paise} money={isOut} />
            {n.back_paise > 0 && <span className="sub">{money(n.back_paise, { exact: false })} back</span>}
          </span>
          <span style={{ position: "relative", height: 6, borderRadius: 999, background: "var(--well)", marginLeft: 20 }}>
            <span style={{ display: "block", height: 6, borderRadius: 999, width: pct(n.spent_paise), background: n.label === NOT_SORTED ? "var(--warn)" : "var(--acc)" }} />
            {n.usual_paise > 0 && (
              <span title={`Usual ${money(n.usual_paise, { exact: false })}`} style={{ position: "absolute", top: -3, left: pct(n.usual_paise), width: 2, height: 12, background: "var(--ink2)", borderRadius: 1 }} />
            )}
          </span>
        </button>
        <Link href={txnHref(d, account, n, parent)} className="n lnk" style={{ fontWeight: 600, textAlign: "right" }} aria-label={`${n.label}: ${money(n.spent_paise)}, see transactions`}>
          {money(n.spent_paise, { exact: false })}
        </Link>
      </div>
      {isOpen &&
        kids.map((k) => (
          <NodeRow key={k.key} n={k} parent={n} depth={depth + 1} max={max} d={d} account={account} selected={selected} onSelect={onSelect} open={open} onToggle={onToggle} />
        ))}
    </>
  );
}

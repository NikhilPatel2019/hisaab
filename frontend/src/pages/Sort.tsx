import { Fragment, useState } from "react";

import { client, ok, type UnsortedGroup } from "../api/client";
import { Amount, Chip, Empty, ErrorBox, Loading, PageHead } from "../components/ui";
import { money, shortDate } from "../format";
import { useAsync } from "../hooks";
import { Link } from "../router";
import { CategorySelect, useCategories } from "./Transactions";

/** Rows not sorted yet, grouped by payee: pick a category once per payee. */
export function Sort() {
  const groups = useAsync(() => ok(client.GET("/api/transactions/unsorted-groups", { params: { query: { limit: 100 } } })), []);
  const cats = useCategories();
  const [msg, setMsg] = useState<{ text: string; tone: "acc" | "down" } | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (id: string) =>
    setOpen((was) => {
      const next = new Set(was);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const d = groups.data;
  const pct = d && d.rows_total ? Math.round(((d.rows_total - d.rows_unsorted) / d.rows_total) * 100) : 0;

  async function sortGroup(g: UnsortedGroup, categoryId: number) {
    setMsg(null);
    try {
      const r = await ok(
        client.POST("/api/transactions/sort-group", {
          body: { payee_key: g.payee_key, direction: g.direction, category_id: categoryId },
        }),
      );
      setMsg({ text: `Sorted ${r.sorted} from ${g.payee ?? "this payee"}. New ones will follow: ${r.rule}.`, tone: "acc" });
      groups.reload();
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : String(e), tone: "down" });
    }
  }

  return (
    <div className="stack" style={{ gap: 20 }}>
      <PageHead
        title="Sort by payee"
        sub="Everything not sorted yet, one line per payee, biggest first. Pick a category and every row from that payee is sorted, now and from now on."
        actions={
          <Link href="/transactions?uncategorised=1" className="btns">
            See them as rows
          </Link>
        }
      />
      {msg && (
        <Chip tone={msg.tone} style={{ alignSelf: "flex-start" }}>
          <span role="status">{msg.text}</span>
        </Chip>
      )}
      {groups.error && <ErrorBox message={groups.error} onRetry={groups.reload} />}
      {!d ? (
        <Loading />
      ) : d.rows_unsorted === 0 ? (
        <Empty title="Everything is sorted">Every transaction has a category. New ones are sorted by your rules as they arrive.</Empty>
      ) : (
        <section className="card stack" aria-label="Payees not sorted yet">
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span className="body">
              <strong className="n">{pct}%</strong> sorted · {d.rows_unsorted} of {d.rows_total} rows left, from {d.groups_total} payee
              {d.groups_total === 1 ? "" : "s"}
            </span>
            <span style={{ height: 6, borderRadius: 999, background: "var(--well)" }}>
              <span style={{ display: "block", height: 6, borderRadius: 999, width: `${pct}%`, background: "var(--acc)" }} />
            </span>
          </div>
          <div style={{ overflowX: "auto" }}>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Payee</th>
                  <th className="num">Rows</th>
                  <th className="num">Total</th>
                  <th style={{ width: 240 }}>Category</th>
                </tr>
              </thead>
              <tbody>
                {d.groups.map((g) => {
                  const id = `${g.payee_key}-${g.direction}`;
                  const shown = open.has(id);
                  return (
                    <Fragment key={id}>
                      <tr>
                        <td style={{ maxWidth: 460 }}>
                          <div style={{ fontWeight: 500 }}>
                            {g.payee ?? g.payee_key} <span className="sub">· {g.direction === "out" ? "money out" : "money in"}</span>
                          </div>
                          <div className="sub" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: 12 }} title={g.sample}>
                            {g.sample}
                          </div>
                          <div className="sub" style={{ fontSize: 12 }}>
                            {spanText(g.first_on, g.last_on)} · {sizeText(g.smallest_paise, g.largest_paise, g.count)} · {g.accounts.join(", ")}
                          </div>
                          <GroupHints g={g} />
                          <button type="button" className="sub" onClick={() => toggle(id)} aria-expanded={shown} style={linkButton}>
                            {shown ? "Hide rows ▴" : `Show ${Math.min(g.count, g.recent.length)} latest row${g.recent.length === 1 ? "" : "s"} ▾`}
                          </button>
                        </td>
                        <td className="num n">{g.count}</td>
                        <td className="num">
                          <Amount paise={g.total_paise} />
                        </td>
                        <td>
                          <CategorySelect
                            small
                            categories={cats.data ?? []}
                            value={null}
                            onChange={(cid) => cid !== null && sortGroup(g, cid)}
                            label={`Category for every row from ${g.payee ?? g.payee_key}`}
                          />
                        </td>
                      </tr>
                      {shown && (
                        <tr>
                          <td colSpan={4} style={{ background: "var(--raised)", paddingTop: 4 }}>
                            <GroupRows g={g} />
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
          {d.groups_total > d.groups.length && <span className="sub">Showing the {d.groups.length} biggest. Sort these and more appear.</span>}
          <span className="sub">Rows with no payee name to group by are only in the transactions list.</span>
        </section>
      )}
    </div>
  );
}

const linkButton = { background: "none", border: "none", padding: 0, marginTop: 4, cursor: "pointer", fontSize: 12, textDecoration: "underline" } as const;

/** "12 Jan 2025 – 10 Dec" or just "10 Dec" when every row is on one day. */
function spanText(first: string, last: string): string {
  return first === last ? shortDate(last) : `${shortDate(first)} – ${shortDate(last)}`;
}

/** "₹200 each", or "₹50 to ₹1,500" when they differ. */
function sizeText(smallest: number, largest: number, count: number): string {
  if (smallest === largest) return `${money(smallest)}${count > 1 ? " each" : ""}`;
  return `${money(smallest)} to ${money(largest)}`;
}

/** What else is known about the payee: UPI ids, remarks, where its sorted rows went. */
function GroupHints({ g }: { g: UnsortedGroup }) {
  const bits: { label: string; tone?: "acc" | "warn" }[] = [];
  for (const s of g.seen_as) bits.push({ label: `Already ${s.count} in ${s.category}`, tone: "acc" });
  if (g.other_way) bits.push({ label: `Also ${g.other_way} ${g.direction === "out" ? "money in" : "money out"} not sorted`, tone: "warn" });
  for (const u of g.upi_ids) bits.push({ label: u });
  for (const r of g.remarks.slice(0, 3)) bits.push({ label: `“${r}”` });
  if (g.names.length > 1) bits.push({ label: `Also written as ${g.names.slice(1).join(", ")}` });
  if (!bits.length) return null;
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginTop: 4 }}>
      {bits.map((b) => (
        <Chip key={b.label} tone={b.tone ?? "plain"} style={{ fontSize: 11, padding: "2px 8px", fontWeight: 500 }}>
          {b.label}
        </Chip>
      ))}
    </div>
  );
}

/** The latest rows from one payee, as the bank wrote them. */
function GroupRows({ g }: { g: UnsortedGroup }) {
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="tbl" style={{ fontSize: 13 }} aria-label={`Latest rows from ${g.payee ?? g.payee_key}`}>
        <thead>
          <tr>
            <th>Date</th>
            <th>Account</th>
            <th>Narration</th>
            <th className="num">Amount</th>
          </tr>
        </thead>
        <tbody>
          {g.recent.map((r) => (
            <tr key={r.id}>
              <td style={{ whiteSpace: "nowrap" }}>{shortDate(r.posted_on)}</td>
              <td style={{ whiteSpace: "nowrap" }}>{r.account}</td>
              <td style={{ wordBreak: "break-word" }}>
                {r.description}
                {r.upi_remark && <span className="sub"> · remark “{r.upi_remark}”</span>}
              </td>
              <td className="num">
                <Amount paise={r.amount_paise} strong={false} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {g.count > g.recent.length && (
        <span className="sub" style={{ fontSize: 12 }}>
          {g.count - g.recent.length} older row{g.count - g.recent.length === 1 ? "" : "s"} not shown.
        </span>
      )}
    </div>
  );
}

import { useState } from "react";

import { client, ok, type UnsortedGroup } from "../api/client";
import { Amount, Chip, Empty, ErrorBox, Loading, PageHead } from "../components/ui";
import { shortDate } from "../format";
import { useAsync } from "../hooks";
import { Link } from "../router";
import { CategorySelect, useCategories } from "./Transactions";

/** Rows not sorted yet, grouped by payee: pick a category once per payee. */
export function Sort() {
  const groups = useAsync(() => ok(client.GET("/api/transactions/unsorted-groups", { params: { query: { limit: 100 } } })), []);
  const cats = useCategories();
  const [msg, setMsg] = useState<{ text: string; tone: "acc" | "down" } | null>(null);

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
                {d.groups.map((g) => (
                  <tr key={`${g.payee_key}-${g.direction}`}>
                    <td style={{ maxWidth: 420 }}>
                      <div style={{ fontWeight: 500 }}>
                        {g.payee ?? g.payee_key} <span className="sub">· {g.direction === "out" ? "money out" : "money in"}</span>
                      </div>
                      <div className="sub" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontSize: 12 }} title={g.sample}>
                        {g.sample}
                      </div>
                      <div className="sub" style={{ fontSize: 12 }}>
                        Last {shortDate(g.last_on)} · {g.accounts.join(", ")}
                      </div>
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
                        onChange={(id) => id !== null && sortGroup(g, id)}
                        label={`Category for every row from ${g.payee ?? g.payee_key}`}
                      />
                    </td>
                  </tr>
                ))}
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

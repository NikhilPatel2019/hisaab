import { type FormEvent, useState } from "react";

import { type Category, client, ok, type Rule, type RuleIn, type RuleTest } from "../api/client";
import { Amount, Chip, Drawer, ErrorBox, Field, Loading } from "../components/ui";
import { parseRupees, shortDate } from "../format";
import { useAsync } from "../hooks";
import { CategorySelect, GROUP_ORDER, RerunRules, useCategories } from "./Transactions";

const FIELDS: Record<RuleIn["field"], string> = { payee: "Payee", narration: "Narration", remark: "UPI note" };
const OPS: Record<RuleIn["op"], string> = { contains: "contains", starts: "starts with", is: "is", pattern: "matches pattern" };

function msgOf(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Settings → Rules: your rules in order, the built-in ones, and re-running them. */
export function RulesCard() {
  const rules = useAsync(() => ok(client.GET("/api/rules")), []);
  const cats = useCategories();
  const accounts = useAsync(() => ok(client.GET("/api/accounts")), []);
  const [editing, setEditing] = useState<Rule | "new" | null>(null);
  const [showBuiltin, setShowBuiltin] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [drag, setDrag] = useState<number | null>(null);

  const all = rules.data ?? [];
  const mine = all.filter((r) => r.source !== "builtin");
  const builtin = all.filter((r) => r.source === "builtin");

  async function reorder(ids: number[]) {
    setErr(null);
    try {
      await ok(client.POST("/api/rules/reorder", { body: { ids } }));
      rules.reload();
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  function move(id: number, to: number) {
    const ids = mine.map((r) => r.id).filter((x) => x !== id);
    ids.splice(Math.max(0, Math.min(ids.length, to)), 0, id);
    void reorder(ids);
  }

  async function toggle(r: Rule) {
    setErr(null);
    try {
      await ok(client.PATCH("/api/rules/{rule_id}", { params: { path: { rule_id: r.id } }, body: { enabled: !r.enabled } }));
      rules.reload();
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  async function remove(r: Rule) {
    if (!window.confirm(`Delete the rule “${r.label}”? Rows it sorted keep their category until you re-run the rules.`)) return;
    try {
      await ok(client.DELETE("/api/rules/{rule_id}", { params: { path: { rule_id: r.id } } }));
      rules.reload();
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  return (
    <section className="card s12 stack" aria-labelledby="rules">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <h2 id="rules" className="d h2" style={{ margin: 0 }}>
          Category rules
        </h2>
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
          <RerunRules onDone={rules.reload} />
          <button type="button" className="btnp" onClick={() => setEditing("new")}>
            Add a rule
          </button>
        </div>
      </div>
      <p className="body" style={{ margin: 0 }}>
        First match wins: your rules top to bottom, then the built-in ones. A category you set by hand is never changed by a rule. New and
        changed rules sort new rows at once; existing rows change when you re-run the rules, after you’ve seen what would change.
      </p>
      {err && <ErrorBox message={err} />}
      {rules.error && <ErrorBox message={rules.error} onRetry={rules.reload} />}
      {!rules.data ? (
        <Loading />
      ) : mine.length === 0 ? (
        <p className="sub" style={{ margin: 0 }}>
          No rules of your own yet. Say yes to “also the others from this payee?” on the Transactions page, or sort by payee, and they appear here.
        </p>
      ) : (
        <ol style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 6 }} aria-label="Your rules, in order">
          {mine.map((r, i) => (
            <li
              key={r.id}
              draggable
              onDragStart={() => setDrag(r.id)}
              onDragOver={(e) => e.preventDefault()}
              onDrop={() => {
                if (drag !== null && drag !== r.id) move(drag, i);
                setDrag(null);
              }}
              style={{
                display: "grid",
                gridTemplateColumns: "auto minmax(0,1fr) auto",
                gap: 10,
                alignItems: "center",
                padding: "8px 10px",
                borderRadius: 10,
                background: drag === r.id ? "var(--acc-tint)" : "var(--well)",
                opacity: r.enabled ? 1 : 0.55,
              }}
            >
              <span aria-hidden="true" style={{ cursor: "grab", color: "var(--ink3)" }} title="Drag to reorder">
                ⋮⋮
              </span>
              <span style={{ minWidth: 0 }}>
                <span style={{ fontWeight: 500 }}>{r.label}</span> → <strong>{r.category}</strong>
                <span className="sub" style={{ display: "block", fontSize: 12 }}>
                  {r.source === "learned" ? "Learned from you · " : ""}
                  {r.direction ? (r.direction === "out" ? "money out · " : "money in · ") : ""}
                  {r.rows} row{r.rows === 1 ? "" : "s"}
                  {r.last_hit_at ? ` · last matched ${shortDate(r.last_hit_at.slice(0, 10))}` : " · not matched yet"}
                  {r.set_payee ? ` · shows as “${r.set_payee}”` : ""}
                </span>
              </span>
              <span style={{ display: "flex", gap: 6 }}>
                <button type="button" className="icon-btn" aria-label={`Move “${r.label}” up`} disabled={i === 0} onClick={() => move(r.id, i - 1)}>
                  ↑
                </button>
                <button type="button" className="icon-btn" aria-label={`Move “${r.label}” down`} disabled={i === mine.length - 1} onClick={() => move(r.id, i + 1)}>
                  ↓
                </button>
                <button type="button" className="btns" style={{ minHeight: 30, padding: "4px 10px" }} onClick={() => setEditing(r)}>
                  Edit
                </button>
                <button type="button" className="btns" style={{ minHeight: 30, padding: "4px 10px" }} onClick={() => toggle(r)}>
                  {r.enabled ? "Switch off" : "Switch on"}
                </button>
                <button type="button" className="btns" style={{ minHeight: 30, padding: "4px 10px" }} onClick={() => remove(r)}>
                  Delete
                </button>
              </span>
            </li>
          ))}
        </ol>
      )}

      {rules.data && (
        <div className="stack" style={{ gap: 8 }}>
          <button type="button" className="btns" style={{ alignSelf: "flex-start" }} aria-expanded={showBuiltin} onClick={() => setShowBuiltin((v) => !v)}>
            {showBuiltin ? "Hide" : "Show"} the {builtin.length} built-in rules ({builtin.filter((r) => !r.enabled).length} switched off)
          </button>
          {showBuiltin && (
            <div style={{ overflowX: "auto" }}>
              <table className="tbl">
                <thead>
                  <tr>
                    <th>Built-in rule</th>
                    <th>Category</th>
                    <th className="num">Rows</th>
                    <th style={{ width: 110 }}>On</th>
                  </tr>
                </thead>
                <tbody>
                  {builtin.map((r) => (
                    <tr key={r.id} style={{ opacity: r.enabled ? 1 : 0.55 }}>
                      <td>{r.label.replace(/^Built-in: /, "")}</td>
                      <td>{r.category}</td>
                      <td className="num n">{r.rows}</td>
                      <td>
                        <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
                          <input type="checkbox" checked={r.enabled} onChange={() => toggle(r)} />
                          {r.enabled ? "On" : "Off"}
                        </label>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {editing && (
        <RuleForm
          existing={editing === "new" ? undefined : editing}
          categories={cats.data ?? []}
          accounts={(accounts.data ?? []).filter((a) => a.tracking === "transactions")}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            rules.reload();
          }}
        />
      )}
    </section>
  );
}

function RuleForm({
  existing,
  categories,
  accounts,
  onClose,
  onSaved,
}: {
  existing?: Rule;
  categories: Category[];
  accounts: { id: number; name: string }[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const [field, setField] = useState<RuleIn["field"]>((existing?.field as RuleIn["field"]) ?? "payee");
  const [op, setOp] = useState<RuleIn["op"]>((existing?.op as RuleIn["op"]) ?? "contains");
  const [pattern, setPattern] = useState(existing?.pattern ?? "");
  const [category, setCategory] = useState<number | null>(existing?.category_id ?? null);
  const [account, setAccount] = useState<number | null>(existing?.account_id ?? null);
  const [direction, setDirection] = useState<"" | "in" | "out">(existing?.direction ?? "");
  const [min, setMin] = useState(existing?.min_paise != null ? String(existing.min_paise / 100) : "");
  const [max, setMax] = useState(existing?.max_paise != null ? String(existing.max_paise / 100) : "");
  const [setPayee, setSetPayee] = useState(existing?.set_payee ?? "");
  const [test, setTest] = useState<RuleTest | null>(null);
  const [err, setErr] = useState<string | null>(null);

  function body(): RuleIn | null {
    if (category === null) {
      setErr("Pick a category.");
      return null;
    }
    const lo = min.trim() ? parseRupees(min) : null;
    const hi = max.trim() ? parseRupees(max) : null;
    if ((min.trim() && lo === null) || (max.trim() && hi === null)) {
      setErr("Type amounts like 450 or 1,250.50.");
      return null;
    }
    return {
      field,
      op,
      pattern,
      category_id: category,
      account_id: account,
      direction: direction || null,
      min_paise: lo === null ? null : Math.abs(lo),
      max_paise: hi === null ? null : Math.abs(hi),
      set_payee: setPayee.trim() || null,
    };
  }

  async function runTest() {
    setErr(null);
    const b = body();
    if (!b) return;
    try {
      setTest(await ok(client.POST("/api/rules/test", { body: b })));
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setErr(null);
    const b = body();
    if (!b) return;
    try {
      if (existing) await ok(client.PATCH("/api/rules/{rule_id}", { params: { path: { rule_id: existing.id } }, body: b }));
      else await ok(client.POST("/api/rules", { body: b }));
      onSaved();
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  return (
    <Drawer title={existing ? "Edit rule" : "Add a rule"} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <Field label="When">
            {(id) => (
              <select id={id} className="field" value={field} onChange={(e) => setField(e.target.value as RuleIn["field"])}>
                {Object.entries(FIELDS).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            )}
          </Field>
          <Field label="How">
            {(id) => (
              <select id={id} className="field" value={op} onChange={(e) => setOp(e.target.value as RuleIn["op"])}>
                {Object.entries(OPS).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            )}
          </Field>
        </div>
        <Field
          label="Text"
          hint={
            field === "payee"
              ? "Payees are compared by their letters only: case, spaces and punctuation don’t matter."
              : op === "pattern"
                ? "A regular expression, case doesn’t matter."
                : "Case and extra spaces don’t matter."
          }
        >
          {(id) => <input id={id} className="field" required maxLength={300} value={pattern} onChange={(e) => setPattern(e.target.value)} />}
        </Field>
        <Field label="Then: category">{(id) => <CategorySelect id={id} categories={categories} value={category} onChange={setCategory} />}</Field>
        <Field label="Show the payee as (optional)">
          {(id) => <input id={id} className="field" maxLength={100} placeholder="e.g. Swiggy" value={setPayee} onChange={(e) => setSetPayee(e.target.value)} />}
        </Field>
        <details>
          <summary className="sub" style={{ cursor: "pointer" }}>
            Only some rows (account, direction, amount)
          </summary>
          <div className="stack" style={{ marginTop: 10 }}>
            <Field label="Account">
              {(id) => (
                <select id={id} className="field" value={account ?? ""} onChange={(e) => setAccount(e.target.value ? Number(e.target.value) : null)}>
                  <option value="">Any account</option>
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              )}
            </Field>
            <div className="seg" role="group" aria-label="Direction" style={{ alignSelf: "flex-start" }}>
              {(["", "out", "in"] as const).map((d) => (
                <button key={d} type="button" aria-pressed={direction === d} onClick={() => setDirection(d)}>
                  {d === "" ? "Either way" : d === "out" ? "Money out" : "Money in"}
                </button>
              ))}
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
              <Field label="From ₹">{(id) => <input id={id} className="field" inputMode="decimal" value={min} onChange={(e) => setMin(e.target.value)} />}</Field>
              <Field label="To ₹">{(id) => <input id={id} className="field" inputMode="decimal" value={max} onChange={(e) => setMax(e.target.value)} />}</Field>
            </div>
          </div>
        </details>
        {test && (
          <div className="stack" style={{ gap: 6 }} role="status">
            <span className="body">
              Matches {test.matches} row{test.matches === 1 ? "" : "s"}: {test.would_change} would change on a re-run
              {test.set_by_you ? `, ${test.set_by_you} set by you stay as they are` : ""}.
            </span>
            {test.sample.slice(0, 8).map((t) => (
              <div key={t.id} className="sub" style={{ display: "grid", gridTemplateColumns: "70px minmax(0,1fr) auto", gap: 8, fontSize: 12 }}>
                <span>{shortDate(t.posted_on)}</span>
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={t.description}>
                  {t.payee || t.description} {t.category ? `· ${t.category}` : "· not sorted"}
                  {t.yours ? " (yours)" : ""}
                </span>
                <Amount paise={t.amount_paise} strong={false} />
              </div>
            ))}
          </div>
        )}
        {err && (
          <Chip tone="down" style={{ alignSelf: "flex-start" }}>
            {err}
          </Chip>
        )}
        <div style={{ display: "flex", gap: 10, justifyContent: "space-between" }}>
          <button type="button" className="btns" onClick={runTest} disabled={!pattern}>
            Test against my rows
          </button>
          <button type="submit" className="btnp">
            {existing ? "Save" : "Add rule"}
          </button>
        </div>
      </form>
    </Drawer>
  );
}

/** Settings → Categories: rename, add, hide, merge, group. */
export function CategoriesCard() {
  const cats = useCategories();
  const [err, setErr] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [kind, setKind] = useState<Category["kind"]>("expense");
  const [group, setGroup] = useState("Other");

  async function patch(c: Category, body: { name?: string; group_name?: string | null; hidden?: boolean }) {
    setErr(null);
    try {
      await ok(client.PATCH("/api/categories/{category_id}", { params: { path: { category_id: c.id } }, body }));
      cats.reload();
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  async function rename(c: Category) {
    const n = window.prompt(`Rename “${c.name}” to:`, c.name);
    if (n && n.trim() && n.trim() !== c.name) await patch(c, { name: n.trim() });
  }

  async function merge(c: Category, into: number) {
    const target = (cats.data ?? []).find((x) => x.id === into);
    if (!target || !window.confirm(`Move ${c.transactions} rows and ${c.rules} rules from “${c.name}” into “${target.name}”, and remove “${c.name}”?`)) return;
    try {
      await ok(client.POST("/api/categories/{category_id}/merge", { params: { path: { category_id: c.id } }, body: { into_id: into } }));
      cats.reload();
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    setErr(null);
    try {
      await ok(client.POST("/api/categories", { body: { name, kind, group_name: kind === "expense" ? group : null } }));
      setName("");
      cats.reload();
    } catch (e) {
      setErr(msgOf(e));
    }
  }

  const list = cats.data ?? [];
  const kinds: [Category["kind"], string][] = [
    ["expense", "Spending"],
    ["income", "Income"],
    ["transfer", "Between your accounts"],
    ["investment", "Investing"],
  ];

  return (
    <section className="card s12 stack" aria-labelledby="categories">
      <h2 id="categories" className="d h2" style={{ margin: 0 }}>
        Categories
      </h2>
      <p className="body" style={{ margin: 0 }}>
        Spending categories sit in groups for reports. A hidden category stays on old rows but leaves the pickers. Merging moves every row and rule
        into the other category.
      </p>
      {err && <ErrorBox message={err} />}
      {cats.error && <ErrorBox message={cats.error} onRetry={cats.reload} />}
      {!cats.data ? (
        <Loading />
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table className="tbl">
            <thead>
              <tr>
                <th>Category</th>
                <th>Group</th>
                <th className="num">Rows</th>
                <th>Merge into</th>
                <th style={{ width: 170 }} />
              </tr>
            </thead>
            {kinds.map(([k, label]) => (
              <tbody key={k}>
                <tr>
                  <td colSpan={5} className="sub" style={{ fontWeight: 600, paddingTop: 14 }}>
                    {label}
                  </td>
                </tr>
                {list
                  .filter((c) => c.kind === k)
                  .sort((a, b) => (GROUP_ORDER.indexOf(a.group_name ?? "Other") - GROUP_ORDER.indexOf(b.group_name ?? "Other")) || a.name.localeCompare(b.name))
                  .map((c) => (
                    <tr key={c.id} style={{ opacity: c.hidden ? 0.55 : 1 }}>
                      <td>{c.name}</td>
                      <td>
                        {k === "expense" ? (
                          <select
                            className="field sm"
                            aria-label={`Group for ${c.name}`}
                            value={c.group_name ?? "Other"}
                            onChange={(e) => patch(c, { group_name: e.target.value })}
                            style={{ width: "auto" }}
                          >
                            {[...new Set([...GROUP_ORDER, c.group_name ?? "Other"])].map((g) => (
                              <option key={g} value={g}>
                                {g}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <span className="sub">—</span>
                        )}
                      </td>
                      <td className="num n">{c.transactions}</td>
                      <td>
                        <select
                          className="field sm"
                          aria-label={`Merge ${c.name} into`}
                          value=""
                          onChange={(e) => e.target.value && merge(c, Number(e.target.value))}
                          style={{ width: "auto", minWidth: 140 }}
                        >
                          <option value="">—</option>
                          {list
                            .filter((x) => x.kind === k && x.id !== c.id)
                            .map((x) => (
                              <option key={x.id} value={x.id}>
                                {x.name}
                              </option>
                            ))}
                        </select>
                      </td>
                      <td style={{ display: "flex", gap: 6 }}>
                        <button type="button" className="btns" style={{ minHeight: 30, padding: "4px 10px" }} onClick={() => rename(c)}>
                          Rename
                        </button>
                        <button type="button" className="btns" style={{ minHeight: 30, padding: "4px 10px" }} onClick={() => patch(c, { hidden: !c.hidden })}>
                          {c.hidden ? "Show" : "Hide"}
                        </button>
                      </td>
                    </tr>
                  ))}
              </tbody>
            ))}
          </table>
        </div>
      )}
      <form onSubmit={add} style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}>
        <Field label="New category">
          {(id) => <input id={id} className="field sm" required maxLength={60} value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label="Kind">
          {(id) => (
            <select id={id} className="field sm" value={kind} onChange={(e) => setKind(e.target.value as Category["kind"])}>
              {kinds.map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          )}
        </Field>
        {kind === "expense" && (
          <Field label="Group">
            {(id) => (
              <select id={id} className="field sm" value={group} onChange={(e) => setGroup(e.target.value)}>
                {GROUP_ORDER.map((g) => (
                  <option key={g} value={g}>
                    {g}
                  </option>
                ))}
              </select>
            )}
          </Field>
        )}
        <button type="submit" className="btnp">
          Add
        </button>
      </form>
    </section>
  );
}

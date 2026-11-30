"use client";
import { useEffect, useState } from "react";

const money = (n) =>
  Number.isInteger(n)
    ? new Intl.NumberFormat("en-IN", {
        style: "currency",
        currency: "INR",
      }).format(n / 100)
    : "—";
const labels = {
  posted: "Posted",
  review: "Awaiting approval",
  held: "Held",
  needs_fields: "Needs correction",
  queued: "Queued",
  rejected: "Rejected",
  provider_error: "Provider unavailable",
};
const title = (s) => labels[s] || s?.replaceAll("_", " ");
const date = (iso) => new Date(iso).toLocaleString();
const names = {
  vendor: "Vendor ID",
  number: "Invoice number",
  date: "Invoice date",
  po: "Purchase order",
  currency: "Currency",
  amount: "Invoice total",
  line_amount: "Line item sum",
  account: "Beneficiary",
};
async function api(path, method = "GET", body) {
  const upload = body instanceof FormData;
  const headers = { "X-Custodian-Request": "console" };
  if (body && !upload) headers["Content-Type"] = "application/json";
  const res = await fetch("/api" + path, {
    method,
    headers,
    body: body ? (upload ? body : JSON.stringify(body)) : undefined,
    cache: "no-store",
  });
  const data = await res.json();
  if (!res.ok)
    throw Object.assign(
      new Error(
        typeof data.detail === "string" ? data.detail : "Request failed",
      ),
      { status: res.status },
    );
  return data;
}
function Badge({ status }) {
  return <span className={"badge " + status}>{title(status)}</span>;
}
function Mark() {
  return (
    <span className="mark" aria-hidden="true">
      <i />
      <i />
      <i />
    </span>
  );
}
function Events({ events }) {
  return (
    <ol className="timeline">
      {events.map((e) => (
        <li key={e.id}>
          <strong>{title(e.action)}</strong>
          <small>
            {e.actor} · {date(e.at)}
            {e.archived ? " · archived" : ""}
          </small>
          <details>
            <summary>Event details</summary>
            <pre>{JSON.stringify(e.details, null, 2)}</pre>
          </details>
        </li>
      ))}
    </ol>
  );
}

export default function Home() {
  const [me, setMe] = useState(null),
    [loaded, setLoaded] = useState(false),
    [rows, setRows] = useState([]),
    [frozen, setFrozen] = useState(false);
  const [tab, setTab] = useState("Invoices"),
    [selected, setSelected] = useState(null),
    [audit, setAudit] = useState([]),
    [query, setQuery] = useState("");
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [search, setSearch] = useState(""),
    [edit, setEdit] = useState(false);
  async function refresh() {
    const data = await api("/invoices");
    setRows(data.items);
    setFrozen(data.frozen);
  }
  async function act(fn) {
    setError("");
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      setError(e.message);
      if (e.status === 401) setMe(null);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    api("/session")
      .then(async (user) => {
        setMe(user);
        await refresh();
      })
      .catch((e) => {
        if (e.status !== 401) setError(e.message);
      })
      .finally(() => setLoaded(true));
  }, []);
  async function navigate(name) {
    setTab(name);
    setSelected(null);
    setEdit(false);
    setSearch("");
    if (name === "Audit trail") setAudit(await api("/audit"));
    await refresh();
  }
  async function open(id) {
    setSelected(await api("/invoices/" + id));
    setEdit(false);
  }
  async function login(e) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    await act(async () => {
      await api("/session", "POST", Object.fromEntries(f));
      setMe(await api("/session"));
      await refresh();
    });
  }
  async function mutate(action, body, method = "POST") {
    await act(async () => {
      setSelected(
        await api("/invoices/" + selected.id + action, method, {
          revision: selected.revision,
          ...body,
        }),
      );
      setEdit(false);
      await refresh();
    });
  }
  function upload(e) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file)
      act(async () => {
        const f = new FormData();
        f.set("file", file);
        const invoice = await api("/invoices", "POST", f);
        setSelected(invoice);
        setEdit(me.invoice_mode === "manual");
        await refresh();
      });
  }
  const queued = rows.filter((r) =>
    ["review", "needs_fields"].includes(r.status),
  );
  const ledger = rows.filter((r) => r.status === "posted");
  const list = (
    tab === "Review queue" ? queued : tab === "Ledger" ? ledger : rows
  ).filter((r) =>
    [r.name, r.fields.number, r.status, r.ledger].join(" ")
      .toLowerCase()
      .includes(search.toLowerCase()),
  );
  const manual = me?.invoice_mode === "manual";
  const orchestration = me?.invoice_mode === "orchestration";
  const reconciliation = orchestration || me?.invoice_mode === "reconciliation";
  const showRisk = reconciliation || me?.invoice_mode === "assisted";
  if (!loaded)
    return (
      <main className="login">
        <p>Opening workspace…</p>
      </main>
    );
  if (!me)
    return (
      <main className="login">
        <section className="signin">
          <div className="brand">
            <Mark />
            Custodian
          </div>
          <h1>Accounts payable</h1>
          <p>Sign in to your finance workspace.</p>
          <form onSubmit={login}>
            <label>
              Username
              <input name="username" autoComplete="username" required />
            </label>
            <label>
              Password
              <input
                name="password"
                type="password"
                autoComplete="current-password"
                required
              />
            </label>
            <button className="primary" disabled={busy}>
              Sign in
            </button>
          </form>
          {error && <p role="alert">{error}</p>}
        </section>
      </main>
    );
  return (
    <div className="shell">
      <aside>
        <div className="brand">
          <Mark />
          Custodian
        </div>
        <p className="side-label">Finance workspace</p>
        <nav>
          {["Invoices", "Review queue", "Ledger", "Audit trail"].map((n) => (
            <button
              disabled={busy}
              aria-current={n === tab ? "page" : undefined}
              onClick={() => act(() => navigate(n))}
              key={n}
            >
              {n}
              {n === "Review queue" && queued.length > 0 && (
                <span>{queued.length}</span>
              )}
            </button>
          ))}
        </nav>
        <div className="identity">
          <strong>{me.role}</strong>
          <small>
            {manual ? "Manual entry" : orchestration ? "Approval workflow" : reconciliation ? "Reconciliation" : me.hosted_models ? "Hosted extraction" : "Local extraction"}
          </small>
          <button
            onClick={() =>
              act(async () => {
                await api("/session", "DELETE");
                setSelected(null);
                setTab("Invoices");
                setMe(null);
              })
            }
          >
            Sign out
          </button>
        </div>
      </aside>
      <main>
        <header>
          <span>Accounts payable</span>
          <span className={frozen ? "warn" : ""}>
            {frozen ? "Payments frozen" : "Sandbox ledger"}
          </span>
        </header>
        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}
        {busy && <p role="status">Processing request…</p>}
        {selected ? (
          <>
            <button className="back" onClick={() => act(() => navigate(tab))}>
              Back to {tab.toLowerCase()}
            </button>
            <section className="heading">
              <div>
                <Badge status={selected.status} />
                <h1>{selected.fields.number || selected.name}</h1>
                <p>
                  {selected.name} · Revision {selected.revision}
                </p>
              </div>
              <a href={"/api/invoices/" + selected.id + "/original"} download>
                Download original
              </a>
            </section>
            <div className="split">
              <article>
                <h2>Invoice evidence</h2>
                <dl>
                  {Object.entries(names).map(([key, label]) => (
                    <div key={key}>
                      <dt>{label}</dt>
                      <dd>
                        {key === "amount" || key === "line_amount"
                          ? money(selected.fields[key])
                          : key === "account"
                            ? selected.evidence.account
                              ? "Masked"
                              : "—"
                            : selected.fields[key] || "—"}
                        <small>
                          {(selected.evidence[key] || [])
                            .map((v) =>
                              v.page
                                ? "Page " + v.page + " · " + v.text
                                : v.source,
                            )
                            .join(" / ")}
                        </small>
                      </dd>
                    </div>
                  ))}
                </dl>
                {selected.fields.items?.length > 0 && (
                  <>
                    <h2>Line items</h2>
                    <ul className="checks">
                      {selected.fields.items.map((item, index) => (
                        <li key={index}>
                          {item.description} · {money(item.amount)} <small>Page {item.page}</small>
                        </li>
                      ))}
                    </ul>
                  </>
                )}
              </article>
              <article>
                <h2>Decision</h2>
                {reconciliation && selected.summary ? (
                  <p><strong>{selected.models.risk?.provider === "local" ? "Checks summary" : "AI review summary"}</strong><br />{selected.summary}</p>
                ) : <p>{selected.summary || title(selected.status)}</p>}
                <small>Policy {selected.policy}</small>
                {selected.workflow?.awaiting_approval && (
                  <p>The workflow is saved and awaiting independent approval.</p>
                )}
                {showRisk && selected.risk_band && <p>Risk level · {selected.risk_band}</p>}
                {showRisk && selected.routing_reasons?.includes("APPROVAL_LIMIT") && (
                  <p>The total exceeds the ₹25,000 automatic posting limit.</p>
                )}
                {showRisk && selected.routing_reasons?.includes("REVISED_EVIDENCE") && (
                  <p>Corrected evidence requires independent approval.</p>
                )}
                {reconciliation && selected.routing_reasons?.includes("INDEPENDENT_APPROVAL_REQUIRED") && (
                  <p>Verified invoice awaits independent approval.</p>
                )}
                {selected.ledger && (
                  <p>
                    Ledger reference <code>{selected.ledger}</code>
                  </p>
                )}
                <ul className="checks">
                  {(reconciliation
                    ? [...selected.findings].sort((a, b) => Number(a.passed) - Number(b.passed))
                    : selected.findings
                  ).map((f) => {
                    const reference = f.reference && !f.detail.includes(f.reference) ? f.reference : null;
                    return (
                      <li key={f.code}>
                        <b className={f.passed ? "pass" : "fail"}>
                          {f.passed ? "Pass" : "Flag"}
                        </b>
                        {f.detail}
                        {reconciliation && (f.reason || reference) && (
                          <small className="finding-reference">
                            {[f.reason, reference].filter(Boolean).join(" · ")}
                          </small>
                        )}
                      </li>
                    );
                  })}
                </ul>
                {me.role === "approver" && selected.status === "review" && (
                  <div className="actions">
                    <button
                      disabled={busy}
                      className="primary"
                      onClick={() => mutate("/review", { approve: true })}
                    >
                      Approve
                    </button>
                    <button
                      disabled={busy}
                      onClick={() => mutate("/review", { approve: false })}
                    >
                      Reject
                    </button>
                  </div>
                )}
                {me.role === "clerk" &&
                  ["review", "queued", "needs_fields", "ready", ...((manual || reconciliation) ? ["received", "held"] : [])].includes(selected.status) && (
                    <button onClick={() => setEdit(!edit)}>
                      {manual && !selected.evidence.number ? "Enter invoice details" : "Correct fields"}
                    </button>
                  )}
                {me.role === "operator" && (
                  <button disabled={busy} onClick={() => mutate("/retry", {})}>
                    Retry workflow
                  </button>
                )}
              </article>
            </div>
            {edit && (
              <article>
                <h2>{manual && !selected.evidence.number ? "Enter invoice details" : "Correct invoice fields"}</h2>
                <p>{manual ? "Use the original document to enter the details. Enter amounts in rupees." : "Enter each changed value. Use rupees for amounts."}</p>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    const fields = Object.fromEntries(
                      [...new FormData(e.currentTarget)].filter(([, v]) =>
                        v.trim(),
                      ),
                    );
                    mutate("", { fields }, "PATCH");
                  }}
                >
                  <div className="fieldgrid">
                    {Object.entries(names).map(([k, n]) => (
                      <label key={k}>
                        {n}
                        <input
                          name={k}
                          type={k === "date" ? "date" : "text"}
                          inputMode={k === "amount" || k === "line_amount" ? "decimal" : k === "account" ? "numeric" : undefined}
                          defaultValue={manual && k !== "account"
                            ? k === "amount" || k === "line_amount"
                              ? Number.isInteger(selected.fields[k]) ? (selected.fields[k] / 100).toFixed(2) : ""
                              : selected.fields[k] || ""
                            : undefined}
                          placeholder={k === "account" && selected.evidence.account ? "Leave blank to keep saved value" : undefined}
                          required={manual && !selected.evidence[k]}
                          autoFocus={manual && k === "vendor"}
                        />
                      </label>
                    ))}
                  </div>
                  <button disabled={busy} className="primary">
                    {manual ? "Submit for approval" : "Save new revision"}
                  </button>
                </form>
              </article>
            )}
            <article>
              <h2>Run timeline</h2>
              <small>Run {selected.id}</small>
              <Events events={selected.events} />
            </article>
          </>
        ) : (
          <>
            <section className="heading">
              <div>
                <h1>{tab}</h1>
                <p>
                  {
                    {
                      Invoices: "Received documents and payment decisions.",
                      "Review queue":
                        "Invoices awaiting a decision or corrected evidence.",
                      Ledger: "Posted sandbox payments.",
                      "Audit trail": "Recorded actions and policy decisions.",
                    }[tab]
                  }
                </p>
              </div>
              {me.role === "clerk" && tab === "Invoices" && (
                <label className="primary upload">
                  Upload invoice
                  <input
                    disabled={busy}
                    type="file"
                    accept=".pdf,.png,.jpg,.jpeg"
                    onChange={upload}
                  />
                </label>
              )}
            </section>
            {me.role === "operator" && (
              <div className="op">
                <span>Payment control · {frozen ? "Frozen" : "Active"}</span>
                <button
                  disabled={busy}
                  onClick={() =>
                    act(async () => {
                      await api("/control/freeze", "PUT", { frozen: !frozen });
                      await refresh();
                    })
                  }
                >
                  {frozen ? "Resume payments" : "Freeze payments"}
                </button>
              </div>
            )}
            {tab === "Audit trail" ? (
              <article>
                <form
                  className="lookup"
                  onSubmit={(e) => {
                    e.preventDefault();
                    act(async () =>
                      setSelected(
                        await api(
                          "/audit?reference=" + encodeURIComponent(query),
                        ),
                      ),
                    );
                  }}
                >
                  <input
                    required
                    aria-label="Ledger reference"
                    placeholder="PAY-… ledger reference"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                  <button>Find payment</button>
                </form>
                <Events events={audit} />
              </article>
            ) : (
              <>
                {tab === "Invoices" && (
                  <div className="stats">
                    {[
                      ["Received", rows.length],
                      ["In review", queued.length],
                      ["Held", rows.filter((r) => r.status === "held").length],
                      ["Posted", ledger.length],
                    ].map(([s, n]) => (
                      <div key={s}>
                        <small>{s}</small>
                        <strong>{n}</strong>
                      </div>
                    ))}
                  </div>
                )}
                <article className="table">
                  <div className="table-head">
                    <h2>{tab === "Ledger" ? "Payments" : "Documents"}</h2>
                    <input
                      aria-label="Search invoices"
                      placeholder="Search invoices"
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                    />
                  </div>
                  <div className="scroll">
                    <table>
                      <thead>
                        <tr>
                          {[
                            ...(tab === "Ledger" ? ["Ledger reference"] : []),
                            "Invoice",
                            "Vendor",
                            "Amount",
                            "Status",
                            "Received",
                          ].map((n) => (
                            <th key={n}>{n}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {list.map((r) => (
                          <tr key={r.id}>
                            {tab === "Ledger" && (
                              <td>
                                <button className="link" onClick={() => act(() => open(r.id))}>
                                  {r.ledger || "—"}
                                </button>
                              </td>
                            )}
                            <td>
                              <button
                                className="link"
                                onClick={() => act(() => open(r.id))}
                              >
                                {r.fields.number || r.name}
                              </button>
                            </td>
                            <td>{r.fields.vendor || "—"}</td>
                            <td>{money(r.fields.amount)}</td>
                            <td>
                              <Badge status={r.status} />
                            </td>
                            <td>{date(r.created)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {!list.length && (
                    <p className="empty">
                      {search
                        ? "No matching invoices."
                        : "No documents in this view."}
                    </p>
                  )}
                </article>
              </>
            )}
          </>
        )}
      </main>
    </div>
  );
}

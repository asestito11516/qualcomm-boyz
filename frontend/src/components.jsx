// Small building blocks shared by the pages.
import { useState } from "react";

const TONE = {
  passed: "good", done: "good", valid: "good", online: "good", completed: "good",
  failed: "bad", error: "bad", invalid: "bad", offline: "bad",
  missing: "warn", stale: "warn", awaiting_approval: "warn", pending: "info",
  recorded: "info", not_stored: "neutral", no_reading: "neutral", not_checked: "neutral",
  pass: "good", dut_defect: "bad", station_setup: "warn", intermittent: "warn", unknown: "neutral",
  // Audit log outcomes (src/teststation/audit.py).
  approved: "good", authorized: "info", approval_required: "warn",
  denied_bounds: "bad", denied_unknown: "bad",
};

export function Badge({ status, children }) {
  return <span className={`badge tone-${TONE[status] ?? "neutral"}`}>{children ?? status}</span>;
}

export function Spinner({ label = "Loading" }) {
  return <div className="muted" role="status">{label}…</div>;
}

export function ErrorBox({ error, children }) {
  if (!error && !children) return null;
  return (
    <div className="callout tone-bad" role="alert">
      {error?.message ?? children}
    </div>
  );
}

export function Callout({ tone = "info", children }) {
  return <div className={`callout tone-${tone}`}>{children}</div>;
}

export function Card({ title, actions, children, className = "" }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function Table({ headers, rows, empty = "Nothing to show." }) {
  if (!rows.length) return <p className="muted">{empty}</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>{headers.map((h) => <th key={h}>{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((cells, i) => (
            <tr key={i}>{cells.map((c, j) => <td key={j}>{c}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Copies a shell command, for things the browser must not do itself
// (like approving a tier 3 action).
export function CommandLine({ command }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* Clipboard blocked: the command is still selectable. */
    }
  };
  return (
    <div className="command">
      <code>{command}</code>
      <button type="button" className="button small" onClick={copy}>{copied ? "Copied" : "Copy"}</button>
    </div>
  );
}

// The validity checks of one preset, as the loader reports them.
export function Checks({ checks }) {
  const passed = checks.filter((c) => c.status === "passed").length;
  return (
    <>
      <p className="muted">{passed} of {checks.length} passed</p>
      <ul className="checks">
        {checks.map((c) => (
          <li key={c.id} className={`check check-${c.status}`}>
            <span className="check-mark" aria-hidden="true">
              {c.status === "passed" ? "✓" : c.status === "failed" ? "✕" : "–"}
            </span>
            <div>
              <div>{c.label}</div>
              {c.status === "not_checked" && <div className="muted small">Not checked: an earlier check failed.</div>}
              {c.problems.map((p, i) => <div key={i} className="problem">{p}</div>)}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

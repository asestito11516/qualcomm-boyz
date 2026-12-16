// Small building blocks shared by the pages.
import { useState } from "react";

import { formatTime } from "./format.js";

const TONE = {
  passed: "good", done: "good", valid: "good", online: "good", completed: "good",
  failed: "bad", error: "bad", invalid: "bad", offline: "bad",
  missing: "warn", stale: "warn", awaiting_approval: "warn", pending: "info", retrying: "info",
  recorded: "info", not_stored: "neutral", no_reading: "neutral", not_checked: "neutral",
  pass: "good", dut_defect: "bad", station_setup: "warn", intermittent: "warn", unknown: "neutral",
  warning: "warn", blocked: "warn", healthy: "good", unhealthy: "bad",
  "station/setup": "warn", DUT: "bad", untagged: "neutral",
  // Audit log outcomes (src/teststation/audit.py).
  approved: "good", authorized: "info", approval_required: "warn",
  denied_bounds: "bad", denied_unknown: "bad",
  // Long-duration run states (src/teststation/cluster/longrun.py).
  running: "info", stopped: "warn",
};

export const toneOf = (status) => TONE[status] ?? "neutral";

// "awaiting_approval" -> "Awaiting approval".
export const humanize = (text) => {
  const s = String(text ?? "").replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};

// The four nodes in the order a run passes through them, with the step
// each one performs.
export const NODES = [
  ["executor", "Executor", "Run"],
  ["monitor", "Monitor", "Measure"],
  ["triage", "Triage", "Classify"],
  ["reasoner_reporter", "Reporter", "Report"],
];
export const ROLE_LABEL = Object.fromEntries(NODES.map(([role, name]) => [role, name]));

// A circle as a path, so every icon is a single <path>.
const circle = (cx, cy, r) => `M${cx - r} ${cy}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0`;

// Small line icons, drawn inline so the app needs nothing from outside.
const ICON_PATHS = {
  check: "M5 12.5l4.5 4.5L19 7.5",
  cross: "M7 7l10 10M17 7L7 17",
  alert: "M12 4l9 16H3zM12 10v4M12 17.5v.5",
  info: circle(12, 12, 9) + "M12 11v5M12 8v.5",
  question: "M9 9.5a3 3 0 1 1 4.2 2.7c-.7.4-1.2 1-1.2 1.8v.5M12 18v.5",
  minus: "M7 12h10",
  dot: circle(12, 12, 3),
  key: "M14.5 9.5a4 4 0 1 0-3 3.9L13 15h2v2h2v2h3v-3l-6.1-6.1",
  pause: "M9 6v12M15 6v12",
  play: "M8 5.5v13l11-6.5z",
  block: circle(12, 12, 9) + "M5.7 5.7l12.6 12.6",
  shield: "M12 3l8 3v6c0 4.5-3.4 8-8 9c-4.6-1-8-4.5-8-9V6z",
  copy: "M9 9h10v10H9zM5 15V5h10",
  gauge: "M4 16a8 8 0 1 1 16 0M12 16l4.5-4.5",
  home: "M4 11l8-7 8 7v9h-5v-6h-6v6H4z",
  file: "M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6",
  activity: "M3 12h4l3-8 4 16 3-8h4",
  cluster: circle(5, 12, 2) + circle(12, 12, 2) + circle(19, 12, 2) + "M7 12h3M14 12h3",
  server: "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01",
  refresh: "M20 12a8 8 0 1 1-2.4-5.7M20 4v5h-5",
  plus: "M12 5v14M5 12h14",
  edit: "M4 20h4L19 9l-4-4L4 16zM14 6l4 4",
  bolt: "M13 3L5 14h6l-1 7 8-11h-6z",
  plug: "M9 3v5M15 3v5M7 8h10v3a5 5 0 0 1-10 0zM12 16v5",
  thermo: "M10 14V5a2 2 0 1 1 4 0v9a4 4 0 1 1-4 0z",
  clock: circle(12, 12, 9) + "M12 7.5V12l3 2",
  chevron: "M9 6l6 6-6 6",
  arrow: "M5 12h14M13 6l6 6-6 6",
  send: "M21 3L10 14M21 3l-7 18-4-7-7-4z",
  wave: "M3 12c2-6 4-6 6 0s4 6 6 0 4-6 6 0",
  tag: "M3 12V4h8l10 10-8 8zM7.5 7.5h.01",
  chip: "M7 7h10v10H7zM9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4",
  sun: circle(12, 12, 4) + "M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4",
  moon: "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z",
  screen: "M3 5h18v11H3zM8 20h8M12 16v4",
};

export function Icon({ name, size = 18, className = "" }) {
  return (
    <svg className={`icon ${className}`} width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICON_PATHS[name] ?? ICON_PATHS.dot} />
    </svg>
  );
}

const STATUS_ICON = {
  passed: "check", done: "check", valid: "check", healthy: "check", pass: "check", online: "check",
  failed: "cross", error: "cross", invalid: "cross", offline: "cross", unhealthy: "cross",
  missing: "question", no_reading: "question", warning: "alert", stale: "alert", blocked: "block",
  not_checked: "minus", recorded: "dot", pending: "clock", awaiting_approval: "key", not_stored: "dot",
};

// A status as a coloured circle with an icon, readable without the words.
export function StatusIcon({ status, size = 28, title }) {
  return (
    <span className={`status-icon tone-${toneOf(status)}`} style={{ "--size": `${size}px` }}
      title={title ?? humanize(status)}>
      <Icon name={STATUS_ICON[status] ?? "dot"} size={Math.round(size * 0.58)} />
    </span>
  );
}

export function Badge({ status, children }) {
  return <span className={`badge tone-${toneOf(status)}`}>{children ?? humanize(status)}</span>;
}

export function Spinner({ label = "Loading" }) {
  return (
    <div className="spinner" role="status">
      <span className="spinner-ring" aria-hidden="true" />
      {label}…
    </div>
  );
}

const CALLOUT_ICON = { good: "check", bad: "alert", warn: "alert", info: "info", neutral: "info" };

export function Callout({ tone = "info", icon, title, role, children }) {
  return (
    <div className={`callout tone-${tone}`} role={role}>
      <Icon name={icon ?? CALLOUT_ICON[tone]} className="callout-icon" />
      <div className="callout-body">
        {title && <p className="callout-title">{title}</p>}
        {children}
      </div>
    </div>
  );
}

export function ErrorBox({ error, children }) {
  if (!error && !children) return null;
  return <Callout tone="bad" role="alert">{error?.message ?? children}</Callout>;
}

// The top of every page: what it is, one line on what it is for, and its
// buttons.
export function PageHeader({ title, subtitle, crumbs, actions }) {
  return (
    <header className="page-head">
      <div>
        {crumbs && <p className="crumbs">{crumbs}</p>}
        <h1>{title}</h1>
        {subtitle && <p className="page-sub">{subtitle}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </header>
  );
}

export function Card({ title, subtitle, icon, actions, children, className = "" }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          <div>
            {title && (
              <h2>
                {icon && <span className="card-icon"><Icon name={icon} size={18} /></span>}
                {title}
              </h2>
            )}
            {subtitle && <p className="card-sub">{subtitle}</p>}
          </div>
          {actions && <div className="actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

// Nothing to show: an icon, a short line, and what to do about it.
export function Empty({ icon = "info", title, children }) {
  return (
    <div className="empty">
      <Icon name={icon} size={28} />
      <p>{title}</p>
      {children && <p className="muted small">{children}</p>}
    </div>
  );
}

// One labelled value in a grid of them.
export function Tile({ icon, label, children }) {
  return (
    <div className="tile">
      <span className="tile-label">{icon && <Icon name={icon} size={14} />}{label}</span>
      <span className="tile-value">{children}</span>
    </div>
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

export function CopyButton({ text, label = "Copy" }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* Clipboard blocked: the text is still on screen to select. */
    }
  };
  return (
    <button type="button" className="button small" onClick={copy}>
      <Icon name={copied ? "check" : "copy"} size={14} /> {copied ? "Copied" : label}
    </button>
  );
}

// Copies a shell command, for things the browser must not do itself
// (like approving a tier 3 action).
export function CommandLine({ command }) {
  return (
    <div className="command">
      <code>{command}</code>
      <CopyButton text={command} />
    </div>
  );
}

// The validity checks of one preset, as the loader reports them. When
// every check passed they fold away behind one line.
export function Checks({ checks }) {
  const passed = checks.filter((c) => c.status === "passed").length;
  const list = (
    <ul className="checklist">
      {checks.map((c) => (
        <li key={c.id} className={`check-${c.status}`}>
          <StatusIcon status={c.status} size={22} />
          <div>
            <div>{c.label}</div>
            {c.status === "not_checked" && <div className="muted small">Not checked: an earlier check failed.</div>}
            {c.problems.map((p, i) => <div key={i} className="problem">{p}</div>)}
          </div>
        </li>
      ))}
    </ul>
  );
  if (passed === checks.length) {
    return (
      <details className="disclosure">
        <summary><StatusIcon status="passed" size={22} /> All {checks.length} checks passed</summary>
        {list}
      </details>
    );
  }
  return (
    <>
      <p className="checks-summary">{passed} of {checks.length} checks passed</p>
      {list}
    </>
  );
}

// Who a failure belongs to (src/teststation/cluster/health.py): the
// station or its setup, or the device under test.
export const TAG_LABEL = { DUT: "Device fault", "station/setup": "Station fault" };

export function TagBadge({ tag }) {
  return (
    <span className={`badge tone-${toneOf(tag ?? "untagged")}`}
      title={tag ? `Tagged ${tag}` : "Untagged: not pinned on the station or the device"}>
      <Icon name="tag" size={12} />
      {TAG_LABEL[tag] ?? (tag || "Cause unknown")}
    </span>
  );
}

export const HEALTH_CHECK_LABEL = {
  node_up: "Node up",
  station_sensors: "Station sensors",
  station_limits: "Station limits",
  reference_sensor: "Reference probe responding",
  reference_sane: "Reference reading sane",
};

// A station health result: overall, then every check with what it found.
// With collapsible, a healthy result folds away behind its summary.
export function HealthChecks({ health, collapsible = false }) {
  if (!health) return <Callout tone="neutral">No station health check was recorded.</Callout>;
  const passed = health.checks.filter((c) => c.status === "passed").length;
  const summary = (
    <div className="health-summary">
      <StatusIcon status={health.healthy ? "healthy" : "unhealthy"} size={34} />
      <div>
        <div className="health-title">
          <strong>{health.healthy ? "Station healthy" : "Station unhealthy"}</strong>
          {!health.healthy && <TagBadge tag="station/setup" />}
        </div>
        <div className="muted small">
          {passed} of {health.checks.length} checks passed · checked {formatTime(health.checked_at)}
        </div>
      </div>
    </div>
  );
  const grid = (
    <ul className="checkgrid">
      {health.checks.map((c, i) => (
        <li key={i} className={`checktile check-${c.status}`}>
          <StatusIcon status={c.status} size={24} />
          <div>
            <div className="checktile-title">
              {HEALTH_CHECK_LABEL[c.check] ?? c.check}{" "}
              <span className="muted small">{ROLE_LABEL[c.target] ?? c.target}</span>
            </div>
            <div className={c.status === "failed" ? "problem" : "muted small"}>{c.detail}</div>
          </div>
        </li>
      ))}
    </ul>
  );
  if (collapsible && health.healthy) {
    return (
      <details className="disclosure">
        <summary>{summary}</summary>
        {grid}
      </details>
    );
  }
  return <>{summary}{grid}</>;
}

// The four nodes in a row, coloured by whether they answer, optionally
// with how many runs each one is holding and its address.
export function NodePipeline({ nodes, counts = {}, showUrl = false }) {
  const byRole = Object.fromEntries(nodes.map((n) => [n.role, n]));
  return (
    <ol className="pipe">
      {NODES.map(([role, name, step]) => {
        const node = byRole[role];
        const up = node?.online;
        const count = counts[role] ?? 0;
        return (
          <li key={role} className={`pipe-node ${up ? "up" : "down"}`}>
            <span className="pipe-circle"><Icon name={up ? "check" : "cross"} size={22} /></span>
            <span className="pipe-name">{name}</span>
            <span className="pipe-step">{up ? step : "Offline"}</span>
            {count > 0 && <span className="pipe-here">{count} run{count === 1 ? "" : "s"} here</span>}
            {showUrl && node && <span className="pipe-url">{node.url.replace(/^https?:\/\//, "")}</span>}
          </li>
        );
      })}
    </ol>
  );
}

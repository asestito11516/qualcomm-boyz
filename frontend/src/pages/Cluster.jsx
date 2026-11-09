// The four-node cluster: which nodes are up, a form to send a run to the
// executor, and what each node has processed. Tier 3 actions are shown
// waiting for approval with the shell command to approve them; the
// browser cannot approve anything (see docs/cluster.md). The audit log at
// the bottom shows who did what in each run, and who approved it.
import { useEffect, useMemo, useState } from "react";

import { api } from "../api.js";
import { Badge, Callout, Card, CommandLine, ErrorBox, Spinner, Table } from "../components.jsx";
import { formatTime } from "../format.js";
import { useApi } from "../useApi.js";

// Actions other roles run on their own; a client cannot ask for them.
const INTERNAL = new Set(["read_reference", "classify", "draft_report"]);

// Starting arguments for actions whose policy has no bounds to build them from.
const TEMPLATES = { read_pin: { pin: 3 } };

const TIER_TEXT = {
  1: "Tier 1 · runs automatically",
  2: "Tier 2 · runs automatically within the bounds",
  3: "Tier 3 · waits for a local operator approval",
};

// The triage classifier's answers (src/teststation/cluster/classifier.py).
const CATEGORY_LABEL = {
  pass: "Pass",
  station_setup: "Station / setup",
  dut_defect: "DUT defect",
  intermittent: "Intermittent",
  unknown: "Unknown",
};

const FAULT_LABEL = {
  none: "None",
  out_of_range: "Out of range (consistent)",
  intermittent: "Intermittent glitch",
  no_signal: "No signal (0 V)",
  noisy: "Noisy readings",
  bad_probe: "Bad probe (12 V)",
};

const ROLE_LABEL = {
  executor: "Executor",
  monitor: "Monitor",
  triage: "Triage",
  reasoner_reporter: "Reasoner / Reporter",
};

function startingArguments(action, rule) {
  if (rule?.bounds) {
    return Object.fromEntries(Object.entries(rule.bounds).map(([key, [lo]]) => [key, lo]));
  }
  return TEMPLATES[action] ?? {};
}

function Nodes({ cluster }) {
  const nodes = cluster.nodes;
  return (
    <div className="pipeline">
      {nodes.map((n, i) => (
        <div key={n.role} className="pipeline-step">
          <div className={`node ${n.online ? "up" : "down"}`}>
            <span className={`dot ${n.online ? "up" : "down"}`} aria-hidden="true" />
            <div>
              <div className="node-name">{ROLE_LABEL[n.role] ?? n.role}</div>
              <div className="muted small mono">{n.url}</div>
            </div>
            <Badge status={n.online ? "online" : "offline"}>{n.online ? "online" : "offline"}</Badge>
          </div>
          {i < nodes.length - 1 && <span className="arrow" aria-hidden="true">→</span>}
        </div>
      ))}
    </div>
  );
}

function SubmitForm({ policy, faults, executorOnline, onSubmitted }) {
  const actions = useMemo(
    () => Object.entries(policy ?? {}).filter(([name]) => !INTERNAL.has(name)),
    [policy],
  );
  const [action, setAction] = useState("simulate_dut");
  const [args, setArgs] = useState("{}");
  const [runId, setRunId] = useState("");
  const [fault, setFault] = useState("none");
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const rule = policy?.[action];

  useEffect(() => {
    setArgs(JSON.stringify(startingArguments(action, policy?.[action]), null, 2));
  }, [action, policy]);

  const submit = async (e) => {
    e.preventDefault();
    setError(null);
    setResult(null);
    let parsed;
    try {
      parsed = JSON.parse(args);
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) throw new Error();
    } catch {
      setError(new Error("Arguments must be a JSON object, e.g. {\"pin\": 3}."));
      return;
    }
    setBusy(true);
    try {
      const ack = await api.submit(action, parsed, runId.trim(), fault);
      setResult(ack);
      onSubmitted();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="form">
      <label>
        <span>Action</span>
        <select value={action} onChange={(e) => setAction(e.target.value)}>
          {actions.map(([name, r]) => <option key={name} value={name}>{name} (tier {r.tier})</option>)}
        </select>
      </label>
      {rule && <p className="muted small">{TIER_TEXT[rule.tier]}</p>}
      {rule?.bounds && (
        <p className="muted small">
          Policy bounds: {Object.entries(rule.bounds).map(([k, [lo, hi]]) => `${k} ${lo}–${hi}`).join(", ")}.
          The station limits on the executor may be tighter.
        </p>
      )}
      <label>
        <span>Arguments (JSON)</span>
        <textarea className="code-editor short" value={args} onChange={(e) => setArgs(e.target.value)}
          spellCheck={false} />
      </label>
      <label>
        <span>Simulated fault <span className="muted small">(simulation only)</span></span>
        <select value={fault} onChange={(e) => setFault(e.target.value)}>
          {(faults ?? ["none"]).map((f) => <option key={f} value={f}>{FAULT_LABEL[f] ?? f}</option>)}
        </select>
      </label>
      <p className="muted small">
        Shapes the monitor's readings so the triage classifier can be checked against a known cause.
      </p>
      <label>
        <span>Run id <span className="muted small">(optional)</span></span>
        <input value={runId} onChange={(e) => setRunId(e.target.value)} placeholder="web-…" />
      </label>
      <div className="actions">
        <button type="submit" className="button primary" disabled={busy || !executorOnline}>
          {busy ? "Sending…" : "Send to executor"}
        </button>
      </div>
      {!executorOnline && <p className="muted small">The executor is offline.</p>}
      <ErrorBox error={error} />
      {result && (
        <Callout tone="good">
          Accepted as run <code>{result.run_id}</code>, message <code>{result.message_id}</code>
          {result.duplicate ? " (already received before)" : ""}.
        </Callout>
      )}
    </form>
  );
}

function TriageResult({ triage }) {
  if (!triage?.classification) return null;
  const c = triage.classification;
  return (
    <span className="triage">
      <Badge status={c}>{CATEGORY_LABEL[c] ?? c}</Badge>
      {c !== "pass" && (
        <span className="muted small">
          {Math.round(triage.confidence * 100)}% confidence
          {c === "unknown" && triage.best_guess && ` · best guess ${CATEGORY_LABEL[triage.best_guess]}`}
        </span>
      )}
    </span>
  );
}

// Why the classifier chose what it did: each category's score against the
// threshold, and the evidence behind it.
function TriageDetail({ triage }) {
  return (
    <div className="triage-detail">
      <div className="scores">
        {Object.entries(triage.scores).map(([category, score]) => (
          <div key={category} className="score">
            <span className="score-label small">{CATEGORY_LABEL[category]}</span>
            <span className="score-bar" aria-hidden="true">
              <span className="score-fill" style={{ width: `${score * 100}%` }} />
              <span className="score-threshold" style={{ left: `${triage.threshold * 100}%` }} />
            </span>
            <span className="small mono">{Math.round(score * 100)}%</span>
          </div>
        ))}
      </div>
      <p className="muted small">
        Line marks the {Math.round(triage.threshold * 100)}% threshold; below it the answer is “unknown”.
        Took {triage.latency_ms} ms of a {triage.latency_budget_ms} ms budget
        {triage.within_budget ? "." : " — over budget."}
      </p>
      {triage.reasons.length > 0 && (
        <ul className="reasons small">
          {triage.reasons.map((r, i) => (
            <li key={i}>{r.category && <strong>{CATEGORY_LABEL[r.category]}: </strong>}{r.reason}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function summary(role, row) {
  const p = row.payload;
  if (!p) return "";
  if (role === "executor") return p.execution ? JSON.stringify(p.execution) : "";
  if (role === "monitor") {
    if (!p.reference) return "";
    const r = p.reference;
    return `${(r.samples ?? [r.voltage_v]).join(", ")} V (limits ${r.min_v}–${r.max_v} V)`;
  }
  if (role === "triage") return <TriageResult triage={p.triage} />;
  if (role === "reasoner_reporter") return p.report?.summary ?? "";
  return "";
}

function Results({ roles, nodes }) {
  const [role, setRole] = useState("executor");
  const online = nodes.find((n) => n.role === role)?.online;
  const results = useApi(() => api.nodeResults(role), { interval: 2000, deps: [role] });
  const [open, setOpen] = useState(null);
  const rows = online ? [...(results.data ?? [])].reverse() : [];

  return (
    <>
      <div className="tabs" role="tablist">
        {roles.map((r) => (
          <button key={r} type="button" role="tab" aria-selected={role === r}
            className={`tab ${role === r ? "on" : ""}`} onClick={() => setRole(r)}>
            {ROLE_LABEL[r] ?? r}
          </button>
        ))}
      </div>
      {!online ? (
        <p className="muted">{ROLE_LABEL[role]} is offline.</p>
      ) : results.loading && !results.data ? (
        <Spinner />
      ) : rows.length === 0 ? (
        <p className="muted">Nothing processed yet.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Message</th><th>State</th><th>Result</th><th /></tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <ResultRow key={row.message_id} role={role} row={row}
                  open={open === row.message_id}
                  onToggle={() => setOpen(open === row.message_id ? null : row.message_id)} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function ResultRow({ role, row, open, onToggle }) {
  return (
    <>
      <tr>
        <td><code title={row.message_id}>{row.message_id.slice(0, 8)}</code></td>
        <td><Badge status={row.state}>{row.state.replace("_", " ")}</Badge></td>
        <td className="wrap">
          {row.error ? <span className="problem">{row.error}</span> : summary(role, row)}
        </td>
        <td>
          {row.payload && (
            <button type="button" className="button small" onClick={onToggle} aria-expanded={open}>
              {open ? "Hide" : role === "triage" ? "Why" : "Payload"}
            </button>
          )}
        </td>
      </tr>
      {row.state === "awaiting_approval" && (
        <tr className="subrow">
          <td colSpan={4}>
            <p className="small">
              Approve only from a trusted local shell on the executor's machine. The command shows the
              stored request and asks you to type APPROVE. Replace YOUR_NAME with your name; it is
              recorded as the approver in the audit log:
            </p>
            <CommandLine
              command={`teststation approve data/nodes/executor.sqlite3 ${row.message_id} --by YOUR_NAME`} />
          </td>
        </tr>
      )}
      {open && (
        <tr className="subrow">
          <td colSpan={4}>
            {role === "triage" && row.payload.triage?.scores && <TriageDetail triage={row.payload.triage} />}
            <details>
              <summary className="small">Full payload</summary>
              <pre className="json">{JSON.stringify(row.payload, null, 2)}</pre>
            </details>
          </td>
        </tr>
      )}
    </>
  );
}

// The audit log (SCRUM-31): every action each node took, every human
// approval, and who approved what, merged from all nodes by time. Read
// only; it can be filtered by run and by approver, and exported as CSV
// with the same filters.
function AuditLog() {
  const [run, setRun] = useState("");
  const [approver, setApprover] = useState("");
  // Spaces around a pasted id or name would match nothing.
  const filters = [run.trim(), approver.trim()];
  const audit = useApi(() => api.audit(...filters), { interval: 2000, deps: filters });
  const entries = audit.data?.entries ?? [];
  const unreachable = audit.data?.unreachable ?? [];

  return (
    <Card title="Audit log" actions={
      // A link, not a fetch: "download" makes the browser save the file.
      <a className="button" href={api.auditCsvUrl(...filters)} download>Export CSV</a>
    }>
      <div className="form audit-filters">
        <label>
          <span>Run id</span>
          <input value={run} onChange={(e) => setRun(e.target.value)} placeholder="every run" />
        </label>
        <label>
          <span>Approver</span>
          <input value={approver} onChange={(e) => setApprover(e.target.value)} placeholder="anyone" />
        </label>
      </div>
      <ErrorBox error={audit.error} />
      {unreachable.length > 0 && (
        <Callout tone="warn">
          Not shown, because these nodes are offline: {unreachable.map((r) => ROLE_LABEL[r] ?? r).join(", ")}.
        </Callout>
      )}
      {audit.loading && !audit.data ? (
        <Spinner />
      ) : (
        <Table
          headers={["Time", "Run", "Actor", "Action", "Tier", "Outcome", "Approver"]}
          empty={run || approver ? "No entries match these filters." : "Nothing recorded yet."}
          // Newest first, like the processed messages above.
          rows={[...entries].reverse().map((e) => [
            <span className="small">{formatTime(e.ts)}</span>,
            <code>{e.run_id}</code>,
            <>{e.actor} <span className="muted small">{ROLE_LABEL[e.actor_name] ?? e.actor_name}</span></>,
            <code>{e.action}</code>,
            e.tier ?? "",
            <Badge status={e.outcome}>{e.outcome.replaceAll("_", " ")}</Badge>,
            e.approver ?? "",
          ])}
        />
      )}
    </Card>
  );
}

export default function Cluster() {
  const cluster = useApi(api.cluster, { interval: 2000 });
  const policy = useApi(api.actions);
  const nodes = cluster.data?.nodes ?? [];
  const anyOnline = nodes.some((n) => n.online);
  const executorOnline = nodes.find((n) => n.role === "executor")?.online ?? false;

  return (
    <>
      <header className="page-head">
        <h1>Cluster</h1>
      </header>
      <ErrorBox error={cluster.error || policy.error} />
      {!cluster.data ? (
        <Spinner />
      ) : (
        <>
          <Card title="Nodes">
            {nodes.length === 0 ? (
              <Callout tone="warn">No nodes in config/cluster.json.</Callout>
            ) : (
              <Nodes cluster={cluster.data} />
            )}
            {!anyOnline && nodes.length > 0 && (
              <div className="help">
                <p>No node is running. Start each role in its own terminal, from the repository root:</p>
                <CommandLine command="teststation node --role executor --limits config/stations/station_1.json" />
                <CommandLine command="teststation node --role monitor" />
                <CommandLine command="teststation node --role triage" />
                <CommandLine command="teststation node --role reasoner_reporter" />
              </div>
            )}
          </Card>
          <div className="two-col">
            <Card title="Send a run">
              <SubmitForm policy={policy.data?.policy} faults={policy.data?.simulated_faults}
                executorOnline={executorOnline} onSubmitted={cluster.reload} />
            </Card>
            <Card title="Processed messages">
              <Results roles={cluster.data.roles} nodes={nodes} />
            </Card>
          </div>
          <AuditLog />
        </>
      )}
    </>
  );
}

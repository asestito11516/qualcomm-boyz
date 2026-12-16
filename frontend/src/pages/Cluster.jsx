// The four-node cluster: which nodes are up, the station's health check,
// a form to send a run to the executor, and what each node has processed.
// A run is only sent when the station passes its health check; otherwise
// it is blocked with the reason, tagged station/setup. Tier 3 actions are shown
// waiting for approval; approve them on the Dashboard or with the shell
// command (see docs/cluster.md). The audit log at
// the bottom shows who did what in each run, and who approved it.
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api.js";
import {
  Badge, Callout, Card, CommandLine, ErrorBox, HealthChecks, Icon, NodePipeline, PageHeader, ROLE_LABEL, Spinner,
  Table, TagBadge, humanize,
} from "../components.jsx";
import { formatTime } from "../format.js";
import { useApi } from "../useApi.js";
import ClassifierSuite from "./ClassifierSuite.jsx";
import LongRuns from "./LongRuns.jsx";
import StationCommunication from "./StationCommunication.jsx";

// Actions other roles run on their own; a client cannot ask for them.
const INTERNAL = new Set(["read_reference", "classify", "draft_report"]);

// Starting arguments for actions whose policy has no bounds to build them from.
const TEMPLATES = { read_pin: { pin: 3 } };

const TIER = {
  1: ["good", "Runs straight away."],
  2: ["info", "Runs straight away, within the bounds below."],
  3: ["warn", "Waits until an operator approves it on the executor's machine."],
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

// Station faults the nodes' self-tests can simulate (cluster/roles.py).
const STATION_FAULT_LABEL = {
  none: "None",
  sensor_silent: "Reference probe silent",
  reference_drift: "Reference drifted (2.7 V)",
  bad_probe: "Bad probe (12 V)",
  overheated: "Station overheated (75 °C)",
};

function startingArguments(action, rule) {
  if (rule?.bounds) {
    return Object.fromEntries(Object.entries(rule.bounds).map(([key, [lo]]) => [key, lo]));
  }
  return TEMPLATES[action] ?? {};
}

function StationHealth() {
  const health = useApi(() => api.health(), { interval: 5000 });
  return (
    <Card icon="shield" title="Station health"
      subtitle="Checked before every run. An unhealthy station blocks the run, so a setup problem is never blamed on the device."
      actions={<button type="button" className="button small" onClick={health.reload}><Icon name="refresh" size={14} />Check now</button>}>
      <ErrorBox error={health.error} />
      {health.data ? <HealthChecks health={health.data} /> : <Spinner />}
    </Card>
  );
}

function SubmitForm({ policy, faults, stationFaults, executorOnline, onSubmitted }) {
  const actions = useMemo(
    () => Object.entries(policy ?? {}).filter(([name]) => !INTERNAL.has(name)),
    [policy],
  );
  const [action, setAction] = useState("simulate_dut");
  const [args, setArgs] = useState("{}");
  const [runId, setRunId] = useState("");
  const [fault, setFault] = useState("none");
  const [stationFault, setStationFault] = useState("none");
  const [result, setResult] = useState(null);
  const [blocked, setBlocked] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const rule = policy?.[action];
  const simulating = fault !== "none" || stationFault !== "none";

  useEffect(() => {
    setArgs(JSON.stringify(startingArguments(action, policy?.[action]), null, 2));
  }, [action, policy]);

  const submit = async (e) => {
    e.preventDefault();
    setError(null);
    setResult(null);
    setBlocked(null);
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
      const ack = await api.submit(action, parsed, runId.trim(), fault, stationFault);
      setResult(ack);
      onSubmitted();
    } catch (err) {
      if (err.status === 409 && err.body?.health) {
        setBlocked(err.body);
        onSubmitted();
      } else {
        setError(err);
      }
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
      {rule && (
        <p className="field-hint">
          <span className={`badge tone-${TIER[rule.tier][0]}`}>Tier {rule.tier}</span>
          {TIER[rule.tier][1]}
        </p>
      )}
      {rule?.bounds && (
        <p className="field-hint">
          Bounds: {Object.entries(rule.bounds).map(([k, [lo, hi]]) => `${k} ${lo}–${hi}`).join(", ")}. The
          station limits on the executor may be tighter.
        </p>
      )}
      <label>
        <span>Arguments (JSON)</span>
        <textarea className="code-editor short" value={args} onChange={(e) => setArgs(e.target.value)}
          spellCheck={false} />
      </label>
      <details className="disclosure boxed">
        <summary>
          <Icon name="wave" size={16} /> Simulate a problem
          {simulating ? <span className="badge tone-warn">On</span> : <span className="muted small">for demos</span>}
        </summary>
        <div className="form">
          <label>
            <span>Device fault</span>
            <select value={fault} onChange={(e) => setFault(e.target.value)}>
              {(faults ?? ["none"]).map((f) => <option key={f} value={f}>{FAULT_LABEL[f] ?? f}</option>)}
            </select>
          </label>
          <p className="field-hint">Shapes the monitor's readings, to check the classifier against a known cause.</p>
          <label>
            <span>Station fault</span>
            <select value={stationFault} onChange={(e) => setStationFault(e.target.value)}>
              {(stationFaults ?? ["none"]).map((f) => <option key={f} value={f}>{STATION_FAULT_LABEL[f] ?? f}</option>)}
            </select>
          </label>
          <p className="field-hint">Makes the pre-run health check fail, to show a run being blocked.</p>
        </div>
      </details>
      <label>
        <span>Run id <span className="muted small">(optional)</span></span>
        <input value={runId} onChange={(e) => setRunId(e.target.value)} placeholder="web-…" />
      </label>
      <div className="actions">
        <button type="submit" className="button primary" disabled={busy || !executorOnline}>
          <Icon name="send" size={16} />{busy ? "Sending…" : "Send to executor"}
        </button>
        {!executorOnline && <span className="muted small">The executor is offline.</span>}
      </div>
      <ErrorBox error={error} />
      {result && (
        <Callout tone="good" title={`Run ${result.run_id} sent`}>
          The station passed its health check and the executor accepted it
          {result.duplicate ? " (it had already received this one)" : ""}. Follow it on the Dashboard.
        </Callout>
      )}
      {blocked && (
        <Callout tone="bad" role="alert" icon="block" title={`Run ${blocked.run_id} was blocked`}>
          <p>
            The station failed its pre-run health check, so nothing was run and this is not a device
            failure. <TagBadge tag={blocked.tag} />
          </p>
          <ul>{blocked.problems.map((p, i) => <li key={i}>{p}</li>)}</ul>
          <p className="small">
            {blocked.recorded
              ? "The executor recorded it as blocked, with the health result attached."
              : "The executor is not reachable, so it has no record of this run."}
          </p>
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
      {c !== "pass" && <TagBadge tag={triage.tag} />}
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
      <div className="tscores">
        {Object.entries(triage.scores).map(([category, score]) => (
          <div key={category} className="tscore">
            <span className="small">{CATEGORY_LABEL[category]}</span>
            <span className="tscore-bar" aria-hidden="true">
              <span className="tscore-fill" style={{ width: `${score * 100}%` }} />
              <span className="tscore-threshold" style={{ left: `${triage.threshold * 100}%` }} />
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
  if (role === "executor") {
    // e.g. {"mode": "simulation", "dut_response": "hello"} -> "Simulation · dut response: hello".
    if (!p.execution) return "";
    const { mode, ...rest } = p.execution;
    const parts = Object.entries(rest).map(([k, v]) => `${k.replace(/_/g, " ")}: ${typeof v === "object" ? JSON.stringify(v) : v}`);
    return [mode && humanize(mode), ...parts].filter(Boolean).join(" · ");
  }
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
      <div className="segmented wide" role="tablist">
        {roles.map((r) => (
          <button key={r} type="button" role="tab" aria-selected={role === r}
            className={role === r ? "on" : ""} onClick={() => setRole(r)}>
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
  let status = row.state === "pending" && row.retry_of ? "retrying" : row.state;
  if (status === "done") {
    status = "processed";
    if (role === "reasoner_reporter" && row.payload?.report) {
      status = row.payload.triage?.result === "pass" ? "done" : "failed";
    }
  }
  return (
    <>
      <tr>
        <td><code title={row.message_id}>{row.message_id.slice(0, 8)}</code></td>
        <td><Badge status={status} /></td>
        <td className="wrap">
          {row.error ? <span className="cell-error" title={row.error}>{row.error}</span> : summary(role, row)}
        </td>
        <td>
          {row.payload && (
            <button type="button" className="button small" onClick={onToggle} aria-expanded={open}>
              {open ? "Hide" : role === "triage" ? "Why?" : "Details"}
            </button>
          )}
        </td>
      </tr>
      {row.state === "awaiting_approval" && (
        <tr className="subrow">
          <td colSpan={4}>
            <p className="small">
              Approve it on the <Link to="/dashboard">Dashboard</Link>, or
              from a trusted local shell on the executor's machine. The command shows the stored request and
              asks you to type APPROVE. Replace YOUR_NAME with your name; it is recorded as the approver in
              the audit log:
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
            {role === "reasoner_reporter" && row.payload.report?.retry_history?.length > 0 && (
              <>
                <h3>Retry history</h3>
                <p className="small">Retry classification: {humanize(row.payload.report.retry_classification)}</p>
                <ul className="small">
                  {row.payload.report.retry_history.map((attempt) => (
                    <li key={attempt.attempt}>
                      Attempt {attempt.attempt}: {humanize(attempt.result)}
                      {attempt.result === "fail" && ` · ${humanize(attempt.classification)}`}
                      {attempt.reason && ` · ${attempt.reason}`}
                      {attempt.reasons?.length > 0 && <ul>
                        {attempt.reasons.map((reason, index) => <li key={index}>{reason}</li>)}
                      </ul>}
                    </li>
                  ))}
                </ul>
              </>
            )}
            <h3>Station health before this run</h3>
            <HealthChecks health={row.payload.health} collapsible />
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

function Pipeline() {
  const cluster = useApi(api.cluster, { interval: 2000 });
  const policy = useApi(api.actions);
  const nodes = cluster.data?.nodes ?? [];
  const anyOnline = nodes.some((n) => n.online);
  const executorOnline = nodes.find((n) => n.role === "executor")?.online ?? false;

  return (
    <>
      <ErrorBox error={cluster.error || policy.error} />
      {!cluster.data ? (
        <Spinner />
      ) : (
        <>
          <Card icon="cluster" title="Nodes" subtitle="Green answers, red is offline. Updates every 2 seconds.">
            {nodes.length === 0 ? (
              <Callout tone="warn">No nodes in config/cluster.json.</Callout>
            ) : (
              <NodePipeline nodes={nodes} showUrl />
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
          <StationHealth />
          <LongRuns />
          <div className="two-col">
            <Card icon="send" title="Send a run">
              <SubmitForm policy={policy.data?.policy} faults={policy.data?.simulated_faults}
                stationFaults={policy.data?.simulated_station_faults}
                executorOnline={executorOnline} onSubmitted={cluster.reload} />
            </Card>
            <Card icon="activity" title="Processed messages" subtitle="What each node has handled, newest first.">
              <Results roles={cluster.data.roles} nodes={nodes} />
            </Card>
          </div>
          <AuditLog />
        </>
      )}
      <ClassifierSuite />
    </>
  );
}


export default function Cluster() {
  const [view, setView] = useState("communication");
  return (
    <>
      <PageHeader title="Cluster" subtitle="Assign roles, follow live work, and watch the cluster recover when a peer goes offline." />
      <div className="segmented wide" role="tablist" aria-label="Cluster view">
        <button type="button" role="tab" id="communication-tab" aria-controls="communication-panel"
          aria-selected={view === "communication"} className={`${view === "communication" ? "on" : ""}`}
          onClick={() => setView("communication")}>Station communication</button>
        <button type="button" role="tab" id="pipeline-tab" aria-controls="pipeline-panel"
          aria-selected={view === "pipeline"} className={`${view === "pipeline" ? "on" : ""}`}
          onClick={() => setView("pipeline")}>Agent pipeline</button>
      </div>
      <div role="tabpanel" id="communication-panel" aria-labelledby="communication-tab" hidden={view !== "communication"}>
        <StationCommunication />
      </div>
      {view === "pipeline" && <div role="tabpanel" id="pipeline-panel" aria-labelledby="pipeline-tab"><Pipeline /></div>}
    </>
  );
}

// Station status at a glance, for the operator: what's running, what
// failed, and what needs them. Built to be read from across a desk: one
// headline that says whether anything is wrong, then pictures rather than
// sentences (the cluster as four nodes in a row, each run as a progress
// bar, recent results as a coloured strip). Refreshes itself every few
// seconds; all the data comes from /api/dashboard (src/teststation/dashboard.py).
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api.js";
import {
  CopyButton, HEALTH_CHECK_LABEL, Icon, NODES, NodePipeline, ROLE_LABEL, Spinner, StatusIcon, TagBadge,
} from "../components.jsx";
import { formatTime, timeAgo } from "../format.js";
import { useApi } from "../useApi.js";

const REFRESH_MS = 3000;

// How each result looks, in the strip and in the list.
const RESULT = {
  passed: { tone: "good", label: "Passed" },
  failed: { tone: "bad", label: "Failed" },
  blocked: { tone: "warn", label: "Blocked" },
};

// Ticks once a second, so "updated 4 s ago" stays true between refreshes.
function useNow() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

function Panel({ title, aside, children, className = "" }) {
  return (
    <section className={`panel ${className}`}>
      <header className="panel-head">
        <h2>{title}</h2>
        {aside}
      </header>
      {children}
    </section>
  );
}

// The one line that answers "is anything wrong?".
function Headline({ data }) {
  const s = data.summary;
  const errors = data.attention.filter((a) => a.kind === "error").length;
  let tone = "good";
  let icon = "check";
  let title = s.running ? "Running normally" : "All clear";
  let hint = "Nothing needs you right now.";
  if (s.pending_approvals) {
    tone = "warn";
    icon = "key";
    title = s.pending_approvals === 1 ? "1 run is waiting for your approval" : `${s.pending_approvals} runs are waiting for your approval`;
    hint = "Check the request in the card below, then approve it there.";
  }
  if (errors) {
    tone = "bad";
    icon = "alert";
    title = errors === 1 ? "A run stopped with an error" : `${errors} runs stopped with an error`;
    hint = "The card below says where it stopped; the Cluster page has the full message.";
  }
  if (s.nodes_online < s.nodes_total) {
    tone = "bad";
    icon = "alert";
    title = `${s.nodes_total - s.nodes_online} node${s.nodes_total - s.nodes_online === 1 ? " is" : "s are"} offline`;
    hint = "Runs cannot finish until every node is back. The red circle below shows which one.";
  }
  if (!s.healthy) {
    tone = "bad";
    icon = "alert";
    title = "New runs are blocked: the station needs fixing";
    hint = "Fix the failed checks listed below. Runs start again once the station is healthy.";
  }

  return (
    <div className={`headline tone-${tone}`} role="status">
      <span className="headline-icon"><Icon name={icon} size={28} /></span>
      <div className="headline-text">
        <p className="headline-title">{title}</p>
        <p className="headline-facts">{hint}</p>
      </div>
    </div>
  );
}

function LiveIndicator({ error, seenAt, now }) {
  return (
    <p className={`live ${error ? "stale" : ""}`} title={error ? error.message : "Refreshes every 3 seconds"}>
      <span className="live-dot" aria-hidden="true" />
      {error ? "Not updating" : "Live"}
      <span className="live-ago">{seenAt ? timeAgo(new Date(seenAt).toISOString(), now) : ""}</span>
    </p>
  );
}

// The four numbers an operator looks for first: node health, what is
// running, approvals waiting, and how the last N runs went.
function Numbers({ data }) {
  const s = data.summary;
  const v = data.verdicts;
  const passed = v.filter((x) => x.result === "passed").length;
  const failed = v.filter((x) => x.result === "failed").length;
  const blocked = v.filter((x) => x.result === "blocked").length;
  const offline = data.nodes.filter((n) => !n.online).map((n) => ROLE_LABEL[n.role] ?? n.role);
  const first = data.current[0];
  const tiles = [
    {
      icon: "cluster", label: "Nodes online", value: `${s.nodes_online}/${s.nodes_total}`,
      tone: offline.length || !s.healthy ? "bad" : "good",
      detail: offline.length ? `${offline.join(", ")} offline` : s.healthy ? "Station healthy" : "Station unhealthy",
    },
    {
      icon: "play", label: "Running now", value: s.running, tone: "info",
      detail: first ? `${first.run_id}: ${first.label.toLowerCase()}` : "Nothing running",
    },
    {
      icon: "key", label: "Waiting for approval", value: s.pending_approvals,
      tone: s.pending_approvals ? "warn" : "good",
      detail: s.pending_approvals ? "Needs you" : "None",
    },
    {
      icon: "check", label: `Last ${v.length || data.n} results`, value: v.length ? `${passed}/${v.length}` : "–",
      tone: failed || blocked ? "bad" : "good",
      detail: v.length
        ? [`${passed} passed`, failed && `${failed} failed`, blocked && `${blocked} blocked`].filter(Boolean).join(" · ")
        : "No results yet",
    },
  ];
  return (
    <div className="kpis">
      {tiles.map((t) => (
        <div key={t.label} className={`stat static tone-${t.tone}`}>
          <span className="stat-icon"><Icon name={t.icon} size={22} /></span>
          <span className="stat-body">
            <span className="stat-label">{t.label}</span>
            <span className="stat-value">{t.value}</span>
            <span className="stat-detail">{t.detail}</span>
          </span>
        </div>
      ))}
    </div>
  );
}

// One card per thing the operator has to act on.
// A tier 3 action waiting for a human: exactly what it would do, and an
// Approve button. The shell command still works as well.
function ApprovalCard({ approval: a, onDone }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [done, setDone] = useState(false);
  const args = a.request?.arguments ?? {};

  const approve = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.approve(a.message_id, a.request_sha256);
      setDone(true);
      onDone?.();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <h3>Approval needed</h3>
      <p>Run <strong>{a.run_id}</strong> wants to <code>{a.requested}</code>, a tier 3 action.</p>
      <dl className="approval-request">
        <dt>Action</dt><dd><code>{a.request?.action ?? a.requested}</code></dd>
        <dt>Arguments</dt>
        <dd>{Object.keys(args).length ? <code>{JSON.stringify(args)}</code> : <span className="muted">none</span>}</dd>
        {a.request?.rationale && <><dt>Why</dt><dd>{a.request.rationale}</dd></>}
      </dl>
      <details className="small">
        <summary>Full request</summary>
        <pre className="todo-command">{JSON.stringify(a.request, null, 2)}</pre>
      </details>
      {done ? (
        <p className="approval-done"><Icon name="check" size={16} /> Approved. The executor will run it now.</p>
      ) : (
        <>
          {error && <p className="problem small" role="alert">{error.message}</p>}
          <div className="todo-actions approval-actions">
            <button type="button" className="button primary" disabled={busy} onClick={approve}>
              <Icon name="key" size={16} />{busy ? "Approving…" : "Approve"}
            </button>
          </div>
        </>
      )}
      <details className="small">
        <summary>Or approve from a shell on the executor's machine</summary>
        <div className="todo-actions"><CopyButton text={a.command} label="Copy approve command" /></div>
        <code className="todo-command">{a.command}</code>
      </details>
    </>
  );
}

function NeedsYou({ attention, health, onChanged }) {
  if (attention.length === 0) return null;
  return (
    <div className="todo-grid">
      {attention.map((a, i) => (
        <article key={a.message_id ?? i} className={`todo tone-${a.tone}`}>
          <span className="todo-icon">
            <Icon name={a.kind === "approval" ? "key" : "alert"} size={20} />
          </span>
          <div className="todo-body">
            {a.kind === "approval" ? (
              <ApprovalCard approval={a} onDone={onChanged} />
            ) : a.kind === "station" ? (
              <>
                <h3>Station needs fixing</h3>
                <ul className="todo-list">
                  {health.checks.filter((c) => c.status === "failed").map((c, j) => (
                    <li key={j}>
                      <strong>{HEALTH_CHECK_LABEL[c.check] ?? c.check}</strong>
                      <span className="muted"> · {c.target}</span>
                      <div className="small">{c.detail}</div>
                    </li>
                  ))}
                </ul>
              </>
            ) : (
              <>
                <h3>{a.kind === "retry_escalated" ? "Retry needs review" : "Run stopped"}</h3>
                <p>{a.text}</p>
                <Link to="/cluster" className="small">Open the Cluster page</Link>
              </>
            )}
          </div>
        </article>
      ))}
    </div>
  );
}

// The four nodes in a row, coloured by whether they answer, with how
// many runs each one is holding right now.
function Pipeline({ nodes, current, health }) {
  const counts = {};
  for (const run of current) counts[run.role] = (counts[run.role] ?? 0) + 1;
  return (
    <Panel title="Cluster" aside={
      <span className={`chip tone-${health.healthy ? "good" : "bad"}`}>
        <Icon name="shield" size={14} /> Station {health.healthy ? "healthy" : "unhealthy"}
      </span>
    }>
      <NodePipeline nodes={nodes} counts={counts} />
    </Panel>
  );
}

// A run as a bar of four segments: done, here, or still to come.
function RunCard({ run, now }) {
  const at = NODES.findIndex(([role]) => role === run.role);
  const stuck = ["await_approval", "blocked", "error"].includes(run.state);
  return (
    <li className="run-card">
      <div className="run-card-head">
        <span className="run-name">{run.run_id}</span>
        <span className={`chip tone-${run.state === "done" ? "good" : stuck ? (run.state === "await_approval" ? "warn" : "bad") : "info"}`}>
          {run.label}
        </span>
        <span className="run-when">{timeAgo(run.received_at, now)}</span>
      </div>
      <ol className="bar" aria-label={`Step ${at + 1} of 4`}>
        {NODES.map(([role, , step], i) => {
          const state = run.state === "done" || i < at ? "done" : i === at ? (stuck ? "stuck" : "here") : "next";
          return <li key={role} className={`bar-seg ${state}`}><span>{step}</span></li>;
        })}
      </ol>
      {(stuck || run.detail.includes("offline")) && run.state !== "await_approval" && (
        <p className="run-note">{run.detail}</p>
      )}
    </li>
  );
}

function Running({ current, latest, now }) {
  return (
    <Panel title="Running now" aside={<span className="count">{current.length}</span>}>
      {current.length > 0 ? (
        <ul className="run-cards">{current.map((r) => <RunCard key={r.message_id} run={r} now={now} />)}</ul>
      ) : (
        <div className="empty">
          <Icon name="pause" size={28} />
          <p>Nothing is running</p>
          {latest && (
            <p className="muted small">Last run {latest.run_id}: {latest.label.toLowerCase()}, {timeAgo(latest.received_at, now)}</p>
          )}
        </div>
      )}
    </Panel>
  );
}

function Results({ verdicts, n, setN, now }) {
  const passed = verdicts.filter((v) => v.result === "passed").length;
  const picker = (
    <div className="segmented" role="group" aria-label="How many results">
      {[5, 10, 20].map((v) => (
        <button key={v} type="button" className={v === n ? "on" : ""} aria-pressed={v === n} onClick={() => setN(v)}>
          {v}
        </button>
      ))}
    </div>
  );
  return (
    <Panel title="Recent results" aside={picker}>
      {verdicts.length === 0 ? (
        <div className="empty"><Icon name="play" size={28} /><p>No results yet</p></div>
      ) : (
        <>
          <div className="passrate">
            <span className="passrate-big">{passed}<span className="muted">/{verdicts.length}</span></span>
            <span className="muted small">passed</span>
            {/* Oldest on the left, so it reads like a timeline. */}
            <ol className="strip" aria-label="Results, oldest to newest">
              {[...verdicts].reverse().map((v, i) => (
                <li key={i} className={`strip-cell tone-${RESULT[v.result].tone}`}
                  title={`${v.name}: ${RESULT[v.result].label}${v.tag ? ` (${v.tag})` : ""}, ${formatTime(v.time)}`} />
              ))}
            </ol>
          </div>
          <ul className="legend" aria-label="Colour key">
            <li><span className="legend-swatch tone-good" />Passed</li>
            <li><span className="legend-swatch tone-bad" />Failed</li>
            <li><span className="legend-swatch tone-warn" />Blocked by the station</li>
            <li className="muted">Oldest on the left</li>
          </ul>
          <ul className="results">
            {verdicts.map((v, i) => {
              const look = RESULT[v.result];
              return (
                <li key={i}>
                  <StatusIcon status={v.result} title={look.label} />
                  <div className="result-main">
                    <div className="result-title">
                      <Link to={v.link}>{v.name}</Link>
                      {v.result !== "passed" && <TagBadge tag={v.tag} />}
                    </div>
                    <div className="result-detail" title={v.detail}>{v.detail}</div>
                  </div>
                  <span className="result-when" title={formatTime(v.time)}>{timeAgo(v.time, now)}</span>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </Panel>
  );
}

export default function Dashboard() {
  const [n, setN] = useState(10);
  const dash = useApi(() => api.dashboard(n), { interval: REFRESH_MS, deps: [n] });
  const now = useNow();
  const data = dash.data;
  const [seenAt, setSeenAt] = useState(null);
  useEffect(() => {
    if (data) setSeenAt(Date.now());
  }, [data]);

  if (!data) {
    return (
      <div className="dash">
        <h1 className="dash-title">Station status</h1>
        {dash.error ? <div className="headline tone-bad"><p className="headline-title">{dash.error.message}</p></div> : <Spinner />}
      </div>
    );
  }

  return (
    <div className="dash">
      <header className="dash-head">
        <div>
          <h1>Station status</h1>
          <p className="page-sub">What's running, what failed, and what needs you. Updates by itself.</p>
        </div>
        <LiveIndicator error={dash.error} seenAt={seenAt} now={now} />
      </header>
      <Headline data={data} />
      {dash.error && (
        <p className="stale-note">
          Can’t reach the test station server. Showing what was last seen at{" "}
          {new Date(seenAt).toLocaleTimeString()}; it will update again on its own.
        </p>
      )}
      <Numbers data={{ ...data, n }} />
      <NeedsYou attention={data.attention} health={data.health} onChanged={dash.reload} />
      <Pipeline nodes={data.nodes} current={data.current} health={data.health} />
      <div className="dash-cols">
        <Running current={data.current} latest={data.latest} now={now} />
        <Results verdicts={data.verdicts} n={n} setN={setN} now={now} />
      </div>
    </div>
  );
}

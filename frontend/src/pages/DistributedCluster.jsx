import { useEffect, useState } from "react";

import { api } from "../api.js";
import { Badge, Callout, Card, ErrorBox, Icon, ROLE_LABEL } from "../components.jsx";

const roles = Object.keys(ROLE_LABEL);
const phaseLabels = {
  starting: "Preparing simulated work", electing: "Peer offline · watching the election",
  running_without_peer: "Running new work on the surviving peers", verified: "Work completed while peer was offline",
  restoring: "Restoring the peer", complete: "Test finished",
};

function RoleAssignment({ role, owner, nodes, disabled, onUpdated }) {
  const [selected, setSelected] = useState(owner || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => { setSelected(owner || ""); }, [owner]);
  async function assign() {
    setBusy(true); setError(null);
    try { onUpdated((await api.assignRole(role, selected)).cluster); }
    catch (err) { setError(err); }
    finally { setBusy(false); }
  }
  return <div className="mesh-role-row">
    <div><strong>{ROLE_LABEL[role]}</strong><span className="muted small">{nodes.find(n => n.id === owner)?.label || owner || "Not assigned"}</span></div>
    <select aria-label={`Assign ${ROLE_LABEL[role]} role`} value={selected} disabled={disabled || busy}
      onChange={event => setSelected(event.target.value)}>
      {!selected && <option value="">Select peer</option>}
      {nodes.map(node => <option key={node.id} value={node.id}
        disabled={!node.online || !node.capabilities.includes(role)}>{node.label}{node.online ? "" : " · offline"}</option>)}
    </select>
    <button type="button" className="button small" disabled={disabled || busy || selected === owner || !selected} onClick={assign}>
      {busy ? "Assigning…" : "Assign"}
    </button>
    {error && <p className="problem small mesh-role-error" role="alert">{error.message}</p>}
  </div>;
}

export default function DistributedCluster({ onDemoRun }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [target, setTarget] = useState("");
  const [starting, setStarting] = useState(false);

  function update(next) {
    setData(previous => !previous || !next.checked_at || Date.parse(next.checked_at) >= Date.parse(previous.checked_at) ? next : previous);
  }
  useEffect(() => {
    let disposed = false, timer;
    async function poll() {
      try {
        const next = await api.distributed();
        if (!disposed) { update(next); setError(null); }
      } catch (err) { if (!disposed) setError(err); }
      finally { if (!disposed) timer = setTimeout(poll, 1200); }
    }
    poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, []);
  useEffect(() => {
    if (data?.enabled && !target) setTarget(data.leader || data.nodes[0]?.id || "");
  }, [data, target]);
  useEffect(() => {
    if (data?.demo?.run_id) onDemoRun?.(data.demo.run_id);
  }, [data?.demo?.run_id, onDemoRun]);

  async function test() {
    setStarting(true); setActionError(null);
    try {
      await api.testFailover(target);
      update(await api.distributed());
    } catch (err) { setActionError(err); }
    finally { setStarting(false); }
  }

  if (data?.enabled === false) return <Callout tone="info">
    This server is using the fixed-role setup. Start with <code>python start.py</code> to see live peers, move roles, and test failover here.
  </Callout>;
  const demo = data?.demo;
  const active = starting || demo?.status === "running";
  const live = Boolean(data?.has_quorum && !error);
  const leader = data?.nodes.find(node => node.id === data.leader);
  const disabled = !live || active;
  const canFail = live && !active && data?.can_test_failover && data.online - 1 >= data.required
    && data.nodes.some(node => node.id === target && node.online);
  const status = error ? "Connection lost" : !data ? "Connecting…" : data.status === "healthy" ? "All peers online"
    : data.status === "degraded" ? "Operating with a peer offline" : data.status === "electing" ? "Electing coordinator" : "Paused · majority unavailable";

  return <Card icon="cluster" title="Distributed cluster" subtitle="Live peer state and committed role assignments · refreshes automatically"
    className="mesh-panel" actions={<Badge status={live ? data.status === "healthy" ? "online" : "warning" : "pending"}>{status}</Badge>}>
    <ErrorBox error={error} />
    {!data ? <p className="muted">Connecting to the peer cluster…</p> : <>
      <div className="mesh-summary">
        <div><span className="muted small">{error ? "Last coordinator" : "Elected coordinator"}</span><strong>{leader?.label || "Election in progress"}</strong>
          <span className="muted small">{data.term != null ? `Election term ${data.term}` : "Waiting for a confirmed leader"}</span></div>
        <div><span className="muted small">Peers online</span><strong>{data.online}<span className="mesh-total"> / {data.total}</span></strong><span className="muted small">Physical processes, independent state</span></div>
        <div><span className="muted small">Majority required</span><strong>{data.required}<span className="mesh-total"> of {data.total}</span></strong><span className={live ? "small communication-good" : "small problem"}>{live ? "Majority confirmed · work continues" : "Work waits for a majority"}</span></div>
        <div><span className="muted small">Completed steps</span><strong>{data.completed}</strong><span className="muted small">{data.pending} pending · revision {data.commit_index ?? "unavailable"}</span></div>
      </div>
      {!live && !error && <Callout tone="warn">{data.status === "electing" ? "Peers are reachable; a coordinator is being elected." : "A majority is unavailable. New work and role changes pause safely."} Roles below are the last confirmed assignments.</Callout>}
      <div className="mesh-nodes" aria-label="Live cluster peers">
        {data.nodes.map(node => <article key={node.id} className={`mesh-node ${node.online ? "is-online" : "is-offline"} ${node.coordinator ? "is-coordinator" : ""}`}>
          <div className="communication-station-head"><strong><Icon name="server" size={18} /> {node.label}</strong>
            <Badge status={error ? "stale" : node.online ? "online" : "offline"}>{error ? "Last observed" : node.online ? "Online" : "Offline"}</Badge></div>
          <p className="muted small mono communication-url">{node.id} · {node.url}</p>
          <div className="mesh-role-chips">{node.coordinator && <span className="mesh-coordinator-chip"><Icon name="key" size={12} /> Coordinator</span>}
            {node.roles.map(role => <span className="mesh-role-chip" key={role}>{ROLE_LABEL[role]}</span>)}
            {!node.roles.length && <span className="muted small">Available for role assignment</span>}</div>
          {!node.online && <p className="small mesh-offline-note">{live ? "Surviving peers continue and take over its roles." : "Waiting for peer connectivity."}</p>}
        </article>)}
      </div>
      <div className="mesh-workspace">
        <section aria-label="Role assignments"><h3>Assign roles</h3><p className="muted small">Move a role without restarting the cluster. A peer can perform several roles.</p>
          {roles.map(role => <RoleAssignment key={role} role={role} owner={data.roles[role]} nodes={data.nodes}
            disabled={disabled} onUpdated={update} />)}
        </section>
        <section className="mesh-test" aria-label="Failover demonstration"><h3>Show failover</h3>
          <p className="muted small">Temporarily stop one peer, run new simulated work on the survivors, and restore it automatically.</p>
          <label>Peer to take offline<select value={target} disabled={active || !live} onChange={event => setTarget(event.target.value)}>
            {data.nodes.map(node => <option key={node.id} value={node.id} disabled={!node.online}>{node.label}{node.coordinator ? " · coordinator" : ""}</option>)}
          </select></label>
          <button type="button" className="button primary" disabled={!canFail} onClick={test}><Icon name="bolt" size={16} />
            {active ? "Testing failover…" : target === data.leader ? "Test coordinator failover" : "Test worker failover"}</button>
          {!data.can_test_failover && <p className="muted small">Start through the laptop launcher to enable the managed test.</p>}
          {live && data.online - 1 < data.required && <p className="muted small">Restore the other peers before taking another offline.</p>}
          <ErrorBox error={actionError} />
          {demo && <div className={`mesh-test-result tone-${demo.status === "passed" ? "good" : demo.status === "error" ? "bad" : "info"}`} role="status">
            <strong>{demo.status === "passed" ? "Failover verified" : demo.status === "error" ? "Test could not be verified" : phaseLabels[demo.phase]}</strong>
            {demo.pipeline_passed && <span>Pipeline and batch completed with the peer offline.</span>}
            {demo.status === "passed" && <span>Peer restored · cluster remains available.</span>}
            {demo.error && <span>{demo.error}</span>}
            <span className="mono small">{demo.run_id}</span>
          </div>}
        </section>
      </div>
      <section className="mesh-history" aria-label="Cluster event history"><div className="panel-head"><h3>Live events</h3><span className="muted small">Observed elections, role moves and recovery</span></div>
        <ol className="communication-events">{data.events.slice(-10).reverse().map(event => <li key={event.id}>
          <span className={`communication-event-mark ${["node_offline", "quorum_lost", "test_error"].includes(event.kind) ? "bad" : ""}`} aria-hidden="true" />
          <div><strong>{event.message}</strong></div><time className="muted small mono">{new Date(event.timestamp).toLocaleTimeString()}</time>
        </li>)}</ol>
      </section>
    </>}
  </Card>;
}

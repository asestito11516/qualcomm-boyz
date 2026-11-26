import { useEffect, useState } from "react";

import { api } from "../api.js";
import { Badge, Callout, Card, ErrorBox, Icon } from "../components.jsx";

const labels = {
  executor: "Executor",
  monitor: "Monitor",
  triage: "Triage",
  reasoner_reporter: "Reasoner / Reporter",
};
const roles = Object.keys(labels);

export default function PipelineCommunication({ distributed = false, externalRunId = null }) {
  const [runId, setRunId] = useState(null);
  const [snapshot, setSnapshot] = useState(null);
  const [error, setError] = useState(null);
  const [active, setActive] = useState(false);
  const isDistributed = distributed || snapshot?.mode === "distributed";

  useEffect(() => {
    if (externalRunId) { setRunId(externalRunId); setSnapshot(null); setError(null); setActive(true); }
  }, [externalRunId]);

  useEffect(() => {
    if (!runId || !active) return undefined;
    let disposed = false;
    let timer;
    const deadline = Date.now() + 60000;
    const poll = async () => {
      try {
        const data = await api.communicationPipeline(runId);
        if (disposed) return;
        setSnapshot(data);
        setError(null);
        const failed = data.roles.some(({ result }) => ["error", "blocked", "awaiting_approval"].includes(result?.state));
        const complete = data.mode === "distributed" ? data.verified : data.roles.every(({ role, result, deliveries }) => result?.state === "done"
          && (role === "reasoner_reporter" || deliveries.length > 0));
        if (failed || complete) {
          setActive(false);
          return;
        }
      } catch (err) {
        if (disposed) return;
        setError(err);
      }
      if (Date.now() < deadline) timer = setTimeout(poll, 650);
      else {
        setError(new Error("Stopped watching after 60 seconds. Check the live cluster and run state."));
        setActive(false);
      }
    };
    poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, [runId, active]);

  async function start() {
    setActive(true);
    setRunId(null);
    setSnapshot(null);
    setError(null);
    try {
      const run = await api.submit("simulate_dut", {});
      setRunId(run.run_id);
    } catch (err) {
      setError(err.body?.problems?.length
        ? new Error(err.body.problems.join(" · "))
        : err);
      setActive(false);
    }
  }

  const rows = snapshot?.roles ?? roles.map((role) => ({ role, deliveries: [] }));
  const receipts = rows.flatMap(({ deliveries }) => deliveries);
  const trace = rows.find(({ role }) => role === "reasoner_reporter")?.result?.payload?.trace;
  const verified = isDistributed ? snapshot?.verified : trace?.join() === roles.join() && roles.slice(0, -1).every((role, index) => {
    const receiver = rows.find((row) => row.role === roles[index + 1]);
    return rows.find((row) => row.role === role)?.deliveries.some((delivery) =>
      delivery.target === receiver?.role && delivery.message_id === receiver.result?.message_id);
  });

  return (
    <Card icon="cluster" title="Run through the cluster" actions={
      <button className="button primary" disabled={active} onClick={start}>
        <Icon name="send" size={16} />{active ? "Watching run…" : "Run simulated test"}
      </button>
    }>
      <p className="muted communication-intro">{isDistributed ? "Follow committed work through the four roles. Each stage shows the peer that actually processed it." : "Follow a simulated run through the four roles. Each delivery receipt shows the address that acknowledged the handoff."}</p>
      <ErrorBox error={error} />
      {runId && <div className="communication-run" role="status">
        <code>{runId}</code>
        {verified && <Badge status="passed">{isDistributed ? "Four stages verified" : "Three handoffs verified"}</Badge>}
        {receipts.some(({ alternate }) => alternate) && <Badge status="recorded">Alternate address used</Badge>}
      </div>}
      <div className="communication-stations" aria-live="polite">
        {rows.map(({ role, result, deliveries, error: roleError, online, node_label }) => (
          <article className={`communication-station ${result?.state === "done" ? "communication-passed" : ""}`} key={role}>
            <div className="communication-station-head">
              <strong>{labels[role]}</strong>
              <Badge status={result?.state === "done" ? "passed" : result?.error || online === false ? "failed" : "pending"}>
                {result?.state === "done" ? "Processed" : result?.state?.replaceAll("_", " ") || (online === false ? "Unavailable" : runId ? "Waiting" : "Ready to test")}
              </Badge>
            </div>
            {roleError && <p className="problem small">{roleError}</p>}
            {result?.error && <p className="problem small">{result.error}</p>}
            {isDistributed && result?.node_id && <p className="small">Processed by <strong>{node_label || result.node_id}</strong></p>}
            {deliveries.map((delivery) => <div key={delivery.message_id} className="small">
              <p>ACK from {labels[delivery.target]} · {delivery.alternate ? "Alternate address" : "Preferred address"}</p>
              <p className="muted mono communication-url">{delivery.url}</p>
            </div>)}
          </article>
        ))}
      </div>
      {verified && <Callout tone="good">{trace.map((role) => labels[role]).join(" → ")}</Callout>}
      {snapshot && <details className="communication-wire">
        <summary>Inspect run IDs, results, and delivery receipts</summary>
        <pre className="json">{JSON.stringify(snapshot, null, 2)}</pre>
      </details>}
    </Card>
  );
}

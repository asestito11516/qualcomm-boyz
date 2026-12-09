import { useEffect, useMemo, useState } from "react";

import { api } from "../api.js";
import { Badge, Callout, Card, ErrorBox, Icon } from "../components.jsx";

import PipelineCommunication from "./PipelineCommunication.jsx";
import DistributedCluster from "./DistributedCluster.jsx";

const DEFAULT_COORDINATOR = "http://station-1.local:9200";
const labels = { pending: "Waiting for ACK", acknowledged: "Acknowledged", passed: "Passed", failed: "Failed", unreachable: "Unreachable" };
const tone = { ready: "online", pending: "pending", acknowledged: "recorded", passed: "passed", failed: "failed", unreachable: "offline" };

function savedAddress() {
  try { return localStorage.getItem("teststation.coordinator") || DEFAULT_COORDINATOR; }
  catch { return DEFAULT_COORDINATOR; }
}

function time(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, fractionalSecondDigits: 3 });
}

function identityMatches(row, runId) {
  const valid = (message, kind) => message?.run_id === runId
    && message.payload?.station_id === row.station_id && message.payload?.kind === kind;
  return valid(row.ack, "ack") && valid(row.result, "result")
    && row.ack.payload.batch_message_id === row.result.payload.batch_message_id;
}

function download(value) {
  const blob = new Blob([JSON.stringify(value, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${value.run.run_id}.json`;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function StationCommunication() {
  const [address, setAddress] = useState(savedAddress);
  const [coordinator, setCoordinator] = useState(null);
  const [revision, setRevision] = useState(0);
  const [discovery, setDiscovery] = useState(null);
  const [discoveryError, setDiscoveryError] = useState(null);
  const [connecting, setConnecting] = useState(false);
  const [scenario, setScenario] = useState("success");
  const [submission, setSubmission] = useState(null);
  const [run, setRun] = useState(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(null);
  const [rejection, setRejection] = useState(null);
  const [checking, setChecking] = useState(false);
  const [managedConnection, setManagedConnection] = useState(false);
  const [evidenceRunId, setEvidenceRunId] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/communication/connection", { signal: controller.signal })
      .then((response) => response.ok ? response.json() : null)
      .then((settings) => {
        if (settings?.managed && !controller.signal.aborted) {
          setManagedConnection(true);
          setAddress(settings.coordinator);
          setCoordinator(settings.coordinator);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!coordinator) return undefined;
    let disposed = false;
    let timer;
    setConnecting(true);
    const discover = async () => {
      try {
        const data = await api.communicationStations(coordinator);
        if (disposed) return;
        setDiscovery(data);
        setDiscoveryError(null);
      } catch (err) {
        if (!disposed) setDiscoveryError(err);
      } finally {
        if (!disposed) {
          setConnecting(false);
          timer = setTimeout(discover, 5000);
        }
      }
    };
    discover();
    return () => { disposed = true; clearTimeout(timer); };
  }, [coordinator, revision]);

  const runId = run?.run_id;
  const finished = run?.finished;
  useEffect(() => {
    if (!coordinator || !runId || finished) return undefined;
    let disposed = false;
    let timer;
    const started = Date.now();
    const poll = async () => {
      try {
        const data = await api.communicationRun(coordinator, runId);
        if (disposed) return;
        setRun(data);
        setError(null);
        if (data.finished) return;
      } catch (err) {
        if (!disposed) setError(err);
      }
      if (!disposed && Date.now() - started < 90000) timer = setTimeout(poll, 350);
      else if (!disposed) setError(new Error("Stopped watching after 90 seconds. The coordinator may still be running this batch."));
    };
    poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, [coordinator, runId, finished]);

  const connected = discovery?.coordinator === coordinator && !discoveryError && !connecting;
  const stations = discovery?.coordinator === coordinator ? discovery.stations : [];
  const ready = connected ? stations.filter((station) => station.status === "ready").length : 0;
  const rows = run?.stations ?? [];
  const ackCount = rows.filter((row) => row.ack).length;
  const resultCount = rows.filter((row) => row.result).length;
  const matched = rows.filter((row) => row.result && identityMatches(row, runId)).length;
  const running = sending || Boolean(run && !run.finished);
  const events = useMemo(() => {
    const list = [];
    if (submission) list.push({ key: "batch", stamp: submission.submitted_at, label: "Batch sent to coordinator", detail: submission.run.run_id });
    for (const row of rows) {
      if (row.ack) list.push({ key: `${row.station_id}-ack`, stamp: row.ack.timestamp, label: `${row.station_id} acknowledged`, detail: `Batch ${row.ack.payload.batch_message_id}` });
      if (row.result) list.push({ key: `${row.station_id}-result`, stamp: row.result.timestamp, label: `${row.station_id} returned ${row.result.payload.status}`, detail: `Run ${row.result.run_id}`, status: row.result.payload.status });
      if (row.state === "unreachable") list.push({ key: `${row.station_id}-lost`, stamp: null, label: `${row.station_id} marked unreachable`, detail: "Coordinator timeout; other stations continue.", status: "failed" });
    }
    // Keep causal order: timestamps are displayed, never used to imply clock sync.
    return list;
  }, [submission, rows]);

  const connect = (event) => {
    event.preventDefault();
    const next = address.trim().replace(/\/$/, "");
    if (next !== coordinator) {
      setDiscovery(null); setSubmission(null); setRun(null); setRejection(null); setError(null);
    }
    try { localStorage.setItem("teststation.coordinator", next); } catch { /* Optional preference only. */ }
    setCoordinator(next);
    setRevision((value) => value + 1);
  };

  const send = async () => {
    setSending(true); setError(null);
    try {
      const data = await api.communicationBatch(coordinator, scenario);
      setSubmission(data); setRun(data.run);
    } catch (err) { setError(err); }
    finally { setSending(false); }
  };

  const checkRejection = async () => {
    setChecking(true); setError(null); setRejection(null);
    try { setRejection(await api.communicationRejection(coordinator)); }
    catch (err) { setError(err); }
    finally { setChecking(false); }
  };

  return (
    <div className="communication">
      <DistributedCluster onDemoRun={setEvidenceRunId} />
      <PipelineCommunication distributed={managedConnection} externalRunId={evidenceRunId} />
      <Card icon="cluster" title="Live station communication" actions={<Badge status={connected ? "online" : "offline"}>{connected ? "Connected" : connecting ? "Connecting" : "Not connected"}</Badge>}>
        <p className="muted communication-intro">Send one batch, then inspect the messages each station actually returns.</p>
        <form className="communication-connect" onSubmit={connect}>
          <label htmlFor="coordinator-address">{managedConnection ? "Managed cluster address" : "Coordinator address"}
            <input id="coordinator-address" type="url" required value={address} disabled={managedConnection || running || checking}
              onChange={(event) => setAddress(event.target.value)} placeholder={DEFAULT_COORDINATOR} />
          </label>
          <button className="button" type="submit" disabled={connecting || running || checking}><Icon name="refresh" size={16} />{connecting ? "Discovering…" : "Discover stations"}</button>
        </form>
        <ErrorBox error={discoveryError} />
        <div className="communication-route" aria-label="Communication route">
          <div className="communication-endpoint"><strong>Web app</strong><span className="muted small">This browser → web server</span></div>
          <span className="communication-arrow" aria-hidden="true">↔</span>
          <div className="communication-endpoint"><strong>Coordinator</strong><span className="muted small mono">{coordinator || "Enter an address above"}</span></div>
          <span className="communication-arrow" aria-hidden="true">↔</span>
          <div className="communication-endpoint"><strong>{stations.length || "No"} station{stations.length === 1 ? "" : "s"}</strong><span className="muted small">{connected ? `${ready} reachable · IDs verified` : "Awaiting live discovery"}</span></div>
        </div>
        {discovery && <p className="muted small">Discovery checked {time(discovery.checked_at)} · refreshes every 5 seconds{discoveryError ? " · previous response retained" : ""}</p>}
      </Card>

      <Card icon="send" title="Broadcast a batch" actions={<span className="muted small">Live HTTP/TCP · simulated DUT action</span>}>
        <div className="communication-controls">
          <label htmlFor="batch-scenario">Demo command
            <select id="batch-scenario" value={scenario} disabled={running} onChange={(event) => setScenario(event.target.value)}>
              <option value="success">Successful command</option>
              <option value="failure">Expected failure: unsupported command</option>
            </select>
          </label>
          <button className="button primary" disabled={!connected || ready === 0 || running} onClick={send}>
            <Icon name="send" size={16} />{running ? "Waiting for stations…" : "Send batch to all stations"}
          </button>
          <button className="button" disabled={!connected || checking || sending} onClick={checkRejection}>
            <Icon name="shield" size={16} />{checking ? "Checking…" : "Test malformed message"}
          </button>
        </div>
        <ErrorBox error={error} />
        {rejection && <Callout tone={rejection.rejected ? "good" : "bad"}>
          {rejection.rejected ? "Malformed message rejected" : "Unexpected: malformed message accepted"}
          {` · HTTP ${rejection.http_status} · ${time(rejection.checked_at)}`}
          <div className="small">{rejection.response?.error || "See the returned response in the evidence below."}</div>
        </Callout>}
        <div className="communication-metrics" aria-live="polite">
          <div><strong>{ready}/{stations.length}</strong><span>Stations reachable</span></div>
          <div><strong>{ackCount}/{rows.length || "—"}</strong><span>Batch ACKs received</span></div>
          <div><strong>{resultCount}/{rows.length || "—"}</strong><span>Results received</span></div>
          <div><strong>{matched}/{resultCount || "—"}</strong><span>Run + station IDs match</span></div>
        </div>
        {run ? <div className="communication-run" role="status">
          <Badge status={run.status === "running" ? "pending" : run.status}>{run.finished ? `Batch ${run.status}` : "Batch in progress"}</Badge>
          <code>{run.run_id}</code>
          {run.finished && <span className="muted small">Outcome saved in the coordinator run log.</span>}
        </div> : <p className="muted small">No batch sent. Counts update only from coordinator responses.</p>}
        {stations.length > 0 ? <div className="communication-stations">
          {stations.map((station) => {
            const row = rows.find((entry) => entry.station_id === station.station_id);
            const state = row?.state;
            const errors = row?.result?.payload.results?.filter((item) => item.error) ?? [];
            return <article className={`communication-station ${state ? `communication-${state}` : ""}`} key={station.station_id}>
              <div className="communication-station-head"><strong>{station.station_id}</strong><Badge status={connected && station.status === "ready" ? "online" : "offline"}>{connected ? station.status === "ready" ? "Reachable" : "Unreachable" : "Not verified"}</Badge></div>
              <p className="muted small mono communication-url">{station.url}</p>
              <div className="communication-station-state"><Badge status={tone[state] || "not_checked"}>{labels[state] || "Ready for a batch"}</Badge></div>
              <dl className="communication-receipts">
                <div><dt>ACK</dt><dd>{row?.ack ? time(row.ack.timestamp) : "—"}</dd></div>
                <div><dt>Result</dt><dd>{row?.result ? time(row.result.timestamp) : "—"}</dd></div>
                <div><dt>ID check</dt><dd>{row?.result ? <span className={identityMatches(row, runId) ? "communication-good" : "problem"}>{identityMatches(row, runId) ? "Run + station match" : "Mismatch"}</span> : "—"}</dd></div>
              </dl>
              {errors.map((item, index) => <p key={index} className="problem small">{item.error}</p>)}
            </article>;
          })}
        </div> : <p className="muted">Connect to the coordinator to discover its configured stations.</p>}
      </Card>

      {(submission || rejection) && <Card icon="activity" title="Message evidence" actions={run?.finished && <button className="button small" onClick={() => download({
        format: "teststation.communication.demo.v1", exported_at: new Date().toISOString(), coordinator,
        discovery, submission, run, malformed_message_check: rejection,
      })}>Download run evidence</button>}>
        <p className="muted small">Actual returned messages, retained after the batch finishes. Times come from the sender's clock.</p>
        {events.length > 0 && <ol className="communication-events">{events.map((event) => <li key={event.key}>
          <span className={`communication-event-mark ${event.status === "failed" ? "bad" : ""}`} aria-hidden="true" />
          <div><strong>{event.label}</strong><div className="muted small mono">{event.detail}</div></div>
          <time className="muted small mono">{time(event.stamp)}</time>
        </li>)}</ol>}
        <details className="communication-wire"><summary>Inspect v1 envelopes and rejection response</summary>
          <pre className="json">{JSON.stringify({ batch_request: submission?.request, station_messages: run?.stations, malformed_message_check: rejection }, null, 2)}</pre>
        </details>
      </Card>}
    </div>
  );
}

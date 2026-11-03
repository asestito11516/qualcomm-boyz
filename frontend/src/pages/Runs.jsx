// Every run file in runs/, its verdict, and buttons to store verdicts
// (the same as "teststation evaluate").
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api.js";
import { Badge, Callout, Card, ErrorBox, Spinner, Table } from "../components.jsx";
import { STEP_STATUS_LABEL, formatTime } from "../format.js";
import { useApi } from "../useApi.js";

const FILTERS = {
  all: ["All", () => true],
  passed: ["Passed", (r) => r.verdict?.result === "passed"],
  failed: ["Failed", (r) => r.verdict?.result === "failed"],
  stale: ["Stale", (r) => r.stale],
  not_stored: ["Not stored", (r) => r.valid && !r.stored],
  invalid: ["Invalid", (r) => !r.valid],
};

function resultOf(r) {
  return r.valid ? r.verdict.result : "invalid";
}

function RunDetail({ entry, onEvaluated }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const evaluate = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.evaluateRun(entry.file);
      await onEvaluated();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const name = entry.file.replace(/\.yaml$/, "");
  // Export is offered for every valid run; Store verdict only when the
  // stored verdict is missing or out of date.
  const button = entry.valid && (
    <>
      {/* A link, not a fetch: "download" makes the browser save the file. */}
      <a className="button" href={api.reportUrl(entry.file)} download>Export report</a>
      {(!entry.stored || entry.stale) && (
        <button type="button" className="button primary" disabled={busy} onClick={evaluate}>
          {busy ? "Storing…" : "Store verdict"}
        </button>
      )}
    </>
  );

  if (!entry.valid) {
    return (
      <Card title={name}>
        <Callout tone="bad">This run cannot be evaluated:</Callout>
        <ul>{entry.errors.map((e, i) => <li key={i} className="problem">{e}</li>)}</ul>
      </Card>
    );
  }

  const { run, verdict } = entry;
  const problems = verdict.steps.filter((s) => s.status === "failed" || s.status === "missing");

  return (
    <Card title={name} actions={button}>
      <div className="verdict-line">
        <Badge status={verdict.result}>{verdict.result.toUpperCase()}</Badge>
        {entry.stale && <Badge status="stale">stale</Badge>}
        {!entry.stored && <Badge status="not_stored">not stored</Badge>}
      </div>
      <ErrorBox error={error} />
      {!entry.stored && (
        <Callout>
          This verdict is worked out for display only. “Store verdict” writes it into the run file,
          the same as <code>teststation evaluate runs/{entry.file}</code>.
        </Callout>
      )}
      {entry.stale && (
        <Callout tone="warn">
          The preset changed after this verdict was stored, and it would now come out differently.
          Store the verdict again to update it.
        </Callout>
      )}

      <dl className="facts">
        <dt>Preset</dt><dd><Link to={`/presets/${run.preset}`}>{entry.preset_name}</Link> <code>{run.preset}</code></dd>
        <dt>Station</dt><dd>{run.station ?? "not recorded"}</dd>
        <dt>Started</dt><dd>{run.started_at ? formatTime(run.started_at) : "not recorded"}</dd>
        {verdict.evaluated_at && <><dt>Evaluated</dt><dd>{formatTime(verdict.evaluated_at)}</dd></>}
      </dl>

      {problems.length > 0 && (
        <>
          <h3>Out of range</h3>
          <Table
            headers={["Step", "Measure", "Expected", "Actual", "Time", "Note"]}
            rows={problems.map((s) => [
              <code>{s.step}</code>, s.measure ? <code>{s.measure}</code> : "", s.expected ?? "a reading",
              s.status === "missing" ? <Badge status="missing">no reading</Badge> : <strong>{String(s.actual)}</strong>,
              formatTime(s.time), s.note ?? "",
            ])}
          />
        </>
      )}

      <h3>Every step</h3>
      <Table
        headers={["Step", "Action", "Status", "Expected", "Actual"]}
        rows={verdict.steps.map((s) => [
          <code>{s.step}</code>, s.action, <Badge status={s.status}>{STEP_STATUS_LABEL[s.status] ?? s.status}</Badge>,
          s.expected ?? "", s.actual === undefined ? "" : String(s.actual),
        ])}
      />
    </Card>
  );
}

export default function Runs() {
  const { file } = useParams();
  const runs = useApi(api.runs);
  const [filter, setFilter] = useState("all");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  const all = runs.data ?? [];
  const shown = all.filter(FILTERS[filter][1]);
  const selected = file ?? shown[0]?.file;
  const entry = all.find((r) => r.file === selected);

  const evaluateAll = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const results = await api.evaluateAll();
      const bad = results.filter((r) => r.result === null).length;
      setMessage(`Stored ${results.length - bad} verdicts${bad ? `; ${bad} runs could not be evaluated` : ""}.`);
      await runs.reload();
    } catch (e) {
      setMessage(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <header className="page-head">
        <h1>Runs</h1>
        <div className="actions">
          <button type="button" className="button" onClick={runs.reload}>Refresh</button>
          <button type="button" className="button primary" disabled={busy || !all.length} onClick={evaluateAll}>
            {busy ? "Evaluating…" : "Evaluate all"}
          </button>
        </div>
      </header>
      <ErrorBox error={runs.error} />
      {message && <Callout>{message}</Callout>}

      <div className="filters" role="group" aria-label="Filter runs">
        {Object.entries(FILTERS).map(([key, [label, test]]) => (
          <button key={key} type="button" aria-pressed={filter === key}
            className={`chip-button ${filter === key ? "on" : ""}`} onClick={() => setFilter(key)}>
            {label} <span className="muted">{all.filter(test).length}</span>
          </button>
        ))}
      </div>

      {runs.loading && !runs.data ? (
        <Spinner />
      ) : all.length === 0 ? (
        <Callout>No run files in runs/ yet.</Callout>
      ) : (
        <div className="split">
          <ul className="list" aria-label="Runs">
            {shown.length === 0 && <li className="muted list-empty">No runs match this filter.</li>}
            {shown.map((r) => (
              <li key={r.file}>
                <Link to={`/runs/${r.file}`} className={r.file === selected ? "active" : ""}
                  aria-current={r.file === selected ? "page" : undefined}>
                  <span className="list-title">{r.file.replace(/\.yaml$/, "")}</span>
                  <span className="list-meta">
                    <Badge status={resultOf(r)}>{resultOf(r)}</Badge>
                    {r.stale && <Badge status="stale">stale</Badge>}
                    <span className="muted small">{r.run?.station}</span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          <div>
            {entry ? <RunDetail entry={entry} onEvaluated={runs.reload} /> : file && <Callout tone="warn">No run {file}.</Callout>}
          </div>
        </div>
      )}
    </>
  );
}

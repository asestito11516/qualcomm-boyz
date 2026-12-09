// Every run file in runs/, its verdict, the station health check taken
// before it, and buttons to store verdicts (the same as "teststation
// evaluate"). A failed run is tagged station/setup or DUT from its health
// check.
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api.js";
import {
  Badge, Callout, Card, Empty, ErrorBox, HealthChecks, Icon, PageHeader, Spinner, StatusIcon, TagBadge, Tile, toneOf,
} from "../components.jsx";
import { STEP_STATUS_LABEL, formatTime } from "../format.js";
import { RunSummaryText } from "../RunSummary.jsx";
import { useApi } from "../useApi.js";

// The filters always shown; the rest appear only when something matches.
const ALWAYS = new Set(["all", "passed", "failed"]);

const FILTERS = {
  all: ["All", () => true],
  passed: ["Passed", (r) => r.verdict?.result === "passed"],
  failed: ["Failed", (r) => r.verdict?.result === "failed"],
  dut: ["Device fault", (r) => r.verdict?.tag === "DUT"],
  station: ["Station fault", (r) => r.verdict?.tag === "station/setup"],
  stale: ["Out of date", (r) => r.stale],
  not_stored: ["Not stored", (r) => r.valid && !r.stored],
  invalid: ["Invalid", (r) => !r.valid],
};

function resultOf(r) {
  return r.valid ? r.verdict.result : "invalid";
}

const sentence = (text) => text[0].toUpperCase() + text.slice(1) + ".";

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
  const store = entry.valid && (!entry.stored || entry.stale) && (
    <button type="button" className="button primary" disabled={busy} onClick={evaluate}>
      <Icon name="check" size={16} />{busy ? "Storing…" : "Store verdict"}
    </button>
  );
  // The full single-run view: timeline, chart, raw log and triage.
  const button = entry.valid && (
    <>
      <Link to={`/runs/${entry.file}/detail`} className="button"><Icon name="activity" size={16} />Run detail</Link>
      {store}
    </>
  );

  if (!entry.valid) {
    return (
      <Card title={name} subtitle={<code>{entry.file}</code>}>
        <Callout tone="bad" title="This run cannot be evaluated">
          <ul>{entry.errors.map((e, i) => <li key={i} className="problem">{e}</li>)}</ul>
        </Callout>
      </Card>
    );
  }

  const { run, verdict } = entry;
  const failed = verdict.result === "failed";
  const problems = verdict.steps.filter((s) => s.status === "failed" || s.status === "missing");

  return (
    <Card title={name} subtitle={<code>{entry.file}</code>} actions={button}>
      <div className={`banner tone-${failed ? "bad" : "good"}`}>
        <StatusIcon status={verdict.result} size={44} />
        <div>
          <p className="banner-title">
            {failed ? "Failed" : "Passed"}
            {failed && <TagBadge tag={verdict.tag} />}
          </p>
          <p className="banner-text">
            {failed
              ? verdict.tag_reason ? sentence(verdict.tag_reason) : `${problems.length} step${problems.length === 1 ? "" : "s"} came out wrong.`
              : `Every step of ${entry.preset_name} came out as expected.`}
          </p>
        </div>
      </div>
      <h3>In short</h3>
      <RunSummaryText file={entry.file} />
      <ErrorBox error={error} />
      {!entry.stored && (
        <Callout title="Verdict not stored yet">
          This verdict is worked out for display only. “Store verdict” writes it into the run file, the same
          as <code>teststation evaluate runs/{entry.file}</code>.
        </Callout>
      )}
      {entry.stale && (
        <Callout tone="warn" title="Verdict out of date">
          The preset changed after this verdict was stored, and it would now come out differently. Store the
          verdict again to update it.
        </Callout>
      )}

      <div className="tiles">
        <Tile icon="file" label="Preset"><Link to={`/presets/${run.preset}`}>{entry.preset_name}</Link></Tile>
        <Tile icon="server" label="Station">{run.station ?? "Not recorded"}</Tile>
        <Tile icon="clock" label="Started">{run.started_at ? formatTime(run.started_at) : "Not recorded"}</Tile>
        {verdict.evaluated_at && <Tile icon="check" label="Evaluated">{formatTime(verdict.evaluated_at)}</Tile>}
      </div>

      {problems.length > 0 && (
        <>
          <h3>What went wrong</h3>
          <div className="problems">
            {problems.map((s) => (
              <div key={s.step} className="problem-card">
                <div className="problem-head">
                  <StatusIcon status={s.status} size={24} />
                  <code>{s.step}</code>
                  {s.measure && <span className="muted small">measures <code>{s.measure}</code></span>}
                  {s.time && <span className="muted small push">{formatTime(s.time)}</span>}
                </div>
                <div className="compare">
                  <div>
                    <span className="compare-label">Expected</span>
                    <span className="compare-value">{s.expected ?? "a reading"}</span>
                  </div>
                  <div className="bad">
                    <span className="compare-label">Actual</span>
                    <span className="compare-value">{s.status === "missing" ? "no reading" : String(s.actual)}</span>
                  </div>
                </div>
                {s.note && <p className="muted small note">{s.note}</p>}
              </div>
            ))}
          </div>
        </>
      )}

      <h3>Station health before the run</h3>
      <HealthChecks health={run.health} collapsible />

      <h3>Every step</h3>
      <ol className="steps">
        {verdict.steps.map((s) => (
          <li key={s.step} className="step">
            <StatusIcon status={s.status} size={32} />
            <div className="step-body">
              <div className="step-title"><code>{s.step}</code></div>
              <div className="step-meta">
                {s.action}
                {s.expected != null && <> · expected {s.expected}</>}
                {s.actual !== undefined && <> · got <strong>{String(s.actual)}</strong></>}
              </div>
            </div>
            <div className="step-aside">
              <span className={`pill tone-${toneOf(s.status)}`}>{STEP_STATUS_LABEL[s.status] ?? s.status}</span>
            </div>
          </li>
        ))}
      </ol>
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
      <PageHeader
        title="Runs"
        subtitle="Every recorded run, whether it passed, and who a failure belongs to."
        actions={
          <>
            <button type="button" className="button" onClick={runs.reload}><Icon name="refresh" size={16} />Refresh</button>
            <button type="button" className="button primary" disabled={busy || !all.length} onClick={evaluateAll}>
              <Icon name="check" size={16} />{busy ? "Evaluating…" : "Evaluate all"}
            </button>
          </>
        }
      />
      <ErrorBox error={runs.error} />
      {message && <Callout tone="good">{message}</Callout>}

      <div className="filters" role="group" aria-label="Filter runs">
        {Object.entries(FILTERS).map(([key, [label, test]]) => {
          const count = all.filter(test).length;
          if (!ALWAYS.has(key) && !count && filter !== key) return null;
          return (
            <button key={key} type="button" aria-pressed={filter === key}
              className={`chip-button ${filter === key ? "on" : ""}`} onClick={() => setFilter(key)}>
              {label} <span className="num">{count}</span>
            </button>
          );
        })}
      </div>

      {runs.loading && !runs.data ? (
        <Spinner />
      ) : all.length === 0 ? (
        <Card><Empty icon="activity" title="No runs yet">Run files appear here once they are saved in runs/.</Empty></Card>
      ) : (
        <div className="split">
          <ul className="list" aria-label="Runs">
            {shown.length === 0 && <li className="muted list-empty">No runs match this filter.</li>}
            {shown.map((r) => (
              <li key={r.file}>
                <Link to={`/runs/${r.file}`} className={r.file === selected ? "active" : ""}
                  aria-current={r.file === selected ? "page" : undefined}>
                  <StatusIcon status={resultOf(r)} />
                  <span className="list-text">
                    <span className="list-title">{r.file.replace(/\.yaml$/, "")}</span>
                    <span className="list-meta">
                      {r.valid ? <span>{r.preset_name}{r.run?.station ? ` · ${r.run.station}` : ""}</span> : "Cannot be evaluated"}
                      {r.verdict?.result === "failed" && <TagBadge tag={r.verdict.tag} />}
                      {r.stale && <Badge status="stale">Out of date</Badge>}
                    </span>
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

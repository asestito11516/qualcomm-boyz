// One view per run (story 7.2): the timeline of state transitions, each
// measurement against its limits, the raw log next to the triage, and
// every triage citation as a link into the log or the chart. All the data
// comes from /api/runs/<file>/detail (src/teststation/rundetail.py).
import { useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api.js";
import { Callout, Card, ErrorBox, Icon, PageHeader, Spinner, StatusIcon, TagBadge, humanize } from "../components.jsx";
import { STEP_STATUS_LABEL, formatTime } from "../format.js";
import { useApi } from "../useApi.js";

// The chart track: a value is drawn as a dot at its place between the
// limits, with the allowed range shaded.
const TRACK_W = 320;
const PAD = 12;

function Timeline({ events }) {
  return (
    <ol className="steps">
      {events.map((e, i) => (
        <li key={i} className="step">
          <span className="step-marker">{i + 1}</span>
          <div className="step-body">
            <div className="step-title">{e.label}</div>
            <div className="step-meta">{humanize(e.state)} · {formatTime(e.time)}{e.detail && ` · ${e.detail}`}</div>
          </div>
        </li>
      ))}
    </ol>
  );
}

// One measurement. A step with a minimum and/or maximum gets a track with
// the allowed range shaded; any other step (an exact "expect") is shown as
// text, since there is no range to draw.
function Measurement({ m, highlighted, refCallback }) {
  const ranged = m.value != null && typeof m.value === "number" && (m.min != null || m.max != null);
  let track = null;
  if (ranged) {
    // Show a little room either side of the limits and the value.
    const points = [m.value, m.min, m.max].filter((v) => v != null);
    const lo = Math.min(...points);
    const hi = Math.max(...points);
    const span = hi - lo || 1;
    const x = (v) => PAD + ((v - lo) / span) * (TRACK_W - 2 * PAD);
    const from = m.min != null ? x(m.min) : PAD;
    const to = m.max != null ? x(m.max) : TRACK_W - PAD;
    const bad = m.status === "failed";
    track = (
      <svg viewBox={`0 0 ${TRACK_W} 36`} className="chart-track" role="img"
        aria-label={`${m.measure}: ${m.actual}, allowed ${m.min ?? "no minimum"} to ${m.max ?? "no maximum"}`}>
        <rect x={PAD} y="16" width={TRACK_W - 2 * PAD} height="4" rx="2" className="chart-rail" />
        <rect x={from} y="13" width={Math.max(to - from, 2)} height="10" rx="3" className="chart-allowed" />
        <circle cx={x(m.value)} cy="18" r="6" className={bad ? "chart-dot bad" : "chart-dot good"} />
      </svg>
    );
  }
  const limits = [m.min != null && `min ${m.min}`, m.max != null && `max ${m.max}`].filter(Boolean).join(" · ");
  return (
    <li id={`step-${m.step}`} ref={refCallback} className={`measurement ${highlighted ? "cited" : ""}`}>
      <div className="measurement-head">
        <StatusIcon status={m.status} size={24} />
        <code>{m.step}</code>
        <span className="muted small">measures <code>{m.measure}</code></span>
        <span className="pill push">{STEP_STATUS_LABEL[m.status] ?? m.status}</span>
      </div>
      {track}
      <div className="step-meta">
        got <strong>{m.actual ?? "no reading"}</strong>
        {limits ? ` · limits ${limits}` : m.expected != null ? ` · expected ${m.expected}` : ""}
      </div>
    </li>
  );
}

export default function RunDetail() {
  const { file } = useParams();
  const detail = useApi(() => api.runDetail(file), { deps: [file] });
  // What the last clicked citation points at, e.g. "log-2" or "step-read_id".
  const [cited, setCited] = useState(null);
  const targets = useRef({});

  // A citation scrolls to the line or step it names and highlights it.
  const jump = (id) => {
    setCited(id);
    targets.current[id]?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  const d = detail.data;
  return (
    <>
      <PageHeader
        title={d ? `Run detail: ${file.replace(/\.yaml$/, "")}` : "Run detail"}
        crumbs={<Link to={`/runs/${file}`}>← Back to the run</Link>}
        subtitle={d && `${d.preset_name}${d.station ? ` · ${d.station}` : ""}`}
        actions={d && <TagBadge tag={d.triage.tag} />}
      />
      <ErrorBox error={detail.error} />
      {detail.loading && !d && <Spinner />}
      {d && (
        <>
          <div className="two-col">
            <Card title="Timeline" icon="clock" subtitle="The states the run went through.">
              <Timeline events={d.timeline} />
            </Card>
            <Card title="Measurements vs limits" icon="activity" subtitle="The shaded band is what the step allows.">
              {d.chart.length === 0 ? <p className="muted">This preset takes no measurements.</p> : (
                <ul className="measurements">
                  {d.chart.map((m) => (
                    <Measurement key={m.step} m={m} highlighted={cited === `step-${m.step}`}
                      refCallback={(el) => { targets.current[`step-${m.step}`] = el; }} />
                  ))}
                </ul>
              )}
            </Card>
          </div>

          <div className="two-col even">
            <Card title="Raw log" icon="file" subtitle="Exactly as the station recorded it.">
              {d.logs.length === 0 ? <p className="muted">No log lines were recorded with this run.</p> : (
                <ol className="log">
                  {d.logs.map((line, i) => (
                    <li key={i} id={`log-${i + 1}`} ref={(el) => { targets.current[`log-${i + 1}`] = el; }}
                      className={cited === `log-${i + 1}` ? "cited" : ""}>
                      <span className="log-no">{i + 1}</span>
                      <code>{line}</code>
                    </li>
                  ))}
                </ol>
              )}
            </Card>
            <Card title="Triage" icon="tag" subtitle="Rule-based: every finding cites the evidence it rests on.">
              <Callout tone={d.triage.result === "passed" ? "good" : "bad"}>{d.triage.summary}</Callout>
              {d.triage.findings.map((f) => (
                <div key={f.step} className="problem-card">
                  <p>{f.text}</p>
                  <p className="small">
                    Evidence:{" "}
                    {f.citations.map((c) => {
                      const id = c.kind === "log" ? `log-${c.line}` : `step-${c.id}`;
                      return (
                        <a key={id} href={`#${id}`} className="citation"
                          onClick={(e) => { e.preventDefault(); jump(id); }}>
                          {c.kind === "log" ? `log line ${c.line}` : `step ${c.id}`}
                        </a>
                      );
                    })}
                  </p>
                </div>
              ))}
            </Card>
          </div>
        </>
      )}
    </>
  );
}

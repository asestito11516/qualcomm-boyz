// Plain-language summary across every run, for an engineering lead who
// needs to decide without reading run files: a readiness signal and why,
// the pass rate, the problems seen most, and what is still open. Every
// item links to the run and its failure report. All of it comes from
// /api/summary (src/teststation/summary.py).
import { Link } from "react-router-dom";

import { api } from "../api.js";
import { Callout, Card, Empty, ErrorBox, Icon, PageHeader, Spinner, StatusIcon } from "../components.jsx";
import { formatTime } from "../format.js";
import { RunSummaryText } from "../RunSummary.jsx";
import { useApi } from "../useApi.js";

const READINESS = {
  ready: { tone: "good", icon: "check" },
  at_risk: { tone: "warn", icon: "alert" },
  not_ready: { tone: "bad", icon: "cross" },
};

const ISSUE_STATUS = {
  unreadable: "invalid", station_fault: "warning", unreviewed_failure: "failed", stale: "stale", not_saved: "not_stored",
};

const CAUSE = { DUT: "Device being tested", "station/setup": "Test station", unknown: "Not known yet" };

const pct = (x) => (x == null ? "–" : `${Math.round(x * 100)}%`);

function RunLinks({ file }) {
  return (
    <span className="small">
      <Link to={`/runs/${file}`}>{file.replace(/\.yaml$/, "")}</Link>
      {" · "}
      <a href={api.reportUrl(file)} download>report</a>
    </span>
  );
}

// Every run, newest first, each with its own plain-language summary.
function EachRun() {
  const runs = useApi(api.runs);
  const list = (runs.data ?? []).filter((r) => r.valid)
    .sort((a, b) => (b.run.started_at ?? "").localeCompare(a.run.started_at ?? ""));
  return (
    <Card title="Each run" subtitle="What happened in every run, in plain words.">
      <ErrorBox error={runs.error} />
      {runs.loading && !runs.data ? <Spinner /> : list.length === 0 ? (
        <Empty icon="activity" title="No runs yet" />
      ) : (
        <ul className="rows">
          {list.map((r) => (
            <li key={r.file} className="row align-top">
              <StatusIcon status={r.verdict.result} size={30} />
              <span className="row-main">
                <span className="row-title">
                  {r.preset_name}{r.run.station && ` · ${r.run.station}`}
                  {r.run.started_at && <span className="muted small"> · {formatTime(r.run.started_at)}</span>}
                </span>
                <RunSummaryText file={r.file} compact />
                <RunLinks file={r.file} />
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export default function Summary() {
  const summary = useApi(api.summary);
  const s = summary.data;

  const actions = (
    <>
      <button className="button" onClick={summary.reload} disabled={summary.loading}>
        <Icon name="refresh" size={16} /> Refresh
      </button>
      <a className="button" href={api.summaryMarkdownUrl()} download>Download for email</a>
    </>
  );

  return (
    <>
      <PageHeader title="Lead summary" subtitle="Where testing stands, in plain words, across every run." actions={actions} />
      <ErrorBox error={summary.error} />
      {!s ? (
        summary.loading && <Spinner label="Writing the summary" />
      ) : (
        <>
          <Callout tone={READINESS[s.readiness.level].tone} icon={READINESS[s.readiness.level].icon}
            title={s.readiness.label}>
            <ul>{s.readiness.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
          </Callout>

          <div className="stats">
            <div className={`stat tone-${s.pass_rate >= s.thresholds.ready_pass_rate ? "good" : s.pass_rate >= s.thresholds.min_pass_rate ? "warn" : "bad"}`}>
              <span className="stat-icon"><Icon name="activity" size={22} /></span>
              <span className="stat-body">
                <span className="stat-label">Pass rate</span>
                <span className="stat-value">{pct(s.pass_rate)}</span>
                <span className="stat-detail">{s.passed} of {s.runs} runs passed</span>
              </span>
            </div>
            <div className={`stat tone-${s.failed ? "bad" : "good"}`}>
              <span className="stat-icon"><Icon name="cross" size={22} /></span>
              <span className="stat-body">
                <span className="stat-label">Failures</span>
                <span className="stat-value">{s.failed}</span>
                <span className="stat-detail">
                  {s.device_faults} device · {s.station_faults} station · {s.unknown_cause} unknown
                </span>
              </span>
            </div>
            <div className={`stat tone-${s.open_issues.length ? "warn" : "good"}`}>
              <span className="stat-icon"><Icon name="alert" size={22} /></span>
              <span className="stat-body">
                <span className="stat-label">Open issues</span>
                <span className="stat-value">{s.open_issues.length}</span>
                <span className="stat-detail">{s.open_issues.length ? "Need someone's attention" : "Nothing waiting"}</span>
              </span>
            </div>
          </div>

          <Card title="In short" icon="info"
            subtitle={s.narrative_by === "ai"
              ? "Written by AI from the numbers on this page. Check them before passing it on."
              : "Written from the numbers on this page."}>
            <p>{s.narrative}</p>
            <p className="muted small">
              Generated {formatTime(s.generated_at)} in {s.generation_seconds} s
              {s.narrative_by === "template" && s.llm?.llm_status !== "not_requested" && s.llm?.llm_status !== "disabled_missing_key"
                && ` · AI unavailable (${s.llm.llm_status}), template used`}
            </p>
          </Card>

          <div className="two-col even">
            <Card title="Top problems" actions={s.top_failures.length > 0 && <span className="count">{s.top_failures.length}</span>}>
              {s.top_failures.length === 0 ? (
                <Empty icon="check" title="No failures" />
              ) : (
                <ul className="rows">
                  {s.top_failures.map((m) => (
                    <li key={`${m.preset}-${m.step}-${m.kind}`} className="row">
                      <StatusIcon status={m.kind === "missing" ? "missing" : "failed"} size={30} />
                      <span className="row-main">
                        <span className="row-title">{m.description}</span>
                        <span className="row-sub">Likely cause: {CAUSE[m.likely_cause] ?? m.likely_cause}</span>
                        <span className="row-sub">
                          {m.runs.map((r, i) => <span key={r.file}>{i > 0 && ", "}<RunLinks file={r.file} /></span>)}
                        </span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card title="Open issues" actions={s.open_issues.length > 0 && <span className="count">{s.open_issues.length}</span>}>
              {s.open_issues.length === 0 ? (
                <Empty icon="check" title="Nothing is waiting on anyone" />
              ) : (
                <ul className="rows">
                  {s.open_issues.map((i) => (
                    <li key={`${i.kind}-${i.file}`}>
                      <Link to={`/runs/${i.file}`} className="row">
                        <StatusIcon status={ISSUE_STATUS[i.kind]} size={30} />
                        <span className="row-main">
                          <span className="row-title">{i.title}</span>
                          <span className="row-sub">{i.detail}</span>
                        </span>
                        <Icon name="chevron" size={16} className="row-go" />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>

          <EachRun />

          <Card title="By test">
            {s.by_test.length === 0 ? (
              <Empty icon="activity" title="No runs yet" />
            ) : (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Test</th><th>Runs</th><th>Passed</th><th>Pass rate</th></tr></thead>
                  <tbody>
                    {s.by_test.map((t) => (
                      <tr key={t.preset}>
                        <td><Link to={`/presets/${t.preset}`}>{t.name}</Link></td>
                        <td>{t.runs}</td>
                        <td>{t.passed}</td>
                        <td>{pct(t.pass_rate)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
      )}
    </>
  );
}

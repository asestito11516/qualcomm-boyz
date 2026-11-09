import { useEffect, useState } from "react";

import { api } from "../api.js";
import { Badge, Card, ErrorBox, Spinner, Table } from "../components.jsx";
import { formatTime } from "../format.js";
import { useApi } from "../useApi.js";

const CATEGORY = {
  pass: "Pass", station_setup: "Station / setup", dut_defect: "DUT defect",
  intermittent: "Intermittent", unknown: "Unknown",
};
const SOURCE = {
  injected: "Injected test faults", genuine: "Verified genuine failures",
  control: "Healthy controls", unlabeled: "Unlabeled",
};

// Known planted causes are independent of what the classifier can infer.
// No genuine hardware failures are invented for this simulation suite.
const DEMO_CASES = [
  ...[
    ["healthy", "none", "pass"],
    ["consistent-defect", "out_of_range", "dut_defect"],
    ["intermittent-glitch", "intermittent", "intermittent"],
    ["bad-probe", "bad_probe", "station_setup"],
    ["open-connection", "no_signal", "station_setup"],
    ["unstable-output", "noisy", "intermittent"],
  ].map(([run_id, fault, classification]) => ({
    run_id, payload: { simulated_fault: fault },
    ground_truth: { classification, source: classification === "pass" ? "control" : "injected" },
  })),
  {
    run_id: "healthy-with-biased-measurement",
    payload: {
      execution: { mode: "simulation" },
      reference: { samples: [4.2, 4.2, 4.2, 4.2, 4.2], min_v: 3, max_v: 3.6 },
    },
    ground_truth: { classification: "pass", source: "control" },
  },
];

const percent = (value) => value == null ? "N/A" : `${(value * 100).toFixed(1)}%`;
const inputs = (report) => report.results.map(({ run_id, payload, ground_truth }) =>
  ({ run_id, payload, ground_truth }));
const signature = (report) => JSON.stringify(inputs(report));

function download(report) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "classifier-results.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function ClassifierSuite() {
  const saved = useApi(api.classifierSuite);
  const [state, setState] = useState(null);
  const [text, setText] = useState(JSON.stringify(DEMO_CASES, null, 2));
  const [scope, setScope] = useState("all");
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const { latest, baseline } = state ?? saved.data ?? {};

  useEffect(() => {
    if (saved.data?.latest) setText(JSON.stringify(inputs(saved.data.latest), null, 2));
  }, [saved.data]);

  const perform = async (action) => {
    setError(null);
    setBusy(action);
    try {
      if (action === "run") {
        let cases;
        try { cases = JSON.parse(text); }
        catch { throw new Error("Suite cases must be valid JSON. Fix the editor or load the demo suite."); }
        setState(await api.runClassifierSuite(cases));
      } else {
        setState(await api.recordClassifierBaseline());
      }
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  const metrics = latest && (scope === "all" ? latest.metrics : latest.by_source[scope]);
  const rows = latest?.results.filter((row) => scope === "all" || row.source === scope) ?? [];
  const comparable = baseline && latest && signature(baseline) === signature(latest);
  const delta = comparable && latest.metrics.accuracy != null && baseline.metrics.accuracy != null
    ? (latest.metrics.accuracy - baseline.metrics.accuracy) * 100 : null;

  return (
    <Card title="Classifier accuracy">
      <p className="muted small">
        Run labeled cases against the triage classifier. Works with the nodes offline.
        The demo uses simulated evidence: five planted faults and two healthy controls,
        including a biased measurement that demonstrates a false flag. Genuine failures require verified evidence.
      </p>
      <div className="actions">
        <button className="button primary" disabled={!!busy || !saved.data} onClick={() => perform("run")}>
          {busy === "run" ? "Running suite…" : "Run classifier suite"}
        </button>
        <button className="button" disabled={!!busy || !saved.data}
          onClick={() => setText(JSON.stringify(DEMO_CASES, null, 2))}>Load demo cases</button>
        <button className="button" disabled={!!busy || !latest?.metrics.scored}
          onClick={() => perform("baseline")}>
          {busy === "baseline" ? "Saving baseline…" : baseline ? "Replace baseline with latest run" : "Record latest run as baseline"}
        </button>
        <button className="button" disabled={!latest} onClick={() => download(latest)}>Download report</button>
      </div>
      <details>
        <summary>Suite cases · edit JSON</summary>
        <div className="form">
          <p className="muted small">
            Each case has a unique run_id, payload, and optional ground_truth with classification and source.
            Use simulated_fault or execution/reference evidence. Sources: injected, genuine, control.
            Healthy controls use pass; omit ground_truth for unverified cases. Labels never reach the classifier.
          </p>
          <label>
            <span>Suite cases (JSON)</span>
            <textarea className="code-editor short" rows={12} value={text} spellCheck={false}
              disabled={!!busy || saved.loading} onChange={(e) => setText(e.target.value)} />
          </label>
        </div>
      </details>
      <ErrorBox error={error || saved.error} />
      {saved.error && <button className="button small" onClick={saved.reload}>Retry loading reports</button>}
      {saved.loading && <Spinner label="Loading saved reports" />}
      {baseline ? (
        <p className="small">
          <strong>Recorded baseline: {percent(baseline.metrics.accuracy)}</strong>
          {` (${baseline.metrics.correct}/${baseline.metrics.scored}) · ${formatTime(baseline.evaluated_at)}`}
          {delta != null && ` · Latest change: ${delta > 0 ? "+" : ""}${delta.toFixed(1)} percentage points`}
          {!comparable && " · Baseline uses different cases; accuracy change is not compared."}
        </p>
      ) : <p className="muted small">No baseline recorded. Run the suite, then record its results as the demo baseline.</p>}
      {latest && (
        <>
          <h3>Last completed suite · {formatTime(latest.evaluated_at)}</h3>
          <div className="filters" aria-label="Filter classifier results by source">
            {[ ["all", "All cases"], ...Object.entries(SOURCE) ].map(([key, label]) => (
              <button key={key} className={`chip-button ${scope === key ? "on" : ""}`}
                aria-pressed={scope === key} onClick={() => setScope(key)}>
                {label} ({key === "all" ? latest.metrics.total : latest.by_source[key].total})
              </button>
            ))}
          </div>
          <p aria-live="polite">
            <strong>Accuracy {percent(metrics.accuracy)}</strong> ({metrics.correct}/{metrics.scored} scored)
            {` · False flags on controls ${percent(metrics.false_flag_rate)} (${metrics.false_flags}/${metrics.controls})`}
            {` · ${metrics.unlabeled} unlabeled`}
          </p>
          <Table headers={["Fault type", "Support", "TP / FP / FN / TN", "Precision", "Recall", "False-flag rate"]}
            rows={metrics.per_fault.map((fault) => [
              CATEGORY[fault.fault_type], fault.support, `${fault.tp} / ${fault.fp} / ${fault.fn} / ${fault.tn}`,
              percent(fault.precision), percent(fault.recall), percent(fault.false_flag_rate),
            ])} />
          <p className="muted small">
            Per-type false-flag rate = FP / (FP + TN). Overall false flags count failed predictions on healthy controls.
            Unknown is an abstention and counts as a miss for known faults. N/A means no eligible cases.
          </p>
          <Table headers={["Case", "Source", "Ground truth", "Prediction", "Confidence", "Scoring"]}
            empty="No cases from this source. Add independently verified evidence to include genuine failures."
            rows={rows.map((row) => [
              row.run_id, SOURCE[row.source],
              CATEGORY[row.ground_truth?.classification] ?? "Unlabeled",
              <Badge status={row.triage.classification}>{CATEGORY[row.triage.classification]}</Badge>,
              percent(row.triage.confidence),
              <Badge status={row.correct == null ? "not_checked" : row.correct ? "passed" : "failed"}>
                {row.correct == null ? "Not scored" : row.correct ? "Correct" : "Incorrect"}
              </Badge>,
            ])} />
        </>
      )}
    </Card>
  );
}

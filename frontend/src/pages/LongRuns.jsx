// Long-duration runs (SCRUM-46): tests that sample a measurement every
// few minutes or hours for days. For each run this shows whether it is
// still sampling (or why it stopped), how many drift alerts it raised, and
// the stored trend of every measurement it samples. Read only: runs are
// started and stopped on the node, and nothing here changes them.
import { api } from "../api.js";
import { Badge, Callout, Card, ErrorBox, ROLE_LABEL, Spinner, Table } from "../components.jsx";
import { formatTime } from "../format.js";
import { useApi } from "../useApi.js";

// Sample times are seconds since 1970; formatTime wants an ISO string.
const timeOf = (seconds) => formatTime(new Date(seconds * 1000).toISOString());

// "3600" -> "1 h", "90" -> "90 s". Only so an interval reads naturally.
function formatInterval(seconds) {
  if (seconds % 3600 === 0) return `${seconds / 3600} h`;
  if (seconds % 60 === 0) return `${seconds / 60} min`;
  return `${seconds} s`;
}

// One measurement's trend as a line. The dashed line is the baseline (the
// first reading) and the shaded band is how far the value may drift from
// it before an alert is raised. Points outside the band are red.
const WIDTH = 320;
const HEIGHT = 80;
const PAD = 6;

function TrendChart({ points, maxDrift }) {
  const values = points.map((p) => p[1]);
  const baseline = values[0];
  // Leave room for the band, so it is never cut off at the edge.
  const spread = maxDrift ?? 0;
  const low = Math.min(...values, baseline - spread);
  const high = Math.max(...values, baseline + spread);
  const range = high - low || 1;
  const x = (i) => PAD + (points.length === 1 ? 0 : (i / (points.length - 1)) * (WIDTH - 2 * PAD));
  const y = (value) => HEIGHT - PAD - ((value - low) / range) * (HEIGHT - 2 * PAD);
  const outside = (value) => maxDrift != null && Math.abs(value - baseline) > maxDrift;

  return (
    <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} className="trend-chart" role="img"
      aria-label={`Trend of ${points.length} samples, from ${values[0]} to ${values[values.length - 1]}`}>
      {maxDrift != null && (
        <rect x={PAD} width={WIDTH - 2 * PAD} y={y(baseline + maxDrift)}
          height={y(baseline - maxDrift) - y(baseline + maxDrift)} className="trend-band" />
      )}
      <line x1={PAD} x2={WIDTH - PAD} y1={y(baseline)} y2={y(baseline)} className="trend-baseline" />
      <polyline points={points.map((p, i) => `${x(i)},${y(p[1])}`).join(" ")} className="trend-line" />
      {points.map((p, i) => outside(p[1]) && <circle key={i} cx={x(i)} cy={y(p[1])} r="3" className="trend-alert" />)}
    </svg>
  );
}

function Run({ run }) {
  const measures = Object.entries(run.measures);
  return (
    <div className="longrun">
      <p>
        <code>{run.run_id}</code>{" "}
        <Badge status={run.state} />{" "}
        <span className="muted small">
          on {ROLE_LABEL[run.node] ?? run.node} · every {formatInterval(run.interval_s)} · {run.samples} samples ·{" "}
          {run.max_drift == null ? "drift alerts off" : `drift limit ±${run.max_drift}`}
          {run.stop_on_failure && " · stops on failure"}
        </span>
      </p>
      {run.alerts > 0 && (
        <Callout tone="warn">{run.alerts} drift alert{run.alerts === 1 ? "" : "s"}. See the audit log below.</Callout>
      )}
      {run.state === "stopped" && <Callout tone="bad">Stopped: {run.stop_reason}</Callout>}
      {run.state === "running" && (
        <p className="muted small">Next sample due {timeOf(run.next_at)}.</p>
      )}
      {measures.length === 0 ? (
        <p className="muted small">No samples yet.</p>
      ) : (
        <Table
          headers={["Measurement", "First", "Latest", "Change", "Trend"]}
          rows={measures.map(([name, points]) => {
            const first = points[0][1];
            const latest = points[points.length - 1][1];
            return [
              <code>{name}</code>,
              first,
              latest,
              +(latest - first).toFixed(6),
              <TrendChart points={points} maxDrift={run.max_drift} />,
            ];
          })}
        />
      )}
    </div>
  );
}

export default function LongRuns() {
  const longruns = useApi(api.longruns, { interval: 5000 });
  const runs = longruns.data?.runs ?? [];
  const unreachable = longruns.data?.unreachable ?? [];

  return (
    <Card title="Long-duration runs" subtitle="Tests that sample over days. Updates every 5 seconds.">
      <ErrorBox error={longruns.error} />
      {unreachable.length > 0 && (
        <Callout tone="warn">
          Not shown, because these nodes are offline: {unreachable.map((r) => ROLE_LABEL[r] ?? r).join(", ")}.
        </Callout>
      )}
      {longruns.loading && !longruns.data ? (
        <Spinner />
      ) : runs.length === 0 ? (
        <p className="muted">No long runs yet.</p>
      ) : (
        // Newest first, like the audit log.
        [...runs].reverse().map((run) => <Run key={`${run.node}/${run.run_id}`} run={run} />)
      )}
    </Card>
  );
}

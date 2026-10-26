// Landing page: one glance at presets, runs, the cluster and stations, and
// a list of what needs attention.
import { Link } from "react-router-dom";

import { api } from "../api.js";
import { Badge, Card, ErrorBox } from "../components.jsx";
import { useApi } from "../useApi.js";

function Stat({ to, label, value, detail }) {
  return (
    <Link to={to} className="stat">
      <span className="stat-label">{label}</span>
      <span className="stat-value">{value ?? "–"}</span>
      <span className="stat-detail muted small">{detail}</span>
    </Link>
  );
}

export default function Overview() {
  const presets = useApi(api.presets);
  const runs = useApi(api.runs);
  const stations = useApi(api.stations);
  const cluster = useApi(api.cluster, { interval: 5000 });

  const p = presets.data ?? [];
  const r = runs.data ?? [];
  const nodes = cluster.data?.nodes ?? [];
  const passed = r.filter((x) => x.verdict?.result === "passed").length;
  const failed = r.filter((x) => x.verdict?.result === "failed").length;
  const online = nodes.filter((n) => n.online).length;

  const attention = [
    ...p.filter((x) => !x.valid).map((x) => ({
      key: `p-${x.file}`, to: `/presets/${x.id}`, status: "invalid", text: `Preset ${x.file} is not valid`,
    })),
    ...r.filter((x) => !x.valid).map((x) => ({
      key: `r-${x.file}`, to: `/runs/${x.file}`, status: "invalid", text: `Run ${x.file} cannot be evaluated`,
    })),
    ...r.filter((x) => x.verdict?.result === "failed").map((x) => ({
      key: `f-${x.file}`, to: `/runs/${x.file}`, status: "failed", text: `Run ${x.file} failed (${x.preset_name})`,
    })),
    ...r.filter((x) => x.stale).map((x) => ({
      key: `s-${x.file}`, to: `/runs/${x.file}`, status: "stale", text: `Run ${x.file} has a stale verdict`,
    })),
    ...r.filter((x) => x.valid && !x.stored).map((x) => ({
      key: `n-${x.file}`, to: `/runs/${x.file}`, status: "not_stored", text: `Run ${x.file} verdict not stored yet`,
    })),
  ];

  const error = presets.error || runs.error || stations.error || cluster.error;

  return (
    <>
      <header className="page-head">
        <h1>Overview</h1>
      </header>
      <ErrorBox error={error} />
      <div className="stats">
        <Stat to="/presets" label="Presets" value={p.length}
          detail={presets.data ? `${p.filter((x) => x.valid).length} valid` : ""} />
        <Stat to="/runs" label="Runs" value={r.length}
          detail={runs.data ? `${passed} passed · ${failed} failed` : ""} />
        <Stat to="/cluster" label="Nodes online" value={cluster.data ? `${online}/${nodes.length}` : null}
          detail={cluster.data ? (online === nodes.length && nodes.length ? "all ready" : "start nodes to use the cluster") : ""} />
        <Stat to="/stations" label="Stations" value={stations.data?.length}
          detail={stations.data ? "safety limit files" : ""} />
      </div>

      <Card title="Needs attention">
        {presets.loading || runs.loading ? (
          <p className="muted">Loading…</p>
        ) : attention.length === 0 ? (
          <p className="muted">Nothing needs attention. Every preset is valid and every run passed.</p>
        ) : (
          <ul className="attention">
            {attention.map((a) => (
              <li key={a.key}>
                <Badge status={a.status}>{a.status.replace("_", " ")}</Badge>
                <Link to={a.to}>{a.text}</Link>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}

// Landing page: one glance at presets, runs, the cluster and stations,
// what needs attention, and shortcuts to the common jobs.
import { Link } from "react-router-dom";

import { api } from "../api.js";
import { Card, Empty, ErrorBox, Icon, PageHeader, Spinner, StatusIcon, TAG_LABEL } from "../components.jsx";
import { useApi } from "../useApi.js";

const QUICK = [
  ["/dashboard", "gauge", "Watch the station", "Live status, approvals and recent results"],
  ["/cluster", "send", "Send a run", "Run an action on the cluster"],
  ["/presets/new", "plus", "Create a preset", "Write a new test"],
  ["/runs", "activity", "Review runs", "Verdicts and what went wrong"],
];

function Stat({ to, icon, tone = "info", label, value, children }) {
  return (
    <Link to={to} className={`stat tone-${tone}`}>
      <span className="stat-icon"><Icon name={icon} size={22} /></span>
      <span className="stat-body">
        <span className="stat-label">{label}</span>
        <span className="stat-value">{value ?? "–"}</span>
        <span className="stat-detail">{children}</span>
      </span>
    </Link>
  );
}

// Passed against failed as one green and red bar.
function PassBar({ passed, failed }) {
  if (!passed && !failed) return null;
  return (
    <span className="passbar" aria-hidden="true">
      {passed > 0 && <span className="passbar-good" style={{ flex: passed }} />}
      {failed > 0 && <span className="passbar-bad" style={{ flex: failed }} />}
    </span>
  );
}

const runName = (file) => file.replace(/\.yaml$/, "");

export default function Overview() {
  const presets = useApi(api.presets);
  const runs = useApi(api.runs);
  const stations = useApi(api.stations);
  const cluster = useApi(api.cluster, { interval: 5000 });

  const p = presets.data ?? [];
  const r = runs.data ?? [];
  const nodes = cluster.data?.nodes ?? [];
  const validPresets = p.filter((x) => x.valid).length;
  const passed = r.filter((x) => x.verdict?.result === "passed").length;
  const failed = r.filter((x) => x.verdict?.result === "failed").length;
  const online = nodes.filter((n) => n.online).length;
  const allOnline = nodes.length > 0 && online === nodes.length;

  const attention = [
    ...p.filter((x) => !x.valid).map((x) => ({
      key: `p-${x.file}`, to: `/presets/${x.id}`, status: "invalid",
      title: `Preset ${x.file} is not valid`, sub: "Fix it before it can be run",
    })),
    ...r.filter((x) => !x.valid).map((x) => ({
      key: `r-${x.file}`, to: `/runs/${x.file}`, status: "invalid",
      title: `${runName(x.file)} cannot be evaluated`, sub: "The run file has problems",
    })),
    ...r.filter((x) => x.verdict?.result === "failed").map((x) => ({
      key: `f-${x.file}`, to: `/runs/${x.file}`, status: "failed",
      title: `${runName(x.file)} failed`, sub: `${x.preset_name} · ${TAG_LABEL[x.verdict.tag] ?? "Cause unknown"}`,
    })),
    ...r.filter((x) => x.stale).map((x) => ({
      key: `s-${x.file}`, to: `/runs/${x.file}`, status: "stale",
      title: `${runName(x.file)} has an out-of-date verdict`, sub: "The preset changed after it was stored",
    })),
    ...r.filter((x) => x.valid && !x.stored).map((x) => ({
      key: `n-${x.file}`, to: `/runs/${x.file}`, status: "not_stored",
      title: `${runName(x.file)} has no stored verdict`, sub: "Store it from the Runs page",
    })),
  ];

  const error = presets.error || runs.error || stations.error || cluster.error;

  return (
    <>
      <PageHeader title="Overview" subtitle="Presets, runs and hardware at a glance." />
      <ErrorBox error={error} />
      <div className="stats">
        <Stat to="/presets" icon="file" tone={validPresets < p.length ? "warn" : "info"} label="Presets"
          value={presets.data ? p.length : null}>
          {presets.data && (validPresets === p.length ? "All valid" : `${p.length - validPresets} not valid`)}
        </Stat>
        <Stat to="/runs" icon="activity" tone={failed ? "bad" : "good"} label="Runs" value={runs.data ? r.length : null}>
          {runs.data && <><PassBar passed={passed} failed={failed} /><span>{passed} passed · {failed} failed</span></>}
        </Stat>
        <Stat to="/cluster" icon="cluster" tone={allOnline ? "good" : online ? "warn" : "bad"} label="Nodes online"
          value={cluster.data ? `${online}/${nodes.length}` : null}>
          {cluster.data && (allOnline ? "Ready for runs" : "Start the nodes to use the cluster")}
        </Stat>
        <Stat to="/stations" icon="server" label="Stations" value={stations.data?.length}>
          {stations.data && "Safety limit files"}
        </Stat>
      </div>

      <div className="two-col even">
        <Card title="Needs attention" actions={attention.length > 0 && <span className="count">{attention.length}</span>}>
          {presets.loading || runs.loading ? (
            <Spinner />
          ) : attention.length === 0 ? (
            <Empty icon="check" title="Nothing needs attention">Every preset is valid and every run passed.</Empty>
          ) : (
            <ul className="rows">
              {attention.map((a) => (
                <li key={a.key}>
                  <Link to={a.to} className="row">
                    <StatusIcon status={a.status} size={30} />
                    <span className="row-main">
                      <span className="row-title">{a.title}</span>
                      <span className="row-sub">{a.sub}</span>
                    </span>
                    <Icon name="chevron" size={16} className="row-go" />
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="Quick actions">
          <ul className="quick">
            {QUICK.map(([to, icon, title, sub]) => (
              <li key={to}>
                <Link to={to} className="quick-item">
                  <span className="quick-icon"><Icon name={icon} size={20} /></span>
                  <span className="row-main">
                    <span className="row-title">{title}</span>
                    <span className="row-sub">{sub}</span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </>
  );
}

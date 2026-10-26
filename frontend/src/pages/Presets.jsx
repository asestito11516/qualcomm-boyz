// Every preset in presets/, and the details and validity checks of the one
// selected.
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../api.js";
import { Badge, Callout, Card, Checks, ErrorBox, Spinner, Table } from "../components.jsx";
import { describeStep, formatTime, hex } from "../format.js";
import { useApi } from "../useApi.js";

function PresetList({ presets, selected }) {
  return (
    <ul className="list" aria-label="Presets">
      {presets.map((p) => (
        <li key={p.file}>
          <Link to={`/presets/${p.id}`} className={p.id === selected ? "active" : ""}
            aria-current={p.id === selected ? "page" : undefined}>
            <span className="list-title">{p.preset?.name ?? p.file}</span>
            <span className="list-meta">
              {p.valid ? (
                <span className="muted small">
                  <code>{p.id}</code> · {p.preset.steps.length} steps · {p.preset.report.length} measurements
                </span>
              ) : (
                <Badge status="invalid">invalid</Badge>
              )}
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function PresetDetail({ entry, runs }) {
  const navigate = useNavigate();
  const preset = entry.preset;
  const myRuns = (runs ?? []).filter((r) => r.run?.preset === entry.id);

  const actions = (
    <>
      <button type="button" className="button" onClick={() => navigate(`/presets/${entry.id}/edit`)}>Edit</button>
      {preset && (
        <button type="button" className="button" onClick={() => navigate(`/presets/new?from=${entry.id}`)}>Duplicate</button>
      )}
    </>
  );

  if (!preset) {
    return (
      <Card title={entry.file} actions={actions}>
        <Callout tone="bad">This file is not a valid preset. Fix the problems below, then it can be run.</Callout>
        <h3>Validity checks</h3>
        <Checks checks={entry.checks} />
      </Card>
    );
  }

  const pins = Object.entries(preset.connections.pins).map(([name, pin]) => [name, "Pin", <code>{pin}</code>]);
  const devices = Object.entries(preset.connections.i2c).map(([name, d]) => [
    name, "I2C device", <code>{hex(d.address)} at {d.speed_hz / 1000} kHz</code>,
  ]);
  const limits = preset.limits;

  return (
    <Card title={preset.name} actions={actions}>
      <p className="muted small mono">{entry.file}</p>
      {preset.description && <p>{preset.description}</p>}

      <h3>Connections</h3>
      <Table headers={["Name", "Type", "Wired to"]} rows={[...pins, ...devices]} empty="No connections." />

      <h3>Limits</h3>
      <dl className="facts">
        <dt>Allowed pins</dt><dd>{limits.allowed_pins.length ? limits.allowed_pins.join(", ") : "none"}</dd>
        <dt>Allowed I2C addresses</dt>
        <dd>{limits.allowed_i2c_addresses.length ? limits.allowed_i2c_addresses.map(hex).join(", ") : "none"}</dd>
        <dt>Voltage</dt><dd>{limits.voltage.min} V to {limits.voltage.max} V</dd>
        <dt>Automatic re-runs</dt><dd>up to {limits.max_reruns}</dd>
      </dl>

      <h3>Steps</h3>
      <Table
        headers={["#", "Step", "What it does", "Passes when", "Measures"]}
        rows={preset.steps.map((step, i) => {
          const [does, passes] = describeStep(step, preset);
          return [i + 1, <code>{step.id}</code>, does, passes, step.measure ? <code>{step.measure}</code> : ""];
        })}
      />

      <h3>Reported measurements</h3>
      <div className="chips">{preset.report.map((m) => <code key={m} className="chip">{m}</code>)}</div>

      <h3>Runs</h3>
      {myRuns.length === 0 ? (
        <p className="muted">No runs of this preset yet.</p>
      ) : (
        <ul className="attention">
          {myRuns.map((r) => (
            <li key={r.file}>
              <Badge status={r.verdict.result}>{r.verdict.result}</Badge>
              <Link to={`/runs/${r.file}`}>{r.file.replace(/\.yaml$/, "")}</Link>
              <span className="muted small">{formatTime(r.run.started_at)}</span>
            </li>
          ))}
        </ul>
      )}

      <h3>Validity checks</h3>
      <Checks checks={entry.checks} />
    </Card>
  );
}

export default function Presets() {
  const { id } = useParams();
  const navigate = useNavigate();
  const presets = useApi(api.presets);
  const runs = useApi(api.runs);

  const list = presets.data ?? [];
  const selected = id ?? list[0]?.id;
  const entry = list.find((p) => p.id === selected);

  return (
    <>
      <header className="page-head">
        <h1>Presets</h1>
        <div className="actions">
          <button type="button" className="button" onClick={presets.reload}>Refresh</button>
          <button type="button" className="button primary" onClick={() => navigate("/presets/new")}>New preset</button>
        </div>
      </header>
      <ErrorBox error={presets.error} />
      {presets.loading && !presets.data ? (
        <Spinner />
      ) : list.length === 0 ? (
        <Callout>No presets in presets/ yet. Create one with “New preset”.</Callout>
      ) : (
        <div className="split">
          <PresetList presets={list} selected={selected} />
          <div>
            {entry ? <PresetDetail entry={entry} runs={runs.data} /> : <Callout tone="warn">No preset {id}.</Callout>}
          </div>
        </div>
      )}
    </>
  );
}

// Every preset in presets/, and the details and validity checks of the one
// selected: its wiring, limits, steps in order, and the runs made with it.
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../api.js";
import { Callout, Card, Checks, Empty, ErrorBox, Icon, PageHeader, Spinner, StatusIcon, Tile } from "../components.jsx";
import { describeStep, formatTime, hex, timeAgo } from "../format.js";
import { useApi } from "../useApi.js";

function PresetList({ presets, selected }) {
  return (
    <ul className="list" aria-label="Presets">
      {presets.map((p) => (
        <li key={p.file}>
          <Link to={`/presets/${p.id}`} className={p.id === selected ? "active" : ""}
            aria-current={p.id === selected ? "page" : undefined}>
            {p.valid ? <span className="list-icon"><Icon name="file" size={16} /></span> : <StatusIcon status="invalid" />}
            <span className="list-text">
              <span className="list-title">{p.preset?.name ?? p.file}</span>
              <span className="list-meta">
                {p.valid
                  ? `${p.preset.steps.length} steps · ${p.preset.report.length} measurements`
                  : <span className="badge tone-bad">Not valid</span>}
              </span>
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
  const now = Date.now();

  const actions = (
    <>
      <button type="button" className="button" onClick={() => navigate(`/presets/${entry.id}/edit`)}>
        <Icon name="edit" size={16} />Edit
      </button>
      {preset && (
        <button type="button" className="button" onClick={() => navigate(`/presets/new?from=${entry.id}`)}>
          <Icon name="copy" size={16} />Duplicate
        </button>
      )}
    </>
  );

  if (!preset) {
    return (
      <Card title={entry.file} actions={actions}>
        <Callout tone="bad" title="This file is not a valid preset">Fix the problems below, then it can be run.</Callout>
        <h3>Validity checks</h3>
        <Checks checks={entry.checks} />
      </Card>
    );
  }

  const limits = preset.limits;
  const pins = Object.entries(preset.connections.pins);
  const devices = Object.entries(preset.connections.i2c);

  return (
    <Card title={preset.name} subtitle={<code>{entry.file}</code>} actions={actions}>
      {preset.description && <p>{preset.description}</p>}

      <h3>Wiring</h3>
      {pins.length + devices.length === 0 ? (
        <p className="muted">No connections.</p>
      ) : (
        <div className="wires">
          {pins.map(([name, pin]) => (
            <span key={name} className="wire">
              <span className="wire-kind">Pin</span>
              <span className="wire-name">{name}</span>
              <Icon name="arrow" size={14} />
              <code>{pin}</code>
            </span>
          ))}
          {devices.map(([name, d]) => (
            <span key={name} className="wire">
              <span className="wire-kind">I2C</span>
              <span className="wire-name">{name}</span>
              <Icon name="arrow" size={14} />
              <code>{hex(d.address)}</code>
              <span className="muted small">{d.speed_hz / 1000} kHz</span>
            </span>
          ))}
        </div>
      )}

      <h3>Limits</h3>
      <div className="tiles">
        <Tile icon="plug" label="Allowed pins">{limits.allowed_pins.length ? limits.allowed_pins.join(", ") : "None"}</Tile>
        <Tile icon="cluster" label="Allowed I2C addresses">
          {limits.allowed_i2c_addresses.length ? limits.allowed_i2c_addresses.map(hex).join(", ") : "None"}
        </Tile>
        <Tile icon="bolt" label="Voltage">{limits.voltage.min} – {limits.voltage.max} V</Tile>
        <Tile icon="refresh" label="Automatic re-runs">Up to {limits.max_reruns}</Tile>
      </div>

      <h3>Steps</h3>
      <ol className="steps">
        {preset.steps.map((step, i) => {
          const [does, passes] = describeStep(step, preset);
          return (
            <li key={step.id} className="step">
              <span className="step-marker">{i + 1}</span>
              <div className="step-body">
                <div className="step-title">{does}</div>
                <div className="step-meta">
                  <code>{step.id}</code>
                  {step.measure && <> · records <code>{step.measure}</code></>}
                </div>
              </div>
              {passes && <div className="step-aside"><span className="pill tone-good">Passes if {passes}</span></div>}
            </li>
          );
        })}
      </ol>

      <h3>Reported measurements</h3>
      <div className="chips">{preset.report.map((m) => <code key={m} className="chip">{m}</code>)}</div>

      <h3>Runs of this preset</h3>
      {myRuns.length === 0 ? (
        <p className="muted">No runs of this preset yet.</p>
      ) : (
        <ul className="rows">
          {myRuns.map((r) => (
            <li key={r.file}>
              <Link to={`/runs/${r.file}`} className="row">
                <StatusIcon status={r.verdict.result} size={26} />
                <span className="row-main">
                  <span className="row-title">{r.file.replace(/\.yaml$/, "")}</span>
                  <span className="row-sub" title={formatTime(r.run.started_at)}>
                    {r.run.station} · {timeAgo(r.run.started_at, now)}
                  </span>
                </span>
                <Icon name="chevron" size={16} className="row-go" />
              </Link>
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
      <PageHeader
        title="Presets"
        subtitle="Reusable tests: how the board is wired, what to do, and what counts as a pass."
        actions={
          <>
            <button type="button" className="button" onClick={presets.reload}><Icon name="refresh" size={16} />Refresh</button>
            <button type="button" className="button primary" onClick={() => navigate("/presets/new")}>
              <Icon name="plus" size={16} />New preset
            </button>
          </>
        }
      />
      <ErrorBox error={presets.error} />
      {presets.loading && !presets.data ? (
        <Spinner />
      ) : list.length === 0 ? (
        <Card><Empty icon="file" title="No presets yet">Create one with “New preset”.</Empty></Card>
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

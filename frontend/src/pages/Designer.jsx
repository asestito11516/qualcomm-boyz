// Lay the cluster out by hand. Nodes are dragged around a canvas, wired
// output to input, and each one is given a job and an implementation (a
// built-in role, a Python function, an HTTP endpoint, a shell command or a
// board sketch).
//
// The layout is connected to the station configuration (SCRUM-53): it
// opens from config/designer.json, built-in role nodes take their address
// and station limits from config/cluster.json, and "Save to station"
// writes both back (see src/teststation/designer.py). Unsaved edits are
// kept in this browser as a draft until then.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api.js";
import { Badge, Callout, Card, ErrorBox, Icon, PageHeader, ROLE_LABEL, Spinner } from "../components.jsx";
import { useApi } from "../useApi.js";

// Layouts made before the designer was connected to the station.
const LEGACY_KEY = "teststation.designer.v1";
// Unsaved edits, with the version of the saved configuration they start from.
const DRAFT_KEY = "teststation.designer.draft.v2";
const GRID = 20;
const NODE_W = 200;
const PORT_Y = 20; // the output port sits level with the node's title row
const HEAD_H = 40; // title row; input rows start below it
const ROW_H = 24; // one input row
const MAX_INPUTS = 8;
const CANVAS_W = 2400;
const CANVAS_H = 1400;

// What a node can be. `group` picks its colour; `impl` is the
// implementation a new node of that type starts with, and `inputs` the
// names of the inputs it starts with (each input takes one wire).
const NODE_TYPES = {
  executor: { label: "Executor", icon: "play", group: "core", job: "Run the test on the DUT", inputs: ["run"], impl: { kind: "builtin", role: "executor" } },
  monitor: { label: "Monitor", icon: "wave", group: "core", job: "Measure the reference", inputs: ["run"], impl: { kind: "builtin", role: "monitor" } },
  triage: { label: "Triage", icon: "tag", group: "core", job: "Classify the result", inputs: ["readings"], impl: { kind: "builtin", role: "triage" } },
  reporter: { label: "Reporter", icon: "file", group: "core", job: "Write the report", inputs: ["result"], impl: { kind: "builtin", role: "reasoner_reporter" } },
  sensor: { label: "Sensor", icon: "thermo", group: "io", job: "Read an input", inputs: [], impl: { kind: "python", module: "" } },
  actuator: { label: "Actuator", icon: "bolt", group: "io", job: "Drive an output", inputs: ["command"], impl: { kind: "python", module: "" } },
  power: { label: "Power supply", icon: "plug", group: "io", job: "Supply the DUT", inputs: ["enable"], impl: { kind: "http", url: "" } },
  logic: { label: "Logic / branch", icon: "chevron", group: "logic", job: "Route on a condition", inputs: ["a", "b"], impl: { kind: "python", module: "" } },
  store: { label: "Data store", icon: "server", group: "logic", job: "Keep results", inputs: ["data"], impl: { kind: "http", url: "" } },
  custom: { label: "Custom", icon: "chip", group: "custom", job: "Anything you like", inputs: ["in"], impl: { kind: "none" } },
};

// Where input `i` of a node sits, relative to the node's top.
const inputY = (i) => HEAD_H + i * ROW_H + ROW_H / 2;

const GROUPS = [
  ["core", "Cluster roles", "info"],
  ["io", "Hardware I/O", "good"],
  ["logic", "Logic & data", "warn"],
  ["custom", "Custom", "neutral"],
];
const GROUP_TONE = Object.fromEntries(GROUPS.map(([g, , tone]) => [g, tone]));

// How a node does its job, and the fields each way needs.
const IMPL_KINDS = {
  builtin: { label: "Built-in role", fields: [["role", "Role", "select"]] },
  python: { label: "Python function", fields: [["module", "module:function", "text", "teststation.plugins.adc:read"]] },
  http: { label: "HTTP endpoint", fields: [["url", "URL", "text", "http://192.168.1.20:9000/run"]] },
  shell: { label: "Shell command", fields: [["command", "Command", "text", "./scripts/measure.sh --pin 3"]] },
  sketch: { label: "Board sketch", fields: [["sketch", "Sketch file", "text", "sketches/pwm_driver.ino"], ["board", "Board / FQBN", "text", "arduino:zephyr:unoq"]] },
  none: { label: "Not implemented yet", fields: [] },
};

const ROLES = ["executor", "monitor", "triage", "reasoner_reporter"];

const snap = (v) => Math.round(v / GRID) * GRID;
const newId = (prefix) => `${prefix}-${Math.random().toString(36).slice(2, 8)}`;
const makeInputs = (names) => names.map((name) => ({ id: newId("in"), name }));

function makeNode(type, x, y, extra = {}) {
  const t = NODE_TYPES[type];
  return {
    id: newId(type),
    type,
    name: t.label,
    job: t.job,
    x: snap(x),
    y: snap(y),
    host: "",
    port: "",
    limits: "", // a station limits file in config/stations/, for a built-in role
    inputs: makeInputs(t.inputs),
    impl: { ...t.impl },
    config: "{}",
    notes: "",
    ...extra,
  };
}

// Layouts saved before nodes had separate inputs get one input each, input
// ids are made unique across the layout (wires find their input by id
// alone), and every wire is pinned to an input that exists.
function normalize({ nodes, edges }) {
  const seen = new Set();
  const renamed = {}; // node id -> { old input id: new input id }
  const fixed = nodes.map((n) => {
    const inputs = (Array.isArray(n.inputs) ? n.inputs : makeInputs(["in"])).map((p) => {
      if (!seen.has(p.id)) {
        seen.add(p.id);
        return p;
      }
      const id = newId("in");
      (renamed[n.id] ??= {})[p.id] = id;
      return { ...p, id };
    });
    return { ...n, inputs };
  });
  const byId = Object.fromEntries(fixed.map((n) => [n.id, n]));
  const taken = new Set();
  const wires = [];
  for (const raw of edges) {
    const e = { ...raw, toPort: renamed[raw.to]?.[raw.toPort] ?? raw.toPort };
    const inputs = byId[e.to]?.inputs ?? [];
    const toPort = inputs.some((p) => p.id === e.toPort) && !taken.has(e.toPort)
      ? e.toPort
      : inputs.find((p) => !taken.has(p.id))?.id;
    if (!byId[e.from] || !toPort) continue;
    taken.add(toPort);
    wires.push({ ...e, toPort });
  }
  return { nodes: fixed, edges: wires };
}

// The station file name a cluster.json "limits" entry points at:
// "stations/station_1.json" -> "station_1.json".
const limitsFile = (path) => String(path ?? "").replace(/^stations\//, "");

// The pipeline the cluster runs today, as a starting layout, at the
// addresses in cluster.json.
function defaultLayout(cluster = {}) {
  const types = ["executor", "monitor", "triage", "reporter"];
  const nodes = types.map((type, i) => {
    const role = NODE_TYPES[type].impl.role;
    const entry = cluster[role] ?? { host: "127.0.0.1", port: 8711 + i };
    return makeNode(type, 60 + i * 280, 120,
      { id: role, host: entry.host ?? "", port: String(entry.port ?? ""), limits: limitsFile(entry.limits) });
  });
  const edges = nodes.slice(1).map((n, i) => ({ id: newId("edge"), from: nodes[i].id, to: n.id, toPort: n.inputs[0].id, label: "" }));
  return { nodes, edges };
}

// cluster.json is what the nodes actually run with, so it wins over the
// layout: the node for each role shows that role's address and limits,
// even if cluster.json was edited by hand since the layout was saved.
function withCluster({ nodes, edges }, cluster = {}) {
  const taken = new Set();
  return {
    edges,
    nodes: nodes.map((n) => {
      const role = n.impl?.kind === "builtin" ? n.impl.role : null;
      const entry = role && !taken.has(role) ? cluster[role] : null;
      const node = { limits: "", ...n };
      if (!entry) return node;
      taken.add(role);
      return { ...node, host: entry.host ?? "", port: String(entry.port ?? ""), limits: limitsFile(entry.limits) };
    }),
  };
}

function readLayout(key, pick = (v) => v) {
  try {
    const parsed = pick(JSON.parse(localStorage.getItem(key) ?? "null"));
    return Array.isArray(parsed?.nodes) && Array.isArray(parsed?.edges) ? normalize(parsed) : null;
  } catch {
    return null;
  }
}

// What the page opens with: the saved layout (or the default pipeline),
// and the layout to edit, which is this browser's draft when there is one
// for the same saved version.
function opening(state) {
  const saved = withCluster(state.layout ? normalize(state.layout) : defaultLayout(state.cluster), state.cluster);
  const draft = readLayout(DRAFT_KEY, (d) => (d?.version === state.version ? d.layout : null));
  // Layouts made before saving existed, picked up once as a draft.
  const legacy = !state.layout && !draft ? readLayout(LEGACY_KEY) : null;
  return {
    server: { version: state.version, cluster: state.cluster, saved: JSON.stringify(saved) },
    layout: draft ?? (legacy && withCluster(legacy, state.cluster)) ?? saved,
  };
}

// Things worth fixing before this layout could run.
function problemsOf({ nodes, edges }) {
  const problems = [];
  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const incoming = new Set(edges.map((e) => e.to));
  const outgoing = new Set(edges.map((e) => e.from));
  const fed = new Set(edges.map((e) => e.toPort));

  for (const n of nodes) {
    if (!incoming.has(n.id) && !outgoing.has(n.id) && nodes.length > 1) {
      problems.push({ node: n.id, text: `${n.name} is not wired to anything.` });
    } else {
      const open = n.inputs.filter((p) => !fed.has(p.id)).map((p) => p.name || "unnamed");
      if (open.length) {
        problems.push({ node: n.id, tone: "neutral", text: `${n.name}: nothing feeds ${open.join(", ")}.` });
      }
    }
    const names = n.inputs.map((p) => p.name.trim()).filter(Boolean);
    if (new Set(names).size < names.length) problems.push({ node: n.id, text: `${n.name}: two inputs share a name.` });
    const kind = IMPL_KINDS[n.impl.kind];
    if (n.impl.kind === "none") {
      problems.push({ node: n.id, tone: "neutral", text: `${n.name} has no implementation yet.` });
    }
    for (const [field, label] of kind?.fields ?? []) {
      if (!String(n.impl[field] ?? "").trim()) problems.push({ node: n.id, text: `${n.name}: ${label} is empty.` });
    }
    try {
      const c = JSON.parse(n.config || "{}");
      if (typeof c !== "object" || c === null || Array.isArray(c)) throw new Error();
    } catch {
      problems.push({ node: n.id, text: `${n.name}: parameters are not a JSON object.` });
    }
  }

  const roleUse = {};
  for (const n of nodes) {
    if (n.impl.kind === "builtin" && n.impl.role) (roleUse[n.impl.role] ??= []).push(n);
  }
  for (const [role, users] of Object.entries(roleUse)) {
    if (users.length > 1) problems.push({ text: `${users.length} nodes use the ${ROLE_LABEL[role]} role.` });
  }
  // The station needs every role, each at an address, to save.
  for (const role of ROLES) {
    if (!roleUse[role]) problems.push({ text: `No node runs the ${ROLE_LABEL[role]} role; the station needs all four.` });
  }
  for (const users of Object.values(roleUse)) {
    for (const n of users) {
      if (!n.host || !n.port) problems.push({ node: n.id, text: `${n.name}: needs a host and port for cluster.json.` });
    }
  }

  const addrs = {};
  for (const n of nodes) {
    if (n.host && n.port) (addrs[`${n.host}:${n.port}`] ??= []).push(n.name);
  }
  for (const [addr, names] of Object.entries(addrs)) {
    if (names.length > 1) problems.push({ text: `${names.join(" and ")} share ${addr}.` });
  }

  // A loop would pass a run round forever.
  const next = {};
  for (const e of edges) (next[e.from] ??= []).push(e.to);
  const state = {};
  const visit = (id) => {
    if (state[id] === 1) return true;
    if (state[id] === 2) return false;
    state[id] = 1;
    const looped = (next[id] ?? []).some(visit);
    state[id] = 2;
    return looped;
  };
  if (nodes.some((n) => visit(n.id))) problems.push({ text: "The wiring has a loop, so a run could go round forever." });

  return problems.filter((p) => !p.node || byId[p.node]);
}

// A smooth curve from an output port to an input port.
function wirePath(x1, y1, x2, y2) {
  const dx = Math.max(60, Math.abs(x2 - x1) / 2);
  return `M${x1} ${y1} C${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
}

function Palette({ onAdd }) {
  return (
    <div className="dz-palette" aria-label="Node types">
      {GROUPS.map(([group, label, tone]) => (
        <div key={group} className="dz-palette-group">
          <span className="dz-palette-label">{label}</span>
          {Object.entries(NODE_TYPES).filter(([, t]) => t.group === group).map(([type, t]) => (
            <button key={type} type="button" className={`dz-chip tone-${tone}`} draggable
              title={`Drag onto the canvas, or click to add a ${t.label}`}
              onDragStart={(e) => {
                e.dataTransfer.setData("application/x-node-type", type);
                e.dataTransfer.effectAllowed = "copy";
              }}
              onClick={() => onAdd(type)}>
              <Icon name={t.icon} size={14} />{t.label}
            </button>
          ))}
        </div>
      ))}
    </div>
  );
}

function NodeBox({ node, selected, status, warn, fed, onPointerDown, onPortDown, onSelect }) {
  const t = NODE_TYPES[node.type] ?? NODE_TYPES.custom;
  const tone = GROUP_TONE[t.group];
  return (
    <div className={`dz-node tone-${tone}${selected ? " selected" : ""}`} style={{ left: node.x, top: node.y, width: NODE_W }}
      data-node={node.id} onPointerDown={onPointerDown}
      onClick={(e) => { e.stopPropagation(); onSelect(); }}>
      <span className="dz-port out" style={{ top: PORT_Y - 7 }} title="Drag to another node to wire them"
        onPointerDown={(e) => { e.stopPropagation(); onPortDown(e); }} />
      <div className="dz-node-head" style={{ height: HEAD_H }}>
        <span className="dz-node-icon"><Icon name={t.icon} size={14} /></span>
        <span className="dz-node-name">{node.name || t.label}</span>
        {status && <span className={`dz-live tone-${status === "online" ? "good" : "bad"}`} title={`Role ${status}`} />}
      </div>
      {node.inputs.length > 0 && (
        <ul className="dz-inputs">
          {node.inputs.map((p) => (
            <li key={p.id} style={{ height: ROW_H }} data-in-port={p.id}>
              <span className={`dz-port in${fed.has(p.id) ? " fed" : ""}`} title={`Input: ${p.name || "unnamed"}`} />
              {p.name || <span className="muted">unnamed</span>}
            </li>
          ))}
        </ul>
      )}
      <div className="dz-node-body">
        <span className="dz-node-job">{node.job || <span className="muted">No job set</span>}</span>
        <span className="dz-node-impl">
          {IMPL_KINDS[node.impl.kind]?.label ?? node.impl.kind}
          {node.impl.kind === "builtin" && node.impl.role && ` · ${ROLE_LABEL[node.impl.role]}`}
        </span>
        {(node.host || node.port) && <span className="dz-node-addr">{node.host}{node.port && `:${node.port}`}</span>}
        {node.impl.kind === "builtin" && node.limits && (
          <span className="dz-node-addr" title="Station limits file">limits: {node.limits}</span>
        )}
        {warn > 0 && <span className="dz-node-warn"><Icon name="alert" size={12} />{warn}</span>}
      </div>
    </div>
  );
}

// How many inputs a node has, and what each is called. Removing an input
// also removes the wire into it.
function InputsEditor({ inputs, fed, onChange }) {
  const rename = (id, name) => onChange(inputs.map((p) => (p.id === id ? { ...p, name } : p)));
  const add = () => onChange([...inputs, { id: newId("in"), name: `in${inputs.length + 1}` }]);
  const move = (i, by) => {
    const next = [...inputs];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    onChange(next);
  };
  return (
    <fieldset className="dz-fieldset">
      <legend>Inputs</legend>
      <div className="dz-stepper">
        <button type="button" className="button small" aria-label="Remove the last input"
          disabled={inputs.length === 0} onClick={() => onChange(inputs.slice(0, -1))}>
          <Icon name="minus" size={14} />
        </button>
        <span className="dz-stepper-count" aria-live="polite">{inputs.length}</span>
        <button type="button" className="button small" aria-label="Add an input"
          disabled={inputs.length >= MAX_INPUTS} onClick={add}>
          <Icon name="plus" size={14} />
        </button>
        <span className="muted small">
          {inputs.length === 0 ? "None: this node only starts things." : `Each takes one wire. Up to ${MAX_INPUTS}.`}
        </span>
      </div>
      {inputs.length > 0 && (
        <ol className="dz-input-list">
          {inputs.map((p, i) => (
            <li key={p.id}>
              <span className={`dz-port-dot${fed.has(p.id) ? " fed" : ""}`} title={fed.has(p.id) ? "Wired" : "Not wired"} />
              <input className="mono" value={p.name} aria-label={`Input ${i + 1} name`}
                onChange={(e) => rename(p.id, e.target.value)} />
              <button type="button" className="button small" aria-label="Move up" disabled={i === 0}
                onClick={() => move(i, -1)}><Icon name="chevron" size={12} className="dz-up" /></button>
              <button type="button" className="button small" aria-label="Remove this input"
                onClick={() => onChange(inputs.filter((x) => x.id !== p.id))}><Icon name="cross" size={12} /></button>
            </li>
          ))}
        </ol>
      )}
    </fieldset>
  );
}

// Which station limits file a built-in role runs under, from
// config/stations/. Only the executor drives pins, so only it is offered.
function StationLimits({ node, stations, onChange }) {
  if (node.impl.kind !== "builtin" || node.impl.role !== "executor") return null;
  const list = stations ?? [];
  const chosen = list.find((s) => s.file === node.limits);
  const l = chosen?.limits;
  return (
    <>
      <label>
        <span>Station limits</span>
        <select value={node.limits ?? ""} onChange={(e) => onChange({ limits: e.target.value })}>
          <option value="">None: reject every pin command</option>
          {node.limits && !chosen && <option value={node.limits}>{node.limits} (missing)</option>}
          {list.map((s) => (
            <option key={s.file} value={s.file} disabled={!s.valid}>
              {s.limits?.station_id ?? s.file} · {s.file}{s.valid ? "" : " (invalid)"}
            </option>
          ))}
        </select>
      </label>
      <p className="field-hint">
        {l
          ? `Up to ${l.max_voltage_v} V and ${l.max_current_a} A on pins ${l.allowed_pins.join(", ")}; ${l.temperature_ceiling_c} °C ceiling.`
          : node.limits
            ? "This file is not in config/stations/, so the station cannot be saved."
            : "Without limits the executor fails closed: no pin command reaches hardware."}
      </p>
    </>
  );
}

function Inspector({ node, edge, nodes, edges, stations, onChange, onInputsChange, onEdgeChange, onDelete, onDuplicate }) {
  const fed = new Set(edges.map((e) => e.toPort));
  if (edge) {
    const from = nodes.find((n) => n.id === edge.from);
    const to = nodes.find((n) => n.id === edge.to);
    return (
      <div className="form">
        <p className="muted small">Wire from <strong>{from?.name}</strong> to <strong>{to?.name}</strong>.</p>
        <label>
          <span>Into input</span>
          <select value={edge.toPort} onChange={(e) => onEdgeChange({ toPort: e.target.value })}>
            {(to?.inputs ?? []).map((p) => (
              <option key={p.id} value={p.id} disabled={p.id !== edge.toPort && fed.has(p.id)}>
                {p.name || "unnamed"}{p.id !== edge.toPort && fed.has(p.id) ? " (wired)" : ""}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Label <span className="muted small">(optional)</span></span>
          <input value={edge.label} placeholder="e.g. on fail, voltage, every 5 s"
            onChange={(e) => onEdgeChange({ label: e.target.value })} />
        </label>
        <div className="actions">
          <button type="button" className="button small" onClick={onDelete}><Icon name="cross" size={14} />Delete wire</button>
        </div>
      </div>
    );
  }
  if (!node) {
    return (
      <div className="dz-help muted small">
        <p><strong>Drag</strong> a node type from the bar above onto the canvas, or click it to add one.</p>
        <p><strong>Move</strong> a node by dragging it. <strong>Wire</strong> two nodes by dragging from the dot on
          a node's right edge onto one of another node's inputs (or anywhere on it, for its first free input).</p>
        <p><strong>Click</strong> a node or wire to edit it here. Delete or Backspace removes it.</p>
      </div>
    );
  }
  const kind = IMPL_KINDS[node.impl.kind] ?? IMPL_KINDS.none;
  const setImpl = (patch) => onChange({ impl: { ...node.impl, ...patch } });
  let configError = null;
  try {
    const c = JSON.parse(node.config || "{}");
    if (typeof c !== "object" || c === null || Array.isArray(c)) configError = "Must be a JSON object.";
  } catch (err) {
    configError = err.message;
  }

  return (
    <div className="form">
      <label>
        <span>Name</span>
        <input value={node.name} onChange={(e) => onChange({ name: e.target.value })} />
      </label>
      <label>
        <span>Type</span>
        <select value={node.type} onChange={(e) => onChange({ type: e.target.value })}>
          {GROUPS.map(([group, label]) => (
            <optgroup key={group} label={label}>
              {Object.entries(NODE_TYPES).filter(([, t]) => t.group === group)
                .map(([type, t]) => <option key={type} value={type}>{t.label}</option>)}
            </optgroup>
          ))}
        </select>
      </label>
      <label>
        <span>What it does</span>
        <input value={node.job} placeholder="e.g. Read the 3.3 V rail every second"
          onChange={(e) => onChange({ job: e.target.value })} />
      </label>

      <InputsEditor inputs={node.inputs} fed={fed} onChange={onInputsChange} />

      <fieldset className="dz-fieldset">
        <legend>Implementation</legend>
        <div className="segmented dz-kinds" role="radiogroup" aria-label="Implementation">
          {Object.entries(IMPL_KINDS).map(([k, v]) => (
            <button key={k} type="button" role="radio" aria-checked={node.impl.kind === k}
              className={node.impl.kind === k ? "on" : ""} onClick={() => setImpl({ kind: k })}>
              {v.label}
            </button>
          ))}
        </div>
        {kind.fields.map(([field, label, input, placeholder]) => (
          <label key={field}>
            <span>{label}</span>
            {input === "select" ? (
              <select value={node.impl[field] ?? ""} onChange={(e) => setImpl({ [field]: e.target.value })}>
                <option value="">Choose…</option>
                {ROLES.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]}</option>)}
              </select>
            ) : (
              <input className="mono" value={node.impl[field] ?? ""} placeholder={placeholder}
                onChange={(e) => setImpl({ [field]: e.target.value })} />
            )}
          </label>
        ))}
        {node.impl.kind === "none" && (
          <p className="field-hint">A placeholder: wire it up now, decide how it works later.</p>
        )}
      </fieldset>

      <div className="dz-row">
        <label>
          <span>Host</span>
          <input className="mono" value={node.host} placeholder="127.0.0.1" onChange={(e) => onChange({ host: e.target.value })} />
        </label>
        <label className="dz-port-field">
          <span>Port</span>
          <input className="mono" value={node.port} inputMode="numeric" placeholder="8711"
            onChange={(e) => onChange({ port: e.target.value.replace(/\D/g, "").slice(0, 5) })} />
        </label>
      </div>
      {node.impl.kind === "builtin" && node.impl.role && (
        <p className="field-hint">Saved to config/cluster.json as the {ROLE_LABEL[node.impl.role]} node's address.</p>
      )}
      <StationLimits node={node} stations={stations} onChange={onChange} />
      <label>
        <span>Parameters (JSON)</span>
        <textarea className="code-editor short" value={node.config} spellCheck={false}
          onChange={(e) => onChange({ config: e.target.value })} />
      </label>
      {configError && <p className="field-hint problem">{configError}</p>}
      <label>
        <span>Notes</span>
        <textarea rows={2} value={node.notes} onChange={(e) => onChange({ notes: e.target.value })} />
      </label>
      <div className="actions">
        <button type="button" className="button small" onClick={onDuplicate}><Icon name="copy" size={14} />Duplicate</button>
        <button type="button" className="button small" onClick={onDelete}><Icon name="cross" size={14} />Delete</button>
      </div>
    </div>
  );
}

const humanizeFirst = (text) => text.charAt(0).toUpperCase() + text.slice(1);

const HEADER = {
  title: "Cluster designer",
  crumbs: "Hardware",
  subtitle: "Lay out the nodes, wire them together and decide what each one does and how.",
};

// Loads the saved layout and cluster.json, then hands them to the editor.
// Reloading starts a fresh editor on what is saved now.
export default function Designer() {
  const [state, setState] = useState(null);
  const [error, setError] = useState(null);
  const [generation, setGeneration] = useState(0);
  const load = useCallback(async () => {
    try {
      setState(await api.designer());
      setError(null);
      setGeneration((g) => g + 1);
    } catch (err) {
      setError(err);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  if (!state) {
    return (
      <>
        <PageHeader {...HEADER} />
        <ErrorBox error={error} />
        {!error && <Spinner label="Loading the station configuration" />}
      </>
    );
  }
  return <Editor key={generation} initial={state} onReload={load} />;
}

function Editor({ initial, onReload }) {
  const cluster = useApi(api.cluster, { interval: 5000 });
  const stations = useApi(api.stations);
  const [start] = useState(() => opening(initial));
  const [server, setServer] = useState(start.server); // what is saved: { version, cluster, saved }
  const [layout, setLayout] = useState(start.layout);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(null); // { message, problems, conflict }
  const [notice, setNotice] = useState(null); // { tone, text }, shown for a few seconds
  const [selected, setSelected] = useState(null); // { kind: "node" | "edge", id }
  const [pending, setPending] = useState(null); // a wire being drawn: { from, x, y }
  const [importError, setImportError] = useState(null);
  const canvasRef = useRef(null);
  const fileRef = useRef(null);
  // Dropping a wire ends in a click on the canvas, which would clear the
  // selection; this swallows that one click.
  const justWired = useRef(false);
  // The latest layout, for pointer handlers that outlive a render.
  const layoutRef = useRef(layout);
  layoutRef.current = layout;
  const { nodes, edges } = layout;

  const dirty = useMemo(() => JSON.stringify(layout) !== server.saved, [layout, server.saved]);

  // Unsaved edits survive a refresh as a draft; a saved layout needs none.
  useEffect(() => {
    try {
      if (dirty) localStorage.setItem(DRAFT_KEY, JSON.stringify({ version: server.version, layout }));
      else localStorage.removeItem(DRAFT_KEY);
      localStorage.removeItem(LEGACY_KEY);
    } catch {
      /* Storage blocked: edits still work until the page closes. */
    }
  }, [dirty, layout, server.version]);

  const save = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      const state = await api.saveDesigner(layout, server.version);
      const saved = withCluster(normalize(state.layout), state.cluster);
      setServer({ version: state.version, cluster: state.cluster, saved: JSON.stringify(saved) });
      setLayout(saved);
      setNotice({ tone: "good", text: "Saved. The nodes use the new cluster.json the next time they start." });
    } catch (err) {
      setSaveError({ message: err.message, problems: err.body?.problems ?? [], conflict: err.status === 409 });
    } finally {
      setSaving(false);
    }
  };

  const revert = () => {
    if (!window.confirm("Throw away the changes since the last save?")) return;
    setLayout(JSON.parse(server.saved));
    setSelected(null);
    setSaveError(null);
  };

  const reload = () => {
    if (dirty && !window.confirm("Reloading throws away the changes since the last save. Reload?")) return;
    try {
      localStorage.removeItem(DRAFT_KEY);
    } catch {
      /* nothing saved to drop */
    }
    onReload();
  };

  const online = useMemo(
    () => Object.fromEntries((cluster.data?.nodes ?? []).map((n) => [n.role, n.online ? "online" : "offline"])),
    [cluster.data],
  );
  const problems = useMemo(() => problemsOf(layout), [layout]);
  const warnCount = useMemo(() => {
    const count = {};
    for (const p of problems) if (p.node && p.tone !== "neutral") count[p.node] = (count[p.node] ?? 0) + 1;
    return count;
  }, [problems]);

  const updateNode = useCallback((id, patch) => {
    setLayout((l) => ({ ...l, nodes: l.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n)) }));
  }, []);

  // Where a pointer event lands on the canvas, scroll included.
  const toCanvas = (e) => {
    const el = canvasRef.current;
    const rect = el.getBoundingClientRect();
    return { x: e.clientX - rect.left + el.scrollLeft, y: e.clientY - rect.top + el.scrollTop };
  };

  const addNode = (type, at) => {
    const el = canvasRef.current;
    const pos = at ?? {
      x: el.scrollLeft + el.clientWidth / 2 - NODE_W / 2 + (nodes.length % 5) * GRID,
      y: el.scrollTop + el.clientHeight / 2 - 40 + (nodes.length % 5) * GRID,
    };
    const node = makeNode(type, Math.max(0, pos.x), Math.max(0, pos.y));
    setLayout((l) => ({ ...l, nodes: [...l.nodes, node] }));
    setSelected({ kind: "node", id: node.id });
  };

  const removeSelected = useCallback(() => {
    if (!selected) return;
    setLayout((l) => (selected.kind === "node"
      ? { nodes: l.nodes.filter((n) => n.id !== selected.id), edges: l.edges.filter((e) => e.from !== selected.id && e.to !== selected.id) }
      : { ...l, edges: l.edges.filter((e) => e.id !== selected.id) }));
    setSelected(null);
  }, [selected]);

  useEffect(() => {
    const onKey = (e) => {
      if (e.target.closest?.("input, textarea, select")) return;
      if (e.key === "Delete" || e.key === "Backspace") {
        e.preventDefault();
        removeSelected();
      } else if (e.key === "Escape") {
        setSelected(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [removeSelected]);

  // Dragging a node: follow the pointer, snapped to the grid.
  const startMove = (node) => (e) => {
    if (e.button !== 0 || e.target.closest(".dz-port")) return;
    const start = toCanvas(e);
    const offset = { x: start.x - node.x, y: start.y - node.y };
    const move = (ev) => {
      const p = toCanvas(ev);
      updateNode(node.id, {
        x: Math.min(CANVAS_W - NODE_W, Math.max(0, snap(p.x - offset.x))),
        y: Math.min(CANVAS_H - 80, Math.max(0, snap(p.y - offset.y))),
      });
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  // A node's inputs changed: wires into inputs that are gone go with them.
  const setInputs = (id, inputs) => {
    const keep = new Set(inputs.map((p) => p.id));
    setLayout((l) => ({
      nodes: l.nodes.map((n) => (n.id === id ? { ...n, inputs } : n)),
      edges: l.edges.filter((e) => e.to !== id || keep.has(e.toPort)),
    }));
  };

  useEffect(() => {
    if (!notice) return undefined;
    const timer = setTimeout(() => setNotice(null), 3500);
    return () => clearTimeout(timer);
  }, [notice]);

  // Drawing a wire: a loose end follows the pointer until it is dropped on
  // one of another node's inputs, or on the node itself for its first free
  // input. An input already wired is rewired to the new source.
  const startWire = (node) => (e) => {
    setSelected({ kind: "node", id: node.id });
    setPending({ from: node.id, ...toCanvas(e) });
    const move = (ev) => setPending((p) => p && { ...p, ...toCanvas(ev) });
    const up = (ev) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      setPending(null);
      justWired.current = true;
      setTimeout(() => { justWired.current = false; }, 0);
      const hit = document.elementFromPoint(ev.clientX, ev.clientY);
      const target = hit?.closest("[data-node]")?.dataset.node;
      if (!target || target === node.id) return;
      const l = layoutRef.current;
      const inputs = l.nodes.find((n) => n.id === target)?.inputs ?? [];
      const fed = new Set(l.edges.map((x) => x.toPort));
      const name = l.nodes.find((n) => n.id === target)?.name;
      let port = hit.closest("[data-in-port]")?.dataset.inPort;
      if (!port) {
        port = inputs.find((p) => !fed.has(p.id))?.id;
        if (!port) {
          setNotice({ tone: "warn", text: inputs.length
            ? `Every input of ${name} is wired. Drop onto one to rewire it, or add an input.`
            : `${name} has no inputs. Add one in its settings first.` });
          return;
        }
      }
      setLayout((cur) => ({
        ...cur,
        edges: [...cur.edges.filter((x) => x.toPort !== port), { id: newId("edge"), from: node.id, to: target, toPort: port, label: "" }],
      }));
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const exportJson = () => {
    const blob = new Blob([JSON.stringify(layout, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "cluster-layout.json";
    a.click();
    URL.revokeObjectURL(url);
  };

  const importJson = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setImportError(null);
    try {
      const parsed = JSON.parse(await file.text());
      if (!Array.isArray(parsed?.nodes) || !Array.isArray(parsed?.edges)) throw new Error("Expected { nodes: [...], edges: [...] }.");
      setLayout(normalize(parsed));
      setSelected(null);
    } catch (err) {
      setImportError(`Could not import ${file.name}: ${err.message}`);
    }
  };

  const reset = () => {
    if (!window.confirm("Replace this layout with the default four-node pipeline? Nothing is saved until you save it.")) return;
    setLayout(defaultLayout(server.cluster));
    setSelected(null);
  };

  const byId = Object.fromEntries(nodes.map((n) => [n.id, n]));
  const selNode = selected?.kind === "node" ? byId[selected.id] : null;
  const selEdge = selected?.kind === "edge" ? edges.find((e) => e.id === selected.id) : null;
  const blocking = problems.filter((p) => p.tone !== "neutral");
  const fed = new Set(edges.map((e) => e.toPort));
  const portY = (n, portId) => n.y + inputY(Math.max(0, n.inputs.findIndex((p) => p.id === portId)));

  return (
    <>
      <PageHeader {...HEADER}
        actions={(
          <>
            <button type="button" className="button" onClick={() => fileRef.current?.click()}><Icon name="file" size={16} />Import</button>
            <button type="button" className="button" onClick={exportJson}><Icon name="send" size={16} />Export JSON</button>
            <button type="button" className="button" onClick={reset}><Icon name="refresh" size={16} />Reset</button>
            <button type="button" className="button primary" disabled={!dirty || saving} onClick={save}>
              <Icon name="check" size={16} />{saving ? "Saving…" : "Save to station"}
            </button>
            <input ref={fileRef} type="file" accept="application/json,.json" hidden onChange={importJson} />
          </>
        )} />
      {importError && <Callout tone="bad" role="alert">{importError}</Callout>}
      {notice && <Callout tone={notice.tone} role="status">{notice.text}</Callout>}
      {saveError && (
        <Callout tone="bad" role="alert" title={saveError.conflict ? "Saved by someone else" : "Not saved"}>
          <p>{humanizeFirst(saveError.message)}.</p>
          {saveError.problems.length > 0 && (
            <ul className="dz-save-problems">{saveError.problems.map((p) => <li key={p}>{p}</li>)}</ul>
          )}
          {saveError.conflict && (
            <button type="button" className="button small" onClick={reload}><Icon name="refresh" size={14} />Reload</button>
          )}
        </Callout>
      )}
      <div className="dz-status" role="status">
        {dirty ? <Badge status="pending">Unsaved changes</Badge> : <Badge status="valid">Saved</Badge>}
        <span className="muted small">
          {dirty
            ? "Kept in this browser until you save. Saving writes config/designer.json and the role addresses and station limits in config/cluster.json."
            : "Built-in role nodes match config/cluster.json. Custom nodes and wiring are stored in config/designer.json; runs still pass through the four roles in order."}
        </span>
        {dirty && <button type="button" className="button small" onClick={revert}>Discard changes</button>}
      </div>

      <Palette onAdd={(type) => addNode(type)} />

      <div className="dz-layout">
        <div className="dz-canvas" ref={canvasRef}
          onClick={() => {
            if (!justWired.current) setSelected(null);
          }}
          onDragOver={(e) => { if (e.dataTransfer.types.includes("application/x-node-type")) e.preventDefault(); }}
          onDrop={(e) => {
            const type = e.dataTransfer.getData("application/x-node-type");
            if (!NODE_TYPES[type]) return;
            e.preventDefault();
            const p = toCanvas(e);
            addNode(type, { x: p.x - NODE_W / 2, y: p.y - PORT_Y });
          }}>
          <div className="dz-surface" style={{ width: CANVAS_W, height: CANVAS_H }}>
            <svg className="dz-wires" width={CANVAS_W} height={CANVAS_H}>
              <defs>
                <marker id="dz-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M0 0L10 5L0 10z" fill="context-stroke" />
                </marker>
              </defs>
              {edges.map((e) => {
                const a = byId[e.from];
                const b = byId[e.to];
                if (!a || !b) return null;
                const by = portY(b, e.toPort);
                const d = wirePath(a.x + NODE_W, a.y + PORT_Y, b.x, by);
                const on = selected?.kind === "edge" && selected.id === e.id;
                const mx = (a.x + NODE_W + b.x) / 2;
                const my = (a.y + PORT_Y + by) / 2;
                return (
                  <g key={e.id} className={`dz-wire${on ? " selected" : ""}`}
                    onClick={(ev) => { ev.stopPropagation(); setSelected({ kind: "edge", id: e.id }); }}>
                    <path d={d} className="dz-wire-hit" />
                    <path d={d} className="dz-wire-line" markerEnd="url(#dz-arrow)" />
                    {e.label && (
                      <text x={mx} y={my - 8} textAnchor="middle" className="dz-wire-label">{e.label}</text>
                    )}
                  </g>
                );
              })}
              {pending && byId[pending.from] && (
                <path className="dz-wire-pending"
                  d={wirePath(byId[pending.from].x + NODE_W, byId[pending.from].y + PORT_Y, pending.x, pending.y)} />
              )}
            </svg>
            {nodes.map((n) => (
              <NodeBox key={n.id} node={n}
                selected={selected?.kind === "node" && selected.id === n.id}
                status={n.impl.kind === "builtin" ? online[n.impl.role] : undefined}
                warn={warnCount[n.id] ?? 0}
                fed={fed}
                onPointerDown={startMove(n)}
                onPortDown={startWire(n)}
                onSelect={() => setSelected({ kind: "node", id: n.id })} />
            ))}
          </div>
        </div>

        <aside className="dz-side">
          <Card title={selNode ? "Node" : selEdge ? "Wire" : "How to use"} icon={selNode ? NODE_TYPES[selNode.type]?.icon : selEdge ? "arrow" : "info"}>
            <Inspector node={selNode} edge={selEdge} nodes={nodes} edges={edges} stations={stations.data}
              onInputsChange={(inputs) => setInputs(selNode.id, inputs)}
              onChange={(patch) => {
                // Switching to a new type picks up its starting job and
                // implementation unless they were already changed.
                if (patch.type && selNode) {
                  const old = NODE_TYPES[selNode.type];
                  const t = NODE_TYPES[patch.type];
                  if (selNode.name === old.label) patch.name = t.label;
                  if (selNode.job === old.job) patch.job = t.job;
                  if (selNode.impl.kind === old.impl.kind && selNode.impl.kind !== "builtin") patch.impl = { ...t.impl };
                  if (selNode.impl.kind === "builtin" && t.impl.kind === "builtin") patch.impl = { ...t.impl };
                  // Inputs nobody has touched follow the type too; the
                  // ones still there keep their wires.
                  if (selNode.inputs.map((p) => p.name).join("\n") === old.inputs.join("\n")) {
                    updateNode(selNode.id, patch);
                    setInputs(selNode.id, t.inputs.map((name, i) => (selNode.inputs[i] ? { ...selNode.inputs[i], name } : { id: newId("in"), name })));
                    return;
                  }
                }
                updateNode(selNode.id, patch);
              }}
              onEdgeChange={(patch) => setLayout((l) => ({ ...l, edges: l.edges.map((e) => (e.id === selEdge.id ? { ...e, ...patch } : e)) }))}
              onDelete={removeSelected}
              onDuplicate={() => {
                const copy = {
                  ...selNode, id: newId(selNode.type), name: `${selNode.name} copy`, x: selNode.x + 2 * GRID, y: selNode.y + 2 * GRID,
                  impl: { ...selNode.impl }, inputs: makeInputs(selNode.inputs.map((p) => p.name)),
                };
                setLayout((l) => ({ ...l, nodes: [...l.nodes, copy] }));
                setSelected({ kind: "node", id: copy.id });
              }} />
          </Card>
          <Card title="Checks" icon="shield"
            subtitle={`${nodes.length} node${nodes.length === 1 ? "" : "s"}, ${edges.length} wire${edges.length === 1 ? "" : "s"}`}>
            {problems.length === 0 ? (
              <p className="muted small"><Badge status="valid">Looks good</Badge> Every node is wired and implemented.</p>
            ) : (
              <ul className="dz-problems">
                {problems.map((p, i) => (
                  <li key={i} className={p.tone === "neutral" ? "muted" : ""}>
                    <Icon name={p.tone === "neutral" ? "info" : "alert"} size={14} />
                    {p.node ? (
                      <button type="button" className="dz-link" onClick={() => setSelected({ kind: "node", id: p.node })}>{p.text}</button>
                    ) : p.text}
                  </li>
                ))}
              </ul>
            )}
            {blocking.length > 0 && <p className="muted small">{blocking.length} to fix before this could run.</p>}
          </Card>
        </aside>
      </div>
    </>
  );
}

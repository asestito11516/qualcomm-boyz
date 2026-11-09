// Edit a preset's YAML, or write a new one, with the validator's checks
// updating as you type. The server only saves a preset that passes every
// check, so presets/ never holds a broken file written from here.
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api } from "../api.js";
import { Badge, Callout, Card, Checks, ErrorBox, Icon, PageHeader, Spinner } from "../components.jsx";

const STARTER = `schema_version: 1
id: my_test
name: My test
description: What this test checks.

connections:
  pins:
    drive: D2
    sense: D3

limits:
  allowed_pins: [D2, D3]
  voltage: { min: 0.0, max: 3.3 }
  max_reruns: 2

steps:
  - id: drive_high
    action: gpio_write
    pin: drive
    value: high
  - id: read_high
    action: gpio_read
    pin: sense
    measure: sense_when_high
    expect: high

report: [sense_when_high]
`;

// The preset id written in the text, or null if there is none yet.
function idInText(text) {
  const match = text.match(/^id:\s*["']?([^\s"'#]+)/m);
  return match ? match[1] : null;
}

export default function PresetEditor() {
  const { id: editingId } = useParams();
  const [search] = useSearchParams();
  const navigate = useNavigate();
  const isNew = !editingId;
  const from = search.get("from");

  const [text, setText] = useState(null);
  const [original, setOriginal] = useState(null);
  const [existing, setExisting] = useState([]);
  const [result, setResult] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [saveError, setSaveError] = useState(null);
  const [saving, setSaving] = useState(false);

  // Load the text to start from: the preset being edited, a copy of
  // another preset, or the starter.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const all = await api.presets();
        if (cancelled) return;
        setExisting(all.map((p) => p.id));
        let start = STARTER;
        if (editingId) start = (await api.preset(editingId)).yaml;
        else if (from) {
          let copy = from + "_copy";
          for (let n = 2; all.some((p) => p.id === copy); n++) copy = `${from}_copy${n}`;
          start = (await api.preset(from)).yaml.replace(/^id:.*$/m, `id: ${copy}`);
        }
        if (!cancelled) {
          setText(start);
          setOriginal(editingId ? start : null);
        }
      } catch (e) {
        if (!cancelled) setLoadError(e);
      }
    })();
    return () => { cancelled = true; };
  }, [editingId, from]);

  // Re-check shortly after typing stops.
  useEffect(() => {
    if (text === null) return undefined;
    const timer = setTimeout(async () => {
      try {
        setResult(await api.checkPreset(text, editingId));
      } catch (e) {
        setResult({ valid: false, errors: [e.message], checks: [] });
      }
    }, 300);
    return () => clearTimeout(timer);
  }, [text, editingId]);

  const dirty = text !== null && text !== original;

  // Warn before leaving the page with unsaved changes.
  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (e) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const textarea = useRef(null);
  // Tab inserts two spaces rather than leaving the editor; YAML has no tabs.
  const onKeyDown = (e) => {
    if (e.key !== "Tab" || e.shiftKey) return;
    e.preventDefault();
    const el = e.currentTarget;
    const { selectionStart: start, selectionEnd: end } = el;
    const next = text.slice(0, start) + "  " + text.slice(end);
    setText(next);
    requestAnimationFrame(() => { el.selectionStart = el.selectionEnd = start + 2; });
  };

  const targetId = isNew ? idInText(text ?? "") : editingId;
  const clash = isNew && targetId && existing.includes(targetId);
  const canSave = result?.valid && !clash && dirty && !saving && targetId;

  const save = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      await api.savePreset(targetId, text);
      setOriginal(text);
      navigate(`/presets/${targetId}`);
    } catch (e) {
      setSaveError(e);
      if (e.body?.checks) setResult(e.body);
    } finally {
      setSaving(false);
    }
  };

  if (loadError) return <ErrorBox error={loadError} />;
  if (text === null) return <Spinner />;

  return (
    <>
      <PageHeader
        crumbs={<><Link to="/presets">Presets</Link> / {isNew ? "New preset" : editingId}</>}
        title={isNew ? "New preset" : `Edit ${editingId}`}
        subtitle="Checks update as you type. Saving unlocks once every check passes."
        actions={
          <>
            <button type="button" className="button"
              onClick={() => navigate(isNew ? "/presets" : `/presets/${editingId}`)}>
              Cancel
            </button>
            <button type="button" className="button primary" disabled={!canSave} onClick={save}>
              <Icon name="check" size={16} />{saving ? "Saving…" : "Save"}
            </button>
          </>
        }
      />

      <div className="editor-layout">
        <Card
          icon="edit"
          title="YAML"
          className="editor-card"
          actions={result && (
            // Kept beside the editor so the state is visible when the
            // checks are below it on a narrow screen.
            <Badge status={result.valid && !clash ? "valid" : "invalid"}>
              {result.valid && !clash ? "valid" : `${Math.max(result.errors.length, 1)} problem${result.errors.length > 1 ? "s" : ""}`}
            </Badge>
          )}
        >
          <p className="muted small">
            Saved as <code>presets/{targetId ?? "<id>"}.yaml</code>
            {isNew ? " — the file name comes from the id field." : "."}
            {" "}See docs/presets-and-runs.md for every field.
          </p>
          <textarea
            ref={textarea}
            className="code-editor"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
            spellCheck={false}
            aria-label="Preset YAML"
          />
        </Card>
        <Card icon="shield" title="Validity checks" className="checks-card">
          {clash && <Callout tone="bad">A preset with id <code>{targetId}</code> already exists. Choose another id.</Callout>}
          <ErrorBox error={saveError} />
          {!result ? (
            <Spinner label="Checking" />
          ) : (
            <>
              {result.valid ? (
                <Callout tone="good" title="Valid">{dirty ? "Ready to save." : "No unsaved changes."}</Callout>
              ) : (
                <Callout tone="bad" title="Not valid yet">Saving is disabled until every check passes.</Callout>
              )}
              {result.checks.length > 0 && <Checks checks={result.checks} />}
              {result.checks.length === 0 && result.errors.map((e, i) => <p key={i} className="problem">{e}</p>)}
            </>
          )}
        </Card>
      </div>
    </>
  );
}

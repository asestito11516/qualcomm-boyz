// One run's plain-language summary, from /api/runs/<file>/summary
// (src/teststation/summary.py). AI-written when Gemini is set up on the
// server, otherwise written from a template; it says which.
import { api } from "./api.js";
import { useApi } from "./useApi.js";

export function RunSummaryText({ file, compact = false }) {
  const summary = useApi(() => api.runSummary(file), { deps: [file] });
  const s = summary.data?.file === file ? summary.data : null;
  if (summary.error && !s) return <p className="muted small">Summary unavailable: {summary.error.message}</p>;
  if (!s) return <p className="muted small">Writing summary…</p>;
  const by = s.narrative_by === "ai" ? "AI-written summary" : "Summary";
  const fellBack = s.narrative_by === "template" && !["not_requested", "disabled_missing_key"].includes(s.llm?.llm_status);
  return (
    <div className={`run-summary${compact ? " compact" : ""}`}>
      <p>{s.narrative}</p>
      <p className="muted small">
        {by}{s.narrative_by === "ai" && " · check it against the details below"}
        {fellBack && ` · AI unavailable (${s.llm.llm_status}), template used`}
      </p>
    </div>
  );
}

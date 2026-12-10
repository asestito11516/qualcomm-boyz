// Talks to the Flask server (src/teststation/server.py). Every function
// returns the decoded JSON, or throws an ApiError carrying the server's
// message and, for refused saves, the full response body.

export class ApiError extends Error {
  constructor(message, status, body) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

async function call(method, url, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), url.includes("/summary") ? 60000 : 15000);
  const options = { method, headers: {}, signal: controller.signal };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  try {
    const response = await fetch(url, options);
    const text = await response.text();
    let data = null;
    try { data = JSON.parse(text); } catch { /* Preserve HTTP errors with non-JSON bodies. */ }
    if (!response.ok) {
      throw new ApiError(data?.error || `${response.status} ${response.statusText}`, response.status, data);
    }
    return data;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(controller.signal.aborted
      ? "The station request timed out. Check the cluster connection and try again."
      : "Cannot reach the test station server. Is \"teststation serve\" running?", 0);
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  presets: () => call("GET", "/api/presets"),
  preset: (id) => call("GET", `/api/presets/${encodeURIComponent(id)}`),
  checkPreset: (yaml, id) => call("POST", "/api/presets/check", id ? { yaml, id } : { yaml }),
  savePreset: (id, yaml) => call("PUT", `/api/presets/${encodeURIComponent(id)}`, { yaml }),

  runs: () => call("GET", "/api/runs"),
  // One run's timeline, measurement chart, raw logs and triage (story 7.2).
  runDetail: (file) => call("GET", `/api/runs/${encodeURIComponent(file)}/detail`),
  evaluateRun: (file) => call("POST", `/api/runs/${encodeURIComponent(file)}/evaluate`),
  evaluateAll: () => call("POST", "/api/runs/evaluate"),
  // An address, not a call: used as a link so the browser downloads the file.
  reportUrl: (file) => `/api/runs/${encodeURIComponent(file)}/report`,
  // One run's plain-language summary, AI-written when Gemini is set up.
  runSummary: (file) => call("GET", `/api/runs/${encodeURIComponent(file)}/summary`),

  // Plain-language summary across every run, for a lead (summary.py).
  summary: () => call("GET", "/api/summary"),
  // An address, not a call: used as a link so the browser downloads it.
  summaryMarkdownUrl: () => "/api/summary/markdown",

  stations: () => call("GET", "/api/stations"),

  // The cluster designer's layout and the cluster.json it saves into.
  designer: () => call("GET", "/api/designer"),
  saveDesigner: (layout, version) => call("PUT", "/api/designer", { layout, version }),

  health: (fault) =>
    call("GET", "/api/health" + (fault && fault !== "none" ? `?simulated_fault=${encodeURIComponent(fault)}` : "")),

  dashboard: (n) => call("GET", `/api/dashboard?n=${encodeURIComponent(n)}`),

  communicationPipeline: (runId) =>
    call("GET", `/api/communication/pipeline/${encodeURIComponent(runId)}`),
  distributed: () => call("GET", "/api/communication/distributed"),
  assignRole: (role, nodeId) => call("POST", "/api/communication/distributed/roles", { role, node_id: nodeId }),
  testFailover: (nodeId) => call("POST", "/api/communication/distributed/failover", { node_id: nodeId }),
  communicationStations: (coordinator) =>
    call("GET", `/api/communication/stations?coordinator=${encodeURIComponent(coordinator)}`),
  communicationBatch: (coordinator, scenario) =>
    call("POST", "/api/communication/batches", { coordinator, scenario }),
  communicationRun: (coordinator, runId) =>
    call("GET", `/api/communication/runs/${encodeURIComponent(runId)}?coordinator=${encodeURIComponent(coordinator)}`),
  communicationRejection: (coordinator) =>
    call("POST", "/api/communication/rejection-check", { coordinator }),

  cluster: () => call("GET", "/api/cluster"),
  actions: () => call("GET", "/api/cluster/actions"),
  classifierSuite: () => call("GET", "/api/cluster/classifier-suite"),
  runClassifierSuite: (cases) => call("POST", "/api/cluster/classifier-suite", { cases }),
  recordClassifierBaseline: () => call("POST", "/api/cluster/classifier-suite/baseline", {}),
  // Approve a tier 3 action. request_sha256 binds the approval to the
  // exact request shown on the dashboard.
  approve: (messageId, requestSha256) =>
    call("POST", `/api/cluster/approvals/${encodeURIComponent(messageId)}`, { request_sha256: requestSha256 }),
  nodeResults: (role) => call("GET", `/api/cluster/${encodeURIComponent(role)}/results`),
  submit: (action, args, runId, fault, stationFault) =>
    call("POST", "/api/cluster/submit", {
      action,
      arguments: args,
      ...(runId ? { run_id: runId } : {}),
      ...(fault && fault !== "none" ? { simulated_fault: fault } : {}),
      ...(stationFault && stationFault !== "none" ? { simulated_station_fault: stationFault } : {}),
    }),

  // The audit log (SCRUM-31), optionally only one run's and/or one
  // approver's entries. Empty filters are left out of the address.
  audit: (run, approver) => call("GET", `/api/audit${auditQuery(run, approver)}`),
  // An address, not a call: used as a link so the browser downloads the CSV.
  auditCsvUrl: (run, approver) => `/api/audit/export${auditQuery(run, approver)}`,

  // Long-duration runs (SCRUM-46): every node's runs, with their trends.
  longruns: () => call("GET", "/api/longrun"),
};

// "?run=...&approver=..." with only the filters that are set, or "".
function auditQuery(run, approver) {
  const params = new URLSearchParams();
  if (run) params.set("run", run);
  if (approver) params.set("approver", approver);
  const text = params.toString();
  return text ? `?${text}` : "";
}

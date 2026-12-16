"""The station status dashboard: what's running, what failed, and what
needs the operator (story 7.1).

Everything here is worked out from data the rest of the package already
has, so nothing new is stored:

    nodes      which of the four nodes answer
    health     the station health check (cluster/health.py)
    runs       where each run sent to the cluster has got to, found by
               following its messages from node to node
    verdicts   the last N results, from finished cluster runs and from
               run files
    attention  what the operator has to act on: approvals, an unhealthy
               station, runs stopped by an error

server.py fetches the data from the nodes and files; this file only
puts it together, so it can be tested without a cluster.
"""

from datetime import datetime, timezone

from .cluster.classifier import TAGS
from .cluster.contract import ROLES, next_message_id
from .cluster.health import STATION_TAG, problems
from .cluster.retry import eligible

# Where a run is, in words an operator needs no training to read. The
# state names follow run_state/states.json where one fits.
STATE_LABEL = {
    "run": "Running",
    "evaluate": "Measuring",
    "triage": "Classifying",
    "retry": "Retrying",
    "report": "Writing report",
    "await_approval": "Waiting for your approval",
    "done": "Done",
    "failed": "Failed",
    "blocked": "Blocked: station unhealthy",
    "error": "Stopped by an error",
}

# The state a run is in while each role has it.
_ROLE_STATE = {"executor": "run", "monitor": "evaluate", "triage": "triage", "reasoner_reporter": "report"}

# Where an operator approves a tier 3 action, as shown on the Cluster page.
APPROVE_DB = "data/nodes/executor.sqlite3"

DEFAULT_VERDICTS = 10


#####################################################
# Works out the id of the message each role gets for one run.
#
# A node names the message it passes on uuid5(its own message id + ":" +
# its role), so the chain can be followed without asking the nodes.
#
# In:  message_id - the executor's message id for the run
# Out: dict of role -> message id, in pipeline order
#
#####################################################
def message_chain(message_id):
    chain = {}
    for role in ROLES:
        chain[role] = message_id
        message_id = next_message_id(message_id, role)
    return chain


#####################################################
# Reads an ISO 8601 time for sorting; anything else sorts first.
#
# In:  text - e.g. "2026-11-03T10:00:00Z", or None
# Out: a timezone-aware datetime
#
#####################################################
def _when(text):
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


#####################################################
# Follows every run sent to the cluster through the four nodes.
#
# In:  results - dict of role -> that node's /results list, or None when
#                the node did not answer
# Out: one dict per run, newest first, shaped {"run_id", "message_id",
#      "received_at", "action", "state", "label", "role", "detail",
#      "verdict"}; role is the node that has the run now (None when
#      finished), verdict is set once the report is written
#
#####################################################
def follow_runs(results):
    rows = {role: {row["message_id"]: row for row in (results.get(role) or [])} for role in ROLES}
    executor_rows = rows["executor"].values()
    latest_retry = {row["retry_of"]: row for row in executor_rows if row.get("retry_of")}
    runs = []
    for first in executor_rows:
        if "retry_of" in first:
            continue
        run = {"run_id": first.get("run_id"), "message_id": first["message_id"],
               "received_at": first.get("received_at"), "action": first.get("action"),
               "role": None, "detail": "", "verdict": None}
        chain = message_chain(first["message_id"])
        retry = latest_retry.get(first["message_id"])
        if retry:
            report_id = chain["reasoner_reporter"]
            chain = message_chain(retry["message_id"])
            chain["reasoner_reporter"] = report_id
            if ((retry.get("payload") or {}).get("retry") or {}).get("escalated"):
                del chain["monitor"], chain["triage"]
        steps = list(chain)
        triage_row = rows["triage"].get(chain.get("triage"), {})
        triage_payload = triage_row.get("payload") or {}
        retry_info = triage_payload.get("retry")
        retrying = retry is not None or (
            isinstance(retry_info, dict) and "root_message_id" in retry_info
            and eligible(triage_payload.get("triage"))
        )
        for index, (role, message_id) in enumerate(chain.items()):
            row = rows[role].get(message_id)
            later = steps[index + 1:]
            if row is None and results.get(role) is None and any(chain[r] in rows[r] for r in later):
                # This node is offline now, but the run already got past it.
                continue
            if row is None:
                # Not delivered yet: on its way, or the node is down.
                run["state"], run["role"] = "retry" if retrying else _ROLE_STATE[role], role
                run["detail"] = (f"the {role} is offline; the run continues when it is back"
                                 if results.get(role) is None else f"on its way to the {role}")
                break
            if row["state"] == "done":
                continue
            run["role"] = role
            if row["state"] == "pending":
                run["state"] = "retry" if retrying else _ROLE_STATE[role]
            elif row["state"] == "awaiting_approval":
                run["state"] = "await_approval"
                run["detail"] = f"tier 3 action {first.get('action')} needs an operator approval"
                # Exactly what is being approved, for the approval card.
                run["approval"] = {"message_id": row["message_id"], "request": row.get("request"),
                                   "request_sha256": row.get("request_sha256")}
            elif row["state"] == "blocked":
                run["state"], run["detail"] = "blocked", row.get("error") or ""
            else:
                run["state"], run["detail"] = "error", f"at the {role}: {row.get('error')}"
            break
        else:
            report = (row.get("payload") or {})
            triage = report.get("triage") or {}
            run["verdict"] = {
                "result": "passed" if triage.get("result") == "pass" else "failed",
                "classification": triage.get("classification"),
                "tag": triage.get("tag") or TAGS.get(triage.get("classification")),
                "summary": (report.get("report") or {}).get("summary", ""),
            }
            run["state"] = "done" if run["verdict"]["result"] == "passed" else "failed"
            if (report.get("report") or {}).get("retry_escalated"):
                run["escalated"] = True
        run["label"] = STATE_LABEL[run["state"]]
        if run["state"] == "error":
            run["label"] = f"Stopped by an error at the {run['role']}"
        runs.append(run)
    runs.sort(key=lambda r: _when(r["received_at"]), reverse=True)
    return runs


#####################################################
# The last N verdicts, from finished cluster runs and from run files.
#
# In:  runs      - from follow_runs
#      run_files - the runs page data (server._runs_payload)
#      n         - how many to keep
# Out: a list of dicts shaped {"source", "name", "time", "result", "tag",
#      "detail", "link"}, newest first; result is "passed", "failed", or
#      "blocked" for a cluster run the health check stopped
#
#####################################################
def recent_verdicts(runs, run_files, n=DEFAULT_VERDICTS):
    verdicts = []
    for run in runs:
        if run["verdict"]:
            verdicts.append({
                "source": "cluster", "name": run["run_id"], "time": run["received_at"],
                "result": run["verdict"]["result"], "tag": run["verdict"]["tag"],
                "detail": run["verdict"]["summary"], "link": "/cluster",
            })
        elif run["state"] == "blocked":
            # Never ran, but the operator should still see it was stopped.
            verdicts.append({
                "source": "cluster", "name": run["run_id"], "time": run["received_at"],
                "result": "blocked", "tag": STATION_TAG,
                "detail": "Blocked before it started: the station failed its health check.", "link": "/cluster",
            })
    for entry in run_files:
        if not entry["valid"]:
            continue
        verdict, run = entry["verdict"], entry["run"]
        failed = [s["step"] for s in verdict["steps"] if s["status"] in ("failed", "missing")]
        verdicts.append({
            "source": "run file", "name": entry["file"].removesuffix(".yaml"),
            "time": run.get("started_at") or verdict.get("evaluated_at"),
            "result": verdict["result"], "tag": verdict.get("tag"),
            "detail": f"{entry['preset_name']}" + (f": {', '.join(failed)} failed" if failed else ""),
            "link": f"/runs/{entry['file']}/detail",
        })
    verdicts.sort(key=lambda v: _when(v["time"]), reverse=True)
    return verdicts[:n]


#####################################################
# Puts the dashboard together.
#
# In:  nodes     - list of {"role", "url", "online"}, as /api/cluster
#      results   - dict of role -> /results list, or None if offline
#      health    - a check_station result
#      run_files - the runs page data (server._runs_payload)
#      n         - how many verdicts to show
# Out: a dict with summary, nodes, health, current (runs still going),
#      latest (the newest run, whatever its state), verdicts, approvals
#      and attention
#
#####################################################
def build_dashboard(nodes, results, health, run_files, n=DEFAULT_VERDICTS):
    runs = follow_runs(results)
    current = [r for r in runs if r["state"] not in ("done", "failed", "blocked", "error")]
    approvals = [r for r in runs if r["state"] == "await_approval"]
    verdicts = recent_verdicts(runs, run_files, n)

    attention = []
    for run in approvals:
        attention.append({
            "kind": "approval", "tone": "warn", "run_id": run["run_id"], "requested": run["action"],
            "text": f"Run {run['run_id']} is waiting for your approval to {run['action']}.",
            "action": "Approve here, or from a shell on the executor's machine:",
            "command": f"teststation approve {APPROVE_DB} {run['approval']['message_id']}",
            "message_id": run["approval"]["message_id"],
            "request": run["approval"]["request"],
            "request_sha256": run["approval"]["request_sha256"],
        })
    if not health["healthy"]:
        attention.append({
            "kind": "station", "tone": "bad",
            "text": f"The station failed its health check, so new runs are blocked ({STATION_TAG}).",
            "action": "Fix these, then check again: " + "; ".join(problems(health)) + ".",
        })
    for run in runs:
        if run.get("escalated"):
            attention.append({
                "kind": "retry_escalated", "tone": "warn", "run_id": run["run_id"],
                "text": f"Run {run['run_id']}. {run['verdict']['summary']}",
                "action": "Open the Cluster page to review the run evidence and retry audit.",
            })
        elif run["state"] == "error":
            attention.append({
                "kind": "error", "tone": "bad",
                "text": f"Run {run['run_id']} stopped with an error {run['detail']}.",
                "action": "Open the Cluster page for the full message.",
            })

    return {
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "summary": {
            "nodes_online": sum(1 for node in nodes if node["online"]),
            "nodes_total": len(nodes),
            "healthy": health["healthy"],
            "running": len(current),
            "pending_approvals": len(approvals),
            "failed_recent": sum(1 for v in verdicts if v["result"] != "passed"),
            "needs_you": len(attention),
        },
        "nodes": nodes,
        "health": {**health, "problems": problems(health)},
        "current": current,
        "latest": runs[0] if runs else None,
        "verdicts": verdicts,
        "approvals": approvals,
        "attention": attention,
    }

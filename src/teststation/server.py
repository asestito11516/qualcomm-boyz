"""Web server for the test station: a JSON API plus the React app.

The React app (frontend/) is built into web/ inside this package, and this
server hands it to the browser. Everything the app shows comes from the
/api addresses:

    GET  /api/presets                 every preset and its validity checks
    GET  /api/presets/<id>            one preset, with its YAML text
    POST /api/presets/check           check YAML text without saving it
    PUT  /api/presets/<id>            save a preset; refused unless valid
    GET  /api/runs                    every run and its verdict
    POST /api/runs/evaluate           store the verdict in every run file
    POST /api/runs/<file>/evaluate    store the verdict in one run file
    GET  /api/runs/<file>/report      download one run's failure report (Markdown)
    GET  /api/runs/<file>/summary     one run's plain-language summary (?ai=0 skips AI)
    GET  /api/summary?ai=1            plain-language summary across every run (summary.py)
    GET  /api/summary/markdown        the same summary as a Markdown download
    GET  /api/runs/<file>/detail      one run's timeline, measurement chart,
                                      raw logs and triage with citations
    GET  /api/stations                every station's safety limits
    GET  /api/designer                the cluster designer's saved layout and
                                      the cluster.json it maps onto
    PUT  /api/designer                save a layout: designer.json, plus the
                                      role addresses and station limits in
                                      cluster.json; refused unless valid
    GET  /api/health                  run the station health check now
    GET  /api/dashboard?n=10          station status: nodes, health, runs in
                                      progress, last n verdicts, approvals
    GET  /api/cluster                 each node's address and health
    GET  /api/cluster/actions         the action policy and the simulated faults
    GET  /api/cluster/<role>/results  one node's processed messages
    POST /api/cluster/submit          send a new run to the executor
    POST /api/cluster/approvals/<id>  approve a tier 3 action from the dashboard
    GET  /api/cluster/classifier-suite       latest scoring report and baseline
    POST /api/cluster/classifier-suite       evaluate labeled classifier cases
    POST /api/cluster/classifier-suite/baseline  record the latest report as baseline
    GET  /api/audit                   every node's audit log, merged by time
    GET  /api/audit/export            the same audit log as a CSV download
    GET  /api/longrun                 every node's long-duration runs and trends

Both audit addresses take optional ?run=RUN_ID&approver=NAME filters and
only read the log; nothing in the browser can add to or change it.

Tier 3 actions are approved either with "teststation approve" in a local
shell, or with the dashboard's Approve button. The server passes a dashboard
approval on to the executor, which records it (cluster/approve.py), or
refuses if dashboard approval is turned off there. There is no login, so
anyone who can reach the server can approve: it is meant for a trusted lab
network, not for the public internet.
"""

import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from importlib.resources import files
from pathlib import Path

import yaml
from flask import Flask, Response, abort, current_app, has_app_context, jsonify, request, send_from_directory

from .audit import to_csv
from .cluster.contract import ROLES, envelope
from .cluster.protocol import MeshRoleEndpoints, cluster_endpoints, station_request
from .cluster.health import STATION_TAG, check_station, explain, problems
from .cluster.roles import SIMULATED_SAMPLES, SIMULATED_STATION_FAULTS
from .dashboard import DEFAULT_VERDICTS, build_dashboard
from .designer import LayoutError, load_state, save_layout, version
from .cluster.evaluation import run_suite
from .loader import _inspect, _summarise, scan_presets
from .report import build_report
from .rundetail import build_detail
from .runs import RunError, judge_run, load_run, record_verdict, scan_runs
from .safety import LimitsConfigError, load_limits
from .summary import build_run_summary, build_summary, to_markdown

# Preset ids double as file names, so only these characters are accepted
# from the browser. This also stops a request reaching a file outside the
# presets folder.
_ID = re.compile(r"^[a-z][a-z0-9_]*$")

# How long to wait for a node before calling it offline.
_NODE_TIMEOUT_S = 1.0

# Where the built React app lives inside the package.
_WEB = files("teststation").joinpath("web")


#####################################################
# Builds the data the presets page needs.
#
# In:  presets_dir - the folder of preset files
# Out: a list with one dict per file, shaped
#      {"id", "file", "valid", "errors", "checks", "preset"}
#
#####################################################
def _presets_payload(presets_dir):
    # Re-read on every request so edits to preset files show up on refresh.
    return [
        {
            "id": path.stem,
            "file": path.name,
            "valid": preset is not None,
            # Empty for a valid file.
            "errors": problems,
            # One entry per validity check, saying whether it passed, failed
            # or could not be run. The checking itself is all in loader.py.
            "checks": checks,
            # by_alias=True writes "register" (the YAML label) rather than
            # "reg" (the Python attribute).
            "preset": preset.model_dump(by_alias=True) if preset else None,
        }
        for path, preset, problems, checks in scan_presets(presets_dir)
    ]


#####################################################
# Checks preset YAML text as if it were saved under a given id.
#
# The loader works on files (the id must match the file name), so the
# text is written to a temporary folder first.
#
# In:  text      - the YAML text
#      preset_id - the id it will be saved as; None takes it from the
#                  text's own "id" field
# Out: a dict shaped {"valid", "errors", "checks", "preset"}
#
#####################################################
def _check_text(text, preset_id=None):
    if preset_id is None:
        try:
            data = yaml.safe_load(text)
            preset_id = data.get("id") if isinstance(data, dict) else None
        except yaml.YAMLError:
            preset_id = None
        if not isinstance(preset_id, str) or not _ID.match(preset_id):
            preset_id = "untitled"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"{preset_id}.yaml"
        path.write_text(text, encoding="utf-8")
        preset, failures, not_run = _inspect(path)
    return {
        "valid": preset is not None,
        "errors": [message.replace(str(path), f"{preset_id}.yaml") for _, message in failures],
        "checks": _summarise(failures, not_run),
        "preset": preset.model_dump(by_alias=True) if preset else None,
    }


#####################################################
# Reduces a verdict to what decides it, so two verdicts can be compared
# without their evaluated_at times getting in the way.
#
# In:  verdict - a verdict dict, as stored in a run file
# Out: a tuple of the result and each step's (id, status)
#
#####################################################
def _outcome(verdict):
    steps = verdict.get("steps") or []
    return verdict.get("result"), [(s.get("step"), s.get("status")) for s in steps]


#####################################################
# Builds the run data the runs page needs.
#
# A run that has been through "teststation evaluate" is shown with the
# verdict stored in its file. One that has not is judged now, and marked
# as not stored. A stored verdict that no longer matches the preset
# (because the preset was edited after the run was evaluated) is marked
# stale.
#
# In:  runs_dir    - the folder of run files
#      presets_dir - the folder of preset files
# Out: a list with one dict per file, shaped {"file", "valid", "errors",
#      "run", "preset_name", "verdict", "stored", "stale"}
#
#####################################################
def _runs_payload(runs_dir, presets_dir):
    payload = []
    for path, run, preset, problems in scan_runs(runs_dir, presets_dir):
        entry = {
            "file": path.name,
            "valid": run is not None,
            "errors": problems,
            "run": None,
            "preset_name": None,
            "verdict": None,
            "stored": False,
            "stale": False,
        }
        if run is not None:
            # mode="json" turns the times into ISO 8601 text.
            entry["run"] = run.model_dump(mode="json", include={"preset", "station", "started_at", "health"})
            entry["preset_name"] = preset.name
            current = judge_run(run, preset)
            entry["stored"] = run.verdict is not None
            entry["verdict"] = run.verdict if entry["stored"] else current
            entry["stale"] = entry["stored"] and _outcome(run.verdict) != _outcome(current)
        payload.append(entry)
    return payload


#####################################################
# Loads every station limits file.
#
# In:  stations_dir - the folder of station_N.json files
# Out: a list with one dict per file, shaped {"file", "valid", "error",
#      "limits"}; a broken file is listed with its error, not skipped
#
#####################################################
def _stations_payload(stations_dir):
    payload = []
    for path in sorted(Path(stations_dir).glob("*.json")):
        try:
            limits = load_limits(path)
        except LimitsConfigError as e:
            payload.append({"file": path.name, "valid": False, "error": str(e), "limits": None})
            continue
        payload.append({
            "file": path.name,
            "valid": True,
            "error": None,
            "limits": {
                "station_id": limits.station_id,
                "max_voltage_v": limits.max_voltage_v,
                "max_current_a": limits.max_current_a,
                "allowed_pins": list(limits.allowed_pins),
                "temperature_ceiling_c": limits.temperature_ceiling_c,
                "max_retries": limits.max_retries,
            },
        })
    return payload


#####################################################
# Sends one request to a node and returns its JSON answer.
#
# In:  endpoints - ordered base URLs for one role
#      path    - the HTTP path, e.g. /health
#      message - a dict to POST, or None for a GET
# Out: the responding URL and decoded JSON; raises OSError if the node cannot be reached
#      and ValueError if it refuses the request
#
#####################################################
def _node_request(endpoints, path, message=None):
    try:
        if message is None and isinstance(endpoints, MeshRoleEndpoints) and has_app_context():
            observed = current_app.extensions.get("mesh_observations")
            if observed and path in ("/health", "/results", "/longrun"):
                return observed.request(endpoints, path)
        return station_request(endpoints, path, message,
                               timeout=5 if isinstance(endpoints, MeshRoleEndpoints) else _NODE_TIMEOUT_S)
    except urllib.error.HTTPError as e:
        # The node answered but refused, e.g. a malformed message (400).
        try:
            with e:
                reason = json.load(e).get("error", str(e))
        except ValueError:
            reason = str(e)
        raise ValueError(reason) from None


#####################################################
# Collects the audit log (SCRUM-31) from every node and merges it into
# one timeline. Each node keeps its own log in its own database, so the
# server asks each one over HTTP, the same way it reads /results.
#
# In:  peers    - {role: ordered base URLs} of every node in cluster.json
#      run_id   - only this run's entries (None or "" means every run)
#      approver - only entries this person approved (None or "" means all)
# Out: (entries, unreachable): the entries, oldest first, as dicts with
#      the keys in teststation.audit.COLUMNS, and the roles that could
#      not be asked (offline nodes), so the page can say the log may be
#      incomplete
#
#####################################################
def _audit_entries(peers, run_id=None, approver=None):
    if has_app_context():
        observed = current_app.extensions.get("mesh_observations")
        if observed:
            try:
                return observed.audit(run_id, approver), []
            except (OSError, ValueError):
                return [], list(peers)
    # Empty filters are left out, so the node returns everything.
    query = urllib.parse.urlencode({k: v for k, v in (("run", run_id), ("approver", approver)) if v})
    entries, unreachable = [], []
    for role, endpoints in peers.items():
        try:
            _, rows = _node_request(endpoints, "/audit" + ("?" + query if query else ""))
            entries.extend(rows)
        except (OSError, ValueError):
            unreachable.append(role)
    # The timestamps share one fixed UTC format, so sorting the text sorts
    # by time.
    entries.sort(key=lambda entry: entry["ts"])
    return entries, unreachable


#####################################################
# Collects the long runs (SCRUM-46) from every node. Each node keeps its
# own long runs in its own database, so the server asks each one over
# HTTP, the same way it reads the audit log.
#
# In:  peers - {role: ordered base URLs} of every node in cluster.json
# Out: (runs, unreachable): every node's long runs, each with a "node"
#      key naming the role that holds it, and the roles that could not
#      be asked (offline nodes)
#
#####################################################
def _longruns(peers):
    runs, unreachable = [], []
    for role, endpoints in peers.items():
        try:
            _, rows = _node_request(endpoints, "/longrun")
            runs += [{**run, "node": role} for run in rows]
        except (OSError, ValueError):
            unreachable.append(role)
    return runs, unreachable


#####################################################
# Creates the Flask app for one set of folders.
#
# In:  presets_dir - the folder of preset files
#      runs_dir    - the folder of run files
#      config_dir  - the folder holding cluster.json and stations/
# Out: the Flask app, ready for app.run() or app.test_client()
#
#####################################################
def create_app(presets_dir="presets", runs_dir="runs", config_dir="config", mesh_members=None,
               mesh_controller=None, mesh_labels=None):
    presets_dir, runs_dir, config_dir = Path(presets_dir), Path(runs_dir), Path(config_dir)
    app = Flask(__name__, static_folder=None)
    from .communication_web import communication
    app.config["COMMUNICATION_CLUSTER_CONFIG"] = config_dir / "cluster.json"
    app.config["MESH_MEMBERS"] = mesh_members
    if mesh_members:
        from .cluster.console import ClusterConsole
        from .cluster.observations import MeshObservations
        app.extensions["cluster_console"] = ClusterConsole(mesh_members, mesh_controller, mesh_labels)
        app.extensions["mesh_observations"] = MeshObservations(mesh_members, app.extensions["cluster_console"])
    app.register_blueprint(communication)
    suite_path = config_dir.parent / "data" / "classifier-suite.json"
    suite_lock = threading.Lock()

    def suite_state():
        if not suite_path.exists():
            return {"latest": None, "baseline": None}
        return json.loads(suite_path.read_text(encoding="utf-8"))

    def save_suite_state(state):
        suite_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=suite_path.parent,
                                             delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(state, stream, allow_nan=False, indent=2)
                stream.write("\n")
            os.replace(temporary, suite_path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def peers():
        if mesh_members:
            return cluster_endpoints({"mesh": mesh_members})
        # Re-read so an edited cluster.json is picked up without a restart.
        path = config_dir / "cluster.json"
        if not path.is_file():
            return {}
        config = json.loads(path.read_text())
        return cluster_endpoints(config)

    @app.route("/_mesh/<path:path>", methods=["GET", "POST"])
    def mesh_gateway(path):
        if not mesh_members or not (path in ("health", "stations", "messages", "batches", "cluster")
                                    or path.startswith("runs/")):
            abort(404)
        from .cluster.mesh import mesh_request
        try:
            if path == "health":
                mesh_request(mesh_members, "/cluster", timeout=4)
                return jsonify(status="ready", version=1)
            return jsonify(mesh_request(mesh_members, "/" + path,
                           request.get_json() if request.method == "POST" else None, timeout=5))
        except urllib.error.HTTPError as exc:
            with exc:
                return Response(exc.read(4096), status=exc.code, mimetype="application/json")
        except (OSError, ValueError) as exc:
            return jsonify(error=str(exc)), 503

    def station_fault(value):
        # Simulation only: a station fault for the nodes' self-tests.
        if value in (None, ""):
            return "none"
        if value not in SIMULATED_STATION_FAULTS:
            abort(400, description=f"simulated_station_fault must be one of {list(SIMULATED_STATION_FAULTS)}")
        return value

    def run_path(name):
        # Only names that are already in the runs folder; nothing else on
        # disk can be reached through this address.
        path = runs_dir / name
        if not name.endswith(".yaml") or path.name != name or not path.is_file():
            abort(404, description=f"no run file {name}")
        return path

    @app.after_request
    def no_cache(response):
        # A refresh always shows the current files.
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(422)
    @app.errorhandler(502)
    def json_error(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": error.description}), error.code
        return error

    # Presets ---------------------------------------------------------

    @app.get("/api/presets")
    def presets():
        return jsonify(_presets_payload(presets_dir))

    @app.get("/api/presets/<preset_id>")
    def preset(preset_id):
        path = presets_dir / f"{preset_id}.yaml"
        if not _ID.match(preset_id) or not path.is_file():
            abort(404, description=f"no preset {preset_id}")
        text = path.read_text(encoding="utf-8")
        return jsonify({"id": preset_id, "file": path.name, "yaml": text, **_check_text(text, preset_id)})

    @app.post("/api/presets/check")
    def check():
        body = request.get_json(silent=True) or {}
        if not isinstance(body.get("yaml"), str):
            abort(400, description="send {\"yaml\": \"...\"}")
        preset_id = body.get("id")
        if preset_id is not None and (not isinstance(preset_id, str) or not _ID.match(preset_id)):
            abort(400, description="id must be lowercase letters, digits and underscores")
        return jsonify(_check_text(body["yaml"], preset_id))

    @app.put("/api/presets/<preset_id>")
    def save_preset(preset_id):
        if not _ID.match(preset_id):
            abort(400, description="id must be lowercase letters, digits and underscores")
        body = request.get_json(silent=True) or {}
        text = body.get("yaml")
        if not isinstance(text, str):
            abort(400, description="send {\"yaml\": \"...\"}")
        result = _check_text(text, preset_id)
        if not result["valid"]:
            # Only valid presets reach the presets folder.
            return jsonify({"error": "preset is not valid", **result}), 422
        presets_dir.mkdir(parents=True, exist_ok=True)
        path = presets_dir / f"{preset_id}.yaml"
        created = not path.exists()
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
        return jsonify({"id": preset_id, "file": path.name, "created": created, **result}), 201 if created else 200

    # Runs ------------------------------------------------------------

    @app.get("/api/runs")
    def runs():
        return jsonify(_runs_payload(runs_dir, presets_dir))

    @app.post("/api/runs/<name>/evaluate")
    def evaluate_run(name):
        path = run_path(name)
        try:
            record_verdict(path, presets_dir)
        except RunError as e:
            return jsonify({"error": "run could not be evaluated", "problems": e.problems}), 422
        return jsonify(next(e for e in _runs_payload(runs_dir, presets_dir) if e["file"] == name))

    @app.get("/api/runs/<name>/report")
    def run_report(name):
        path = run_path(name)
        try:
            # load_run gives (run, preset); "*" passes them as the last two
            # arguments. as_posix() writes the path with "/" on Windows too.
            text = build_report(path.as_posix(), *load_run(path, presets_dir))
        except RunError as e:
            return jsonify({"error": "run could not be loaded", "problems": e.problems}), 422
        # "attachment" makes the browser save the file instead of showing it.
        return Response(text, mimetype="text/markdown", headers={
            "Content-Disposition": f'attachment; filename="{path.stem}_report.md"',
        })

    # One run's summary is only rebuilt when its run file or preset file
    # changes, so revisiting a run does not call the AI again.
    run_summaries = {}
    run_summaries_lock = threading.Lock()

    @app.get("/api/runs/<name>/summary")
    def run_summary(name):
        path = run_path(name)
        use_ai = request.args.get("ai", "1") != "0"
        try:
            run, preset = load_run(path, presets_dir)
        except RunError as e:
            return jsonify({"error": "run could not be loaded", "problems": e.problems}), 422
        preset_file = presets_dir / f"{run.preset}.yaml"
        stamp = (path.stat().st_mtime_ns, preset_file.stat().st_mtime_ns if preset_file.exists() else 0)
        with run_summaries_lock:
            cached = run_summaries.get((name, use_ai))
        if cached and cached[0] == stamp:
            return jsonify(cached[1])
        result = build_run_summary(name, run, preset, use_ai=use_ai)
        # A failed AI call is not kept, so the next visit tries again.
        if not use_ai or result["narrative_by"] == "ai" or result["llm"]["llm_status"] == "disabled_missing_key":
            with run_summaries_lock:
                run_summaries[(name, use_ai)] = (stamp, result)
        return jsonify(result)
    @app.get("/api/runs/<name>/detail")
    def run_detail(name):
        path = run_path(name)
        try:
            # load_run gives (run, preset); "*" passes them as the last two
            # arguments.
            return jsonify(build_detail(name, *load_run(path, presets_dir)))
        except RunError as e:
            return jsonify({"error": "run could not be loaded", "problems": e.problems}), 422

    @app.post("/api/runs/evaluate")
    def evaluate_all():
        results = []
        for path in sorted(runs_dir.glob("*.yaml")):
            try:
                verdict = record_verdict(path, presets_dir)
            except RunError as e:
                results.append({"file": path.name, "result": None, "problems": e.problems})
            else:
                results.append({"file": path.name, "result": verdict["result"], "problems": []})
        return jsonify(results)

    # Lead summary ----------------------------------------------------

    # ?ai=0 skips Gemini even when it is configured.
    def lead_summary():
        return build_summary(runs_dir, presets_dir, use_ai=request.args.get("ai", "1") != "0")

    @app.get("/api/summary")
    def summary():
        return jsonify(lead_summary())

    @app.get("/api/summary/markdown")
    def summary_markdown():
        # Links point back at this server, so they work from an email.
        text = to_markdown(lead_summary(), link_base=request.host_url)
        return Response(text, mimetype="text/markdown", headers={
            "Content-Disposition": 'attachment; filename="test_summary.md"',
        })

    # Stations --------------------------------------------------------

    @app.get("/api/stations")
    def stations():
        return jsonify(_stations_payload(config_dir / "stations"))

    # Cluster designer (SCRUM-53) --------------------------------------

    designer_lock = threading.Lock()

    @app.get("/api/designer")
    def designer():
        try:
            return jsonify(load_state(config_dir))
        except ValueError as e:
            abort(422, description=f"the saved configuration is not valid JSON: {e}")

    @app.put("/api/designer")
    def save_designer():
        if request.content_length is not None and request.content_length > 1_000_000:
            abort(400, description="layout must be smaller than 1 MB")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400, description="send {\"layout\": {...}, \"version\": \"...\"}")
        with designer_lock:
            # Saving over a newer copy (another tab, or a hand edit of
            # cluster.json) would lose it, so the page must start from the
            # version it was given.
            if body.get("version") != version(config_dir):
                return jsonify({"error": "the station configuration changed since this page loaded it; "
                                         "reload to see the new version", "problems": []}), 409
            try:
                return jsonify(save_layout(config_dir, body.get("layout")))
            except LayoutError as e:
                return jsonify({"error": "the layout cannot be saved to the station configuration",
                                "problems": e.problems}), 422

    # Station health --------------------------------------------------

    @app.get("/api/health")
    def health():
        observed = app.extensions.get("mesh_observations")
        result = check_station(peers(), station_fault(request.args.get("simulated_fault")), _NODE_TIMEOUT_S,
                               requester=observed.request if observed else None)
        return jsonify({**result, "problems": problems(result)})

    # Dashboard -------------------------------------------------------

    @app.get("/api/dashboard")
    def dashboard():
        try:
            n = int(request.args.get("n", DEFAULT_VERDICTS))
        except ValueError:
            abort(400, description="n must be a whole number")
        n = max(1, min(n, 50))
        nodes = peers()
        observed = app.extensions.get("mesh_observations")

        def results(endpoints):
            try:
                if observed:
                    return observed.request(endpoints, "/results")
                return _node_request(endpoints, "/results")
            except (OSError, ValueError):
                return endpoints[0], None

        # In parallel, so one slow node costs one timeout, not five.
        with ThreadPoolExecutor(max_workers=len(nodes) + 1) as pool:
            health = pool.submit(check_station, nodes, "none", _NODE_TIMEOUT_S,
                                 requester=observed.request if observed else None)
            requests = {role: pool.submit(results, endpoints) for role, endpoints in nodes.items()}
            responses = {role: future.result() for role, future in requests.items()}
            health = health.result()
        status = [{"role": role, "url": url, "online": rows is not None}
                  for role, (url, rows) in responses.items()]
        answers = {role: rows for role, (_, rows) in responses.items()}
        return jsonify(build_dashboard(status, answers, health, _runs_payload(runs_dir, presets_dir), n))

    # Cluster ---------------------------------------------------------

    @app.get("/api/cluster/classifier-suite")
    def classifier_suite_state():
        try:
            with suite_lock:
                return jsonify(suite_state())
        except (OSError, ValueError):
            return jsonify({"error": "Could not read the saved classifier reports."}), 500

    @app.post("/api/cluster/classifier-suite")
    def classifier_suite_run():
        if request.content_length is not None and request.content_length > 1_000_000:
            abort(400, description="suite must be smaller than 1 MB")
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get("cases"), list):
            abort(400, description="send {\"cases\": [...]} with labeled classifier inputs")
        if len(body["cases"]) > 200:
            abort(400, description="suite must contain at most 200 cases")
        try:
            report = run_suite(body["cases"])
        except ValueError as exc:
            abort(400, description=str(exc))
        try:
            with suite_lock:
                state = suite_state()
                state["latest"] = report
                save_suite_state(state)
            return jsonify(state)
        except (OSError, ValueError):
            return jsonify({"error": "Could not save the classifier report. The previous report was kept."}), 500

    @app.post("/api/cluster/classifier-suite/baseline")
    def classifier_suite_baseline():
        try:
            with suite_lock:
                state = suite_state()
                if state["latest"] is None or not state["latest"]["metrics"]["scored"]:
                    abort(400, description="run a suite with labeled cases before recording a baseline")
                state["baseline"] = state["latest"]
                save_suite_state(state)
            return jsonify(state)
        except (OSError, ValueError):
            return jsonify({"error": "Could not save the baseline. The previous baseline was kept."}), 500

    @app.get("/api/cluster")
    def cluster():
        if mesh_members:
            state = app.extensions["cluster_console"].snapshot()
            return jsonify({"roles": list(ROLES), "nodes": [
                {"role": role, "url": next((node["url"] for node in state["nodes"]
                                            if node["id"] == state["roles"].get(role)), ""),
                 "online": state["has_quorum"] and any(node["online"] and node["id"] == state["roles"].get(role)
                                                       for node in state["nodes"])} for role in ROLES]})
        nodes = []
        for role, endpoints in peers().items():
            try:
                url, health = _node_request(endpoints, "/health")
                nodes.append({"role": role, "url": url, "online": health.get("status") == "ready"})
            except (OSError, ValueError):
                nodes.append({"role": role, "url": endpoints[0], "online": False})
        return jsonify({"roles": list(ROLES), "nodes": nodes})

    @app.get("/api/cluster/actions")
    def actions():
        policy = json.loads(files("teststation").joinpath("cluster/action_policy.json").read_text())
        return jsonify({"policy": policy, "simulated_faults": list(SIMULATED_SAMPLES),
                        "simulated_station_faults": list(SIMULATED_STATION_FAULTS)})

    @app.get("/api/cluster/<role>/results")
    def node_results(role):
        endpoints = peers().get(role)
        if endpoints is None:
            abort(404, description=f"no node {role} in cluster.json")
        try:
            _, rows = _node_request(endpoints, "/results")
            return jsonify(rows)
        except (OSError, ValueError) as e:
            abort(502, description=f"{role} is not reachable: {e}")

    @app.post("/api/cluster/approvals/<message_id>")
    def approve_action(message_id):
        # Only from a page of this server: a JSON body cannot be sent from
        # another site without CORS, and a browser always says where a
        # cross-site request came from.
        origin = request.headers.get("Origin")
        if origin and urllib.parse.urlsplit(origin).netloc != request.host:
            abort(403, description="approvals are only accepted from this server's own pages")
        body = request.get_json(silent=True)
        if not request.is_json or not isinstance(body, dict):
            abort(400, description="expected a JSON object")
        forward = {"message_id": message_id, **{k: body.get(k) for k in ("by", "request_sha256")}}
        endpoints = peers().get("executor")
        if endpoints is None:
            abort(404, description="no executor in cluster.json")
        try:
            _, reply = station_request(endpoints, "/approve", forward, timeout=_NODE_TIMEOUT_S * 5)
            return jsonify(reply)
        except urllib.error.HTTPError as e:
            try:
                reason = json.load(e).get("error", str(e))
            except ValueError:
                reason = str(e)
            # 404 from the executor means an older node without the address.
            status = e.code if e.code in (400, 403, 409) else 502
            return jsonify({"error": reason}), status
        except (OSError, ValueError) as e:
            abort(502, description=f"executor is not reachable: {e}")

    @app.post("/api/cluster/submit")
    def submit():
        nodes = peers()
        endpoints = nodes.get("executor")
        if endpoints is None:
            abort(404, description="no executor in cluster.json")
        body = request.get_json(silent=True) or {}
        action, arguments = body.get("action"), body.get("arguments", {})
        if not isinstance(action, str) or not isinstance(arguments, dict):
            abort(400, description="send {\"action\": \"...\", \"arguments\": {...}}")
        run_id = body.get("run_id") or f"web-{uuid.uuid4().hex[:8]}"
        payload = {"action": action, "arguments": arguments, "trace": []}
        # Simulation only: the monitor shapes its readings to this fault so
        # the triage classifier can be checked against a known cause.
        fault = body.get("simulated_fault")
        if fault not in (None, "", "none"):
            if fault not in SIMULATED_SAMPLES:
                abort(400, description=f"simulated_fault must be one of {sorted(SIMULATED_SAMPLES)}")
            payload["simulated_fault"] = fault
        # The station checks itself first, so a setup problem blocks the
        # run instead of being reported as a DUT failure.
        health = check_station(nodes, station_fault(body.get("simulated_station_fault")), _NODE_TIMEOUT_S)
        payload["health"] = health
        try:
            message = envelope(run_id, "executor", payload)
        except ValueError as e:
            abort(400, description=str(e))
        # A blocked run is still sent when the executor is up, so it has a
        # record too: the executor stores it as "blocked" and runs nothing.
        try:
            _, ack = _node_request(endpoints, "/messages", message)
        except (OSError, ValueError) as e:
            if health["healthy"] and isinstance(e, ValueError):
                abort(400, description=f"executor refused the message: {e}")
            if health["healthy"]:
                abort(502, description=f"executor is not reachable: {e}")
            ack = None
        if not health["healthy"]:
            return jsonify({"error": explain(health), "run_id": run_id, "tag": STATION_TAG,
                            "problems": problems(health), "health": health, "recorded": ack is not None,
                            "message_id": ack and ack["message_id"]}), 409
        return jsonify({"run_id": run_id, **ack, "health": health}), 202

    # Audit log -------------------------------------------------------

    @app.get("/api/audit")
    def audit():
        entries, unreachable = _audit_entries(peers(), request.args.get("run"), request.args.get("approver"))
        return jsonify({"entries": entries, "unreachable": unreachable})

    @app.get("/api/audit/export")
    def audit_export():
        entries, _ = _audit_entries(peers(), request.args.get("run"), request.args.get("approver"))
        # "attachment" makes the browser save the file instead of showing it.
        return Response(to_csv(entries), mimetype="text/csv", headers={
            "Content-Disposition": 'attachment; filename="audit_log.csv"',
        })

    # Long-duration runs ------------------------------------------------

    @app.get("/api/longrun")
    def longrun():
        runs, unreachable = _longruns(peers())
        return jsonify({"runs": runs, "unreachable": unreachable})

    # The React app ---------------------------------------------------

    @app.get("/", defaults={"path": ""})
    @app.get("/<path:path>")
    def app_files(path):
        if path.startswith("api/"):
            abort(404, description="no such address")
        web = Path(str(_WEB))
        if not (web / "index.html").is_file():
            return (
                "<h1>The web app is not built</h1>"
                "<p>Run <code>npm install</code> and <code>npm run build</code> in "
                "<code>frontend/</code>, then refresh. The API is running at "
                "<a href=\"/api/presets\">/api/presets</a>.</p>",
                503,
            )
        if path and (web / path).is_file():
            return send_from_directory(web, path)
        # Any other address is a page of the app; React picks the page
        # from the address.
        return send_from_directory(web, "index.html")

    return app


#####################################################
# Runs the server until Ctrl+C.
#
# In:  presets_dir - the folder of preset files to serve
#      host        - address to listen on; 127.0.0.1 is this machine
#                    only, 0.0.0.0 allows other machines
#      port        - port number to listen on
#      runs_dir    - the folder of run files to serve
#      config_dir  - the folder holding cluster.json and stations/
# Out: nothing; returns once the server has been stopped
#
#####################################################
def serve(presets_dir, host="127.0.0.1", port=8000, runs_dir="runs", config_dir="config"):
    app = create_app(presets_dir, runs_dir, config_dir)
    print(
        f"Test station on http://{host}:{port} "
        f"(presets from {presets_dir}, runs from {runs_dir}, config from {config_dir})"
    )
    # threaded=True handles each request on its own thread, so one slow
    # node cannot block the page.
    app.run(host, port, threaded=True)

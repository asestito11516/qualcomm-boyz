"""Small web server for the presets and runs page. Standard library only.

The server answers three addresses:

    /             the web page (web/index.html)
    /api/presets  every preset and its validation result, as JSON
    /api/runs     every run and its verdict, as JSON

The page is static; all the data it shows comes from the second address.
It uses Python's built-in http.server so the board needs no extra packages.
That server is meant for a lab network, not for the public internet.
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files

from .loader import scan_presets
from .runs import judge_run, scan_runs


#####################################################
# Builds the data the page needs.
#
# In:  presets_dir - the folder of preset files
# Out: a list with one dict per file, shaped
#      {"file", "valid", "errors", "checks", "preset"}, ready to send
#      as JSON
#
#####################################################
def _presets_payload(presets_dir):
    # Re-read on every request so edits to preset files show up on refresh.
    return [
        {
            "file": path.name,
            "valid": preset is not None,
            # Empty for a valid file.
            "errors": problems,
            # One entry per validity check, saying whether it passed, failed
            # or could not be run. The page only displays these; the
            # checking itself is all done in loader.py.
            "checks": checks,
            # model_dump turns the Preset object back into plain dicts and
            # lists that json can write. by_alias=True writes "register"
            # (the YAML label) rather than "reg" (the Python attribute).
            "preset": preset.model_dump(by_alias=True) if preset else None,
        }
        for path, preset, problems, checks in scan_presets(presets_dir)
    ]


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
# Builds the run data the page needs.
#
# A run that has been through "teststation evaluate" is shown with the
# verdict stored in its file. One that has not is judged now, and marked
# as not stored, so the page can say so. A stored verdict that no longer
# matches the preset (because the preset was edited after the run was
# evaluated) is marked stale.
#
# In:  runs_dir    - the folder of run files
#      presets_dir - the folder of preset files
# Out: a list with one dict per file, shaped {"file", "valid", "errors",
#      "run", "preset_name", "verdict", "stored", "stale"}, ready to send
#      as JSON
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
            entry["run"] = run.model_dump(mode="json", include={"preset", "station", "started_at"})
            entry["preset_name"] = preset.name
            current = judge_run(run, preset)
            entry["stored"] = run.verdict is not None
            entry["verdict"] = run.verdict if entry["stored"] else current
            entry["stale"] = entry["stored"] and _outcome(run.verdict) != _outcome(current)
        payload.append(entry)
    return payload


#####################################################
# Creates the request handler class for one presets folder and one runs
# folder.
#
# http.server creates a new handler object for every request and gives
# us no way to pass it arguments. Defining the class inside this
# function lets it see presets_dir and runs_dir anyway.
#
# In:  presets_dir - the folder of preset files to serve
#      runs_dir    - the folder of run files to serve
# Out: a handler class to give to ThreadingHTTPServer
#
#####################################################
def _make_handler(presets_dir, runs_dir):
    #####################################################
    # Answers the browser's requests. http.server creates one of these
    # for every request and calls do_GET on it.
    #
    # In:  one HTTP request, supplied by http.server
    # Out: one HTTP response, written back to the browser
    #
    #####################################################
    class Handler(BaseHTTPRequestHandler):
        #####################################################
        # Writes one complete response.
        #
        # In:  status       - HTTP status code, e.g. 200 or 404
        #      content_type - what the body is, e.g. "application/json"
        #      body         - the content to send, as bytes
        # Out: nothing; the response is written to the browser
        #
        #####################################################
        def _send(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            # Tell the browser not to keep a copy, so a refresh always shows
            # the current files.
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        #####################################################
        # Called by http.server for every GET request. Answers "/"
        # with the web page, "/api/presets" with the preset data,
        # "/api/runs" with the run data, and anything else with 404.
        #
        # In:  self - the request; self.path is the address asked for
        # Out: nothing; the response is written to the browser
        #
        #####################################################
        def do_GET(self):
            if self.path == "/":
                # files("teststation") finds the installed package, wherever
                # it is, so this works from any working directory.
                page = files("teststation").joinpath("web/index.html").read_bytes()
                self._send(200, "text/html; charset=utf-8", page)
            elif self.path == "/api/presets":
                body = json.dumps(_presets_payload(presets_dir)).encode("utf-8")
                self._send(200, "application/json", body)
            elif self.path == "/api/runs":
                body = json.dumps(_runs_payload(runs_dir, presets_dir)).encode("utf-8")
                self._send(200, "application/json", body)
            else:
                # Anything else, including attempts to reach other files.
                self._send(404, "text/plain; charset=utf-8", b"not found")

    return Handler


#####################################################
# Runs the server until Ctrl+C.
#
# In:  presets_dir - the folder of preset files to serve
#      host        - address to listen on; 127.0.0.1 is this machine
#                    only, 0.0.0.0 allows other machines
#      port        - port number to listen on
#      runs_dir    - the folder of run files to serve
# Out: nothing; returns once the server has been stopped
#
#####################################################
def serve(presets_dir, host="127.0.0.1", port=8000, runs_dir="runs"):
    # "Threading" handles each request on its own thread, so one slow
    # browser cannot block another.
    server = ThreadingHTTPServer((host, port), _make_handler(presets_dir, runs_dir))
    print(
        f"Presets and runs on http://{host}:{port} "
        f"(presets from {presets_dir}, runs from {runs_dir})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        # Ctrl+C is the normal way to stop; exit without a traceback.
        pass
    finally:
        # Release the port whichever way we stop.
        server.server_close()

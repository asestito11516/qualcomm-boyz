"""One terminal owns the local peers, web server, logs and shutdown."""
import argparse
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
from urllib.error import HTTPError
import uuid
import webbrowser

from .mesh import mesh_request
from .protocol import request, station_endpoints


class LocalCluster:
    def __init__(self, config, config_path, directory):
        self.config, self.config_path = config, Path(config_path).resolve()
        self.members = station_endpoints(config["members"])
        self.directory = Path(directory).resolve()
        self.processes, self.streams, self.restart_at, self.failures = {}, {}, {}, {}
        self.control_lock = threading.RLock()
        self.paused, self.recovery_timers, self.closing = set(), {}, False

    def preflight(self, web_host, web_port, connect=False):
        """Check every listener before starting anything; never adopt other processes."""
        addresses = [(web_host, web_port)]
        for peer, urls in (() if connect else self.members.items()):
            url = urlsplit(urls[0])
            if url.hostname not in ("127.0.0.1", "localhost"):
                raise ValueError(f"{peer} is a remote board. Use start.py --node-id {peer} on that board.")
            addresses.append(("127.0.0.1", url.port or 80))
        if len({port for _, port in addresses}) != len(addresses):
            raise ValueError("web and peer ports must all be different")
        reserved = []
        try:
            for host, port in addresses:
                listener = socket.socket()
                reserved.append(listener)
                if os.name == "nt":
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    # As the servers themselves do (allow_reuse_address), so a
                    # port left in TIME_WAIT by the last run is not "in use".
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    listener.bind((host, port))
                    listener.listen()
                except OSError as exc:
                    raise ValueError(f"Port {port} is unavailable. Stop the existing service first "
                                     "(or use --port for the web port). No processes were stopped.") from exc
        finally:
            for listener in reserved:
                listener.close()

    def spawn(self, peer):
        self.directory.mkdir(parents=True, exist_ok=True)
        stream = (self.directory / f"{peer}.log").open("a", encoding="utf-8")
        self.streams[peer] = stream
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            self.processes[peer] = subprocess.Popen(
                [sys.executable, "-m", "teststation", "peer", "--node-id", peer,
                 "--config", str(self.config_path), "--data-dir", str(self.directory / "nodes")],
                stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                creationflags=flags)
        except Exception:
            stream.close()
            raise
        self.save_session()

    def save_session(self, running=True):
        target = self.directory / "session.json"
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps({"running": running, "launcher_pid": os.getpid(),
            "peers": {p: process.pid for p, process in self.processes.items()},
            "members": self.config["members"]}, indent=2), encoding="utf-8")
        temporary.replace(target)

    def start(self, timeout=30, stop=None):
        for peer in self.members:
            self.spawn(peer)
        deadline = time.monotonic() + timeout
        error = None
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise InterruptedError("startup cancelled")
            for peer, process in self.processes.items():
                if process.poll() is not None:
                    detail = (self.directory / f"{peer}.log").read_text(encoding="utf-8", errors="replace")[-2500:]
                    raise RuntimeError(f"{peer} exited during startup.\n{detail}")
            try:
                state = mesh_request(self.config["members"], "/cluster", timeout=2)
                if len(state["reachable"]) == len(self.members):
                    return state
            except (OSError, ValueError) as exc:
                error = exc
            time.sleep(0.1)
        raise RuntimeError(f"Cluster did not become ready: {error}. Logs: {self.directory}")

    def supervise(self):
        with self.control_lock:
            self._supervise()

    def _supervise(self):
        for peer, process in self.processes.items():
            if peer in self.paused:
                continue
            if process.poll() is None:
                continue
            if peer not in self.restart_at:
                attempts = self.failures.get(peer, 0) + 1
                self.failures[peer] = attempts
                self.restart_at[peer] = time.monotonic() + min(2 ** (attempts - 1), 30)
                print(f"{peer} stopped; restarting with its saved state. Log: {self.directory / (peer + '.log')}", flush=True)
            if time.monotonic() >= self.restart_at[peer]:
                self.streams[peer].close()
                self.spawn(peer)
                del self.restart_at[peer]

    def control(self, node, action):
        with self.control_lock:
            if node not in self.members or self.closing:
                raise ValueError("Peer is not managed by this running launcher")
            if action == "failover":
                timer = threading.Timer(25, self.control, args=(node, "start"))
                timer.daemon = True
                self.recovery_timers[node] = timer
                timer.start()
                self.paused.add(node)
                process = self.processes[node]
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                return {"active": False, "automatic_recovery_seconds": 25}
            if action == "start":
                timer = self.recovery_timers.pop(node, None)
                if timer:
                    timer.cancel()
                if self.processes[node].poll() is not None:
                    self.streams[node].close()
                    self.spawn(node)
                self.paused.discard(node)
                self.restart_at.pop(node, None)
                return {"active": True}
            raise ValueError("Unknown local peer control")

    def close(self):
        with self.control_lock:
            self.closing = True
            for timer in self.recovery_timers.values():
                timer.cancel()
        # Only the Popen handles created by this launcher are ever terminated.
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
        for process in self.processes.values():
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        for stream in self.streams.values():
            stream.close()
        if self.processes:
            self.save_session(running=False)


def verify_web(base_url, timeout=25):
    """Exercise the existing browser APIs through the managed cluster wiring."""
    health = request(base_url + "/api/health", timeout=12)
    if not health["healthy"]:
        raise RuntimeError(f"Station preflight failed: {health}")
    stations = request(base_url + "/api/communication/stations", timeout=8)
    if not stations["stations"] or not all(row["status"] == "ready" for row in stations["stations"]):
        raise RuntimeError(f"Station discovery failed: {stations}")
    run_id = "launcher-check-" + uuid.uuid4().hex[:10]
    request(base_url + "/api/cluster/submit", {"run_id": run_id, "action": "simulate_dut"}, timeout=12)
    submitted = request(base_url + "/api/communication/batches", {"scenario": "success"}, timeout=8)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = request(base_url + "/api/cluster/reasoner_reporter/results", timeout=6)
        report = next((row for row in rows if row["run_id"] == run_id and row["state"] == "done"), None)
        batch = request(base_url + "/api/communication/runs/" + submitted["run"]["run_id"], timeout=6)
        if report and batch["finished"]:
            if batch["status"] != "passed":
                raise RuntimeError(f"Batch failed: {batch}")
            pipeline = request(base_url + "/api/communication/pipeline/" + run_id, timeout=8)
            if not all(row["online"] and row["result"] for row in pipeline["roles"]):
                raise RuntimeError(f"Pipeline page could not read every stage: {pipeline}")
            return
        time.sleep(0.15)
    raise RuntimeError("Browser API check timed out waiting for both workflows")


def main(argv=None, controller=None, member_labels=None):
    parser = argparse.ArgumentParser(prog="teststation start", description=__doc__)
    parser.add_argument("--config", default="config/mesh.json")
    parser.add_argument("--data-dir", default="data/local-cluster")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost"))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--check", action="store_true", help="verify both workflows through the web API, then stop")
    parser.add_argument("--connect", action="store_true", help="start only the web app, connecting to peers already running on boards")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    config_path = Path(args.config).resolve()
    stop = threading.Event()
    saved_signals = {}
    cluster, web, web_thread, app = None, None, None, None
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        cluster = LocalCluster(config, config_path, args.data_dir)
        cluster.preflight(args.host, args.port, connect=args.connect)
        for signum in (signal.SIGINT, signal.SIGTERM):
            saved_signals[signum] = signal.signal(signum, lambda *_: stop.set())

        def input_stop():
            try:
                for line in sys.stdin:
                    if line.strip().lower() in ("stop", "quit", "exit"):
                        stop.set()
                        return
            except (OSError, ValueError):
                pass
        threading.Thread(target=input_stop, daemon=True).start()
        print("Connecting to existing peers..." if args.connect else
              f"Starting {len(cluster.members)} peers and the web app...", flush=True)
        state = (mesh_request(config["members"], "/cluster", timeout=20) if args.connect else cluster.start(stop=stop))
        if stop.is_set():
            return 0
        from werkzeug.serving import WSGIRequestHandler, make_server
        from ..server import create_app

        class QuietHandler(WSGIRequestHandler):
            def log_request(self, *args, **kwargs):
                pass
        app = create_app(mesh_members=config["members"],
                         mesh_controller=controller or (None if args.connect else cluster), mesh_labels=member_labels)
        web = make_server(args.host, args.port, app, threaded=True, request_handler=QuietHandler)
        web_thread = threading.Thread(target=web.serve_forever, daemon=True)
        web_thread.start()
        base_url = f"http://{args.host}:{args.port}"
        if request(base_url + "/api/communication/connection")["managed"] is not True:
            raise RuntimeError("Web app did not connect to the managed cluster")
        print(f"READY: {base_url}/cluster\n"
              f"{len(state['reachable'])} peers online | coordinator: {state['leader']}\n" +
              ("Ctrl+C stops this web app; the remote peers keep running." if args.connect else
               f"Logs: {cluster.directory}\nOne terminal manages everything. Ctrl+C (or type stop) shuts it all down."), flush=True)
        if args.check:
            verify_web(base_url)
            print("PASS: web app, station health, pipeline and parallel batch verified.", flush=True)
            return 0
        if not args.no_browser:
            webbrowser.open(base_url + "/cluster")
        while not stop.wait(0.3):
            cluster.supervise()
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        detail = str(exc)
        if isinstance(exc, HTTPError):
            with exc:
                detail += ": " + exc.read(4096).decode("utf-8", errors="replace")
        print(f"Could not start: {detail}", file=sys.stderr, flush=True)
        return 1
    finally:
        if app and app.extensions.get("cluster_console"):
            app.extensions["cluster_console"].close()
        if web:
            web.shutdown()
            web.server_close()
        if web_thread:
            web_thread.join(timeout=5)
        if cluster:
            cluster.close()
        for signum, previous in saved_signals.items():
            signal.signal(signum, previous)
        if cluster and cluster.processes:
            print("Stopped the web app and all managed peers. Saved data is retained.", flush=True)
        elif web:
            print("Stopped the web app. Remote peers remain running.", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

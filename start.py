"""Run `python start.py` on your laptop to set up and start the real boards."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parent


def run(command):
    subprocess.run(command, cwd=ROOT, check=True)


def prepare_python():
    if sys.version_info < (3, 10):
        raise RuntimeError("Python 3.10 or newer is required")
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        print("Creating the project's Python environment...", flush=True)
        run([sys.executable, "-m", "venv", str(ROOT / ".venv")])
    probe = subprocess.run([str(python), "-c", "import pydantic, yaml, flask; assert pydantic.__version__.split('.')[0] == '2'"],
                           cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if probe.returncode:
        print("Installing Python dependencies (first run)...", flush=True)
        run([str(python), "-m", "pip", "install", "-e", str(ROOT)])
    return python


def prepare_web():
    frontend = ROOT / "frontend"
    built = ROOT / "src/teststation/web/index.html"
    sources = [*frontend.glob("*.json"), *frontend.glob("*.js"), frontend / "index.html",
               *[p for p in (frontend / "src").rglob("*") if p.is_file()]]
    if built.is_file() and all(p.stat().st_mtime <= built.stat().st_mtime for p in sources if p.is_file()):
        return
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("Install Node.js 20+ (including npm), then run this same command again")
    if not (frontend / "node_modules/vite/package.json").is_file():
        print("Installing web dependencies (first run)...", flush=True)
        operation = "ci" if (frontend / "package-lock.json").is_file() else "install"
        run([npm, "--prefix", str(frontend), operation])
    print("Building the web app...", flush=True)
    run([npm, "--prefix", str(frontend), "run", "build"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=
        "First run asks for board SSH addresses once. Later runs reuse them. "
        "Options: --no-browser, --port PORT, --check, --status, --stop. "
        "Use --local for a simulated cluster on this computer.")
    parser.add_argument("--demo", action="store_true", help="recordable failover demonstration on the selected boards")
    parser.add_argument("--boards", nargs="*", metavar="USER@HOST", help="SSH addresses of physical boards; saved after first use")
    parser.add_argument("--boards-file", default="data/boards/boards.json", help="saved board inventory")
    parser.add_argument("--local", action="store_true", help="run local simulated peers instead of physical boards")
    parser.add_argument("--node-id", help="run one peer on this board instead of a local cluster")
    args, remaining = parser.parse_known_args(argv)
    if args.demo and args.node_id:
        parser.error("choose --demo or --node-id")
    if args.boards is not None and (args.local or args.node_id):
        parser.error("choose physical boards or local/single-peer mode")
    if args.boards is not None and "--connect" in remaining:
        parser.error("--boards already starts and connects the boards; omit --connect")
    board_mode = not (args.local or args.node_id or "--connect" in remaining)
    process = None
    output_thread = None
    try:
        python = prepare_python()
        if not args.demo and not args.node_id and "--status" not in remaining and "--stop" not in remaining:
            prepare_web()
        if board_mode:
            # SSH and sudo initial authentication must use this same terminal.
            # No stdin control-reader or detached console may consume password input.
            board_args = ["--boards-file", args.boards_file]
            if args.boards:
                board_args += ["--boards", *args.boards]
            if args.demo:
                board_args += ["--demo"]
            env = os.environ.copy()
            env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            process = subprocess.Popen([str(python), "-m", "teststation.cluster.boards", *board_args, *remaining],
                                       cwd=ROOT, env=env)
            try:
                return process.wait()
            except KeyboardInterrupt:
                process.wait(timeout=20)
                return 0
        command = (["peer", "--node-id", args.node_id, "--host", "0.0.0.0"] if args.node_id else
                   ["distributed-demo"] if args.demo else ["start"])
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        process = subprocess.Popen([str(python), "-m", "teststation.cluster.managed", *command, *remaining],
                                   cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, creationflags=flags)
        def forward_output():
            for line in iter(process.stdout.readline, b""):
                print(line.decode("utf-8", errors="replace").rstrip("\r\n"), flush=True)
        output_thread = threading.Thread(target=forward_output, daemon=True)
        output_thread.start()
        def forward_input():
            try:
                for line in sys.stdin:
                    process.stdin.write(line.encode())
                    process.stdin.flush()
            except (OSError, ValueError):
                pass
        threading.Thread(target=forward_input, daemon=True).start()
        try:
            return process.wait()
        except KeyboardInterrupt:
            if process.poll() is None:
                process.stdin.write(b"stop\n")
                process.stdin.flush()
                process.wait(timeout=20)
            return 0
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            if process.stdin:
                process.stdin.close()
            if output_thread:
                output_thread.join(timeout=5)
            if process.stdout:
                process.stdout.close()


if __name__ == "__main__":
    raise SystemExit(main())

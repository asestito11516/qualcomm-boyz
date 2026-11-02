"""Deploy and test cluster nodes on one USB-connected UNO Q using ADB.

Uses only Python's standard library. Does not flash the MCU or write pins.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile
import uuid


def run(args, timeout=30):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    return result.stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--adb', default='adb')
    parser.add_argument('--serial', help='required when more than one ADB device is connected')
    parser.add_argument('--output', type=Path, default=Path('data/uno-q-smoke.json'))
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    lines = run([args.adb, 'devices']).splitlines()[1:]
    devices = [line.split()[0] for line in lines if len(line.split()) >= 2 and line.split()[1] == 'device']
    if args.serial:
        if args.serial not in devices:
            parser.error('selected device is not connected/authorized')
        serial = args.serial
    elif len(devices) == 1:
        serial = devices[0]
    else:
        parser.error('connect exactly one authorized UNO Q or supply --serial')
    adb = [args.adb, '-s', serial]
    remote = '/home/arduino/cs620-tests/scrum-51-' + uuid.uuid4().hex
    args.output.parent.mkdir(parents=True, exist_ok=True)
    evidence = {'host_time_utc': datetime.now(timezone.utc).isoformat(),
                'device_serial': serial, 'remote_directory': remote, 'status': 'failed',
                'io_mode': 'simulation', 'topology': 'four processes on one physical board'}
    try:
        evidence['board'] = run(adb + ['shell', 'uname -a; cat /etc/os-release; python3 --version; date -u'])
        evidence['source_commit'] = run(['git', '-C', str(root), 'rev-parse', 'HEAD']).strip()
        evidence['source_dirty'] = bool(run(['git', '-C', str(root), 'status', '--porcelain']).strip())
        with tempfile.TemporaryDirectory(prefix='uno-q-package-') as directory:
            archive = Path(directory) / 'source.tar.gz'
            with tarfile.open(archive, 'w:gz') as bundle:
                for source_dir in ('src/teststation', 'config'):
                    for file in sorted((root / source_dir).rglob('*')):
                        if file.is_file() and not any(part in ('__pycache__', 'web') for part in file.parts) and file.suffix in ('.py', '.json'):
                            info = bundle.gettarinfo(str(file), arcname=file.relative_to(root).as_posix())
                            info.mtime = 0  # Board clock may be unset; no future-file warnings.
                            with file.open('rb') as stream:
                                bundle.addfile(info, stream)
            evidence['archive_sha256'] = hashlib.sha256(archive.read_bytes()).hexdigest()
            run(adb + ['shell', 'mkdir -p ' + shlex.quote(remote)])
            run(adb + ['push', str(archive), remote + '/source.tar.gz'])
            run(adb + ['shell', 'cd ' + shlex.quote(remote) + ' && tar -xzf source.tar.gz'])
        # Keep stdout/stderr and the JSON on the board for troubleshooting.
        command = ('cd ' + shlex.quote(remote) +
                   ' && PYTHONPATH=src python3 -S -m teststation cluster-demo --report report.json > smoke.log 2>&1')
        result = subprocess.run(adb + ['shell', command], capture_output=True, text=True, timeout=180)
        run(adb + ['pull', remote + '/smoke.log', str(args.output.with_suffix('.log').resolve())])
        if result.returncode:
            raise RuntimeError('board smoke test failed; see ' + str(args.output.with_suffix('.log')))
        board_json = run(adb + ['shell', 'cat ' + shlex.quote(remote + '/report.json')])
        evidence['test'] = json.loads(board_json)
        if evidence['test']['machine'] != 'aarch64' or evidence['test']['status'] != 'passed':
            raise RuntimeError('expected a successful ARM64 board test')
        evidence['status'] = 'passed'
    except Exception as exc:
        evidence['error'] = str(exc)
        raise
    finally:
        args.output.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
        print('Evidence: ' + str(args.output.resolve()))
    print('PASS: UNO Q four-role pipeline, restarts, fault scenarios and safety guards')
    print('I/O remains simulated. MCU firmware and physical pins were not changed.')


if __name__ == '__main__':
    main()

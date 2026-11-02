"""Regression for the dependency-free Python runtime shipped on UNO Q."""
import os
from pathlib import Path
import subprocess
import sys


def test_cluster_commands_import_without_site_packages():
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, 'PYTHONPATH': str(root / 'src')}
    for command in ('node', 'cluster-demo', 'approve', 'gcp-check', 'gcp-cluster-check', 'approval-queue', 'approval-cluster-check'):
        result = subprocess.run([sys.executable, '-S', '-m', 'teststation', command, '--help'],
                                cwd=root, env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr


def test_public_exports_still_work():
    import teststation
    from teststation.loader import load_preset
    assert teststation.load_preset is load_preset
    try:
        teststation.missing_name
    except AttributeError:
        pass
    else:
        raise AssertionError('unknown export must raise AttributeError')

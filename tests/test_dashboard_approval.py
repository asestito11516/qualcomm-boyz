"""Tests for approving tier 3 actions with the dashboard's Approve button
(cluster/approve.py, the executor's POST /approve and the server's
POST /api/cluster/approvals).

One click approves, with no code. The approval is still bound to exactly the
request the dashboard showed, only the executor holds approvals, and
TESTSTATION_DASHBOARD_APPROVAL=0 turns it off.
"""

import json
import shutil
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from teststation.cluster.approve import ApprovalRefused, DashboardApproval, request_digest
from teststation.cluster.contract import envelope
from teststation.cluster.node import Node, handler_for
from teststation.server import create_app

ROOT = Path(__file__).resolve().parent.parent


def _waiting(node, run_id="run-1"):
    """Sends a tier 3 request to the node and lets it stop for approval."""
    message = envelope(run_id, "executor", {"action": "start_hardware", "arguments": {}})
    node.receive(message)
    node.tick()
    [row] = [r for r in node.results() if r["message_id"] == message["message_id"]]
    assert row["state"] == "awaiting_approval"
    return row


@pytest.fixture
def node(tmp_path):
    node = Node("executor", str(tmp_path / "executor.sqlite3"), {}, approval=DashboardApproval(True))
    yield node
    node.db.close()


def _request(row, **changes):
    return {"message_id": row["message_id"], "request_sha256": row["request_sha256"], **changes}


def _state(node, row):
    return node.db.execute("SELECT state FROM inbox WHERE id=?", (row["message_id"],)).fetchone()[0]


def test_results_show_what_is_being_approved(node):
    row = _waiting(node)
    assert row["request"] == {"action": "start_hardware", "arguments": {}}
    body = node.db.execute("SELECT body FROM inbox WHERE id=?", (row["message_id"],)).fetchone()[0]
    assert row["request_sha256"] == request_digest(body)


def test_one_click_approves_and_is_audited(node):
    row = _waiting(node)
    node.approval.approve(node.db, _request(row))
    assert _state(node, row) == "pending"
    [entry] = [e for e in node.orchestrator.audit.entries() if e["outcome"] == "approved"]
    assert (entry["actor"], entry["approver"], entry["actor_name"]) == (
        "human", "dashboard operator", "dashboard operator (via dashboard)")
    # The approval is spent on the next tick and names the approver.
    node.tick()
    authorized = [e for e in node.orchestrator.audit.entries() if e["outcome"] == "authorized"]
    assert authorized and authorized[0]["approver"] == "dashboard operator"
    # It cannot be approved twice.
    with pytest.raises(ApprovalRefused) as refused:
        node.approval.approve(node.db, _request(row))
    assert refused.value.status == 409


def test_changed_request_and_bad_input_are_refused(node):
    row = _waiting(node)
    for request, status in ((_request(row, request_sha256="0" * 64), 409),
                            (_request(row, request_sha256=None), 400),
                            (_request(row, by="<script>"), 400),
                            ({"message_id": "nope", "request_sha256": "0" * 64}, 409)):
        with pytest.raises(ApprovalRefused) as refused:
            node.approval.approve(node.db, request)
        assert refused.value.status == status
    assert _state(node, row) == "awaiting_approval"
    assert node.db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0


def test_on_by_default_and_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.delenv("TESTSTATION_DASHBOARD_APPROVAL", raising=False)
    assert Node("executor", str(tmp_path / "a.sqlite3"), {}).approval.enabled
    # Only the executor holds approvals.
    assert not Node("monitor", str(tmp_path / "m.sqlite3"), {}).approval.enabled
    monkeypatch.setenv("TESTSTATION_DASHBOARD_APPROVAL", "0")
    node = Node("executor", str(tmp_path / "e.sqlite3"), {})
    row = _waiting(node)
    with pytest.raises(ApprovalRefused) as refused:
        node.approval.approve(node.db, _request(row))
    assert refused.value.status == 403 and "teststation approve" in str(refused.value)
    node.db.close()


# Through the web server -------------------------------------------------

@pytest.fixture
def served(tmp_path, node):
    for name in ("presets", "runs", "config"):
        shutil.copytree(ROOT / name, tmp_path / name)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(node))
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    config = {"executor": {"host": "127.0.0.1", "port": server.server_address[1]}}
    (tmp_path / "config" / "cluster.json").write_text(json.dumps(config))
    client = create_app(tmp_path / "presets", tmp_path / "runs", tmp_path / "config").test_client()
    yield client
    server.shutdown()
    server.server_close()


def test_dashboard_lists_the_request_and_approves_it(served, node):
    row = _waiting(node)
    [item] = [a for a in served.get("/api/dashboard").get_json()["attention"] if a["kind"] == "approval"]
    assert item["message_id"] == row["message_id"]
    assert item["request"] == {"action": "start_hardware", "arguments": {}}
    url = f"/api/cluster/approvals/{row['message_id']}"
    body = {"request_sha256": item["request_sha256"]}

    other_site = served.post(url, json=body, headers={"Origin": "http://evil.example"})
    assert other_site.status_code == 403
    not_json = served.post(url, data="x=1", content_type="application/x-www-form-urlencoded")
    assert not_json.status_code == 400
    assert _state(node, row) == "awaiting_approval"

    ok = served.post(url, json=body, headers={"Origin": "http://localhost"})
    assert ok.status_code == 200 and ok.get_json()["approved"] is True
    assert served.post(url, json=body).status_code == 409


def test_other_roles_have_no_approve_address(tmp_path):
    node = Node("monitor", str(tmp_path / "m.sqlite3"), {})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(node))
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/approve",
                                     data=b"{}", headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(req, timeout=2)
        assert error.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        node.db.close()

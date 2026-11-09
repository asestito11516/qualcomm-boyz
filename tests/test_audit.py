"""Tests for the audit log (SCRUM-31), one group per acceptance criterion:
append-only with actor/action/tier/outcome/ts, filterable by run and
approver, exportable as CSV, and covering retries, approvals and
safe-holds."""

import csv
import io
import re
import sqlite3

import pytest

from teststation.__main__ import main as cli
from teststation.audit import COLUMNS, AuditLog, to_csv
from teststation.cluster.approve import approve
from teststation.cluster.contract import envelope
from teststation.cluster.node import Node
from teststation.run_state.machine import RunStateMachine


@pytest.fixture
def log(tmp_path):
    db = sqlite3.connect(tmp_path / "audit.sqlite3")
    yield AuditLog(db)
    db.close()


# --- Append-only log: actor, action, tier, outcome, ts ---------------------

def test_entry_has_every_field(log):
    log.record("run-1", "agent", "set_output", "completed", actor_name="executor",
               tier=2, message_id="m-1")
    [entry] = log.entries()
    assert entry["run_id"] == "run-1"
    assert entry["actor"] == "agent"
    assert entry["actor_name"] == "executor"
    assert entry["action"] == "set_output"
    assert entry["tier"] == 2
    assert entry["outcome"] == "completed"
    assert entry["approver"] is None
    assert entry["message_id"] == "m-1"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", entry["ts"])


def test_actor_must_be_agent_or_human(log):
    with pytest.raises(ValueError):
        log.record("run-1", "robot", "classify", "completed")
    assert log.entries() == []


def test_entries_cannot_be_changed_or_removed(log):
    log.record("run-1", "agent", "classify", "completed")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        log.db.execute("UPDATE audit_log SET outcome = 'failed'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        log.db.execute("DELETE FROM audit_log")
    assert [e["outcome"] for e in log.entries()] == ["completed"]


# --- Filterable by run and by approver --------------------------------------

def test_filter_by_run_and_by_approver(log):
    log.record("run-1", "human", "start_hardware", "approved", approver="alice")
    log.record("run-1", "agent", "start_hardware", "completed", approver="alice")
    log.record("run-2", "human", "start_hardware", "approved", approver="bob")
    log.record("run-2", "agent", "classify", "completed")

    assert len(log.entries()) == 4
    assert [e["outcome"] for e in log.entries(run_id="run-2")] == ["approved", "completed"]
    assert [e["actor"] for e in log.entries(approver="alice")] == ["human", "agent"]
    assert [e["run_id"] for e in log.entries(run_id="run-2", approver="bob")] == ["run-2"]
    assert log.entries(run_id="run-1", approver="bob") == []


# --- Exportable as CSV ------------------------------------------------------

def test_csv_has_header_and_one_row_per_entry(log):
    log.record("run-1", "agent", "classify", "completed", tier=1)
    log.record("run-1", "agent", "retry", "triage -> retry")
    rows = list(csv.DictReader(io.StringIO(to_csv(log.entries()))))
    assert tuple(rows[0]) == COLUMNS
    assert [r["action"] for r in rows] == ["classify", "retry"]
    # Missing values are empty cells, not "None".
    assert rows[1]["tier"] == "" and rows[1]["approver"] == ""


def test_cli_merges_databases_filters_and_writes_csv(tmp_path, capsys):
    first, second = tmp_path / "executor.sqlite3", tmp_path / "triage.sqlite3"
    for path, role in ((first, "executor"), (second, "triage")):
        db = sqlite3.connect(path)
        AuditLog(db).record("run-1", "agent", "step", "completed", actor_name=role)
        AuditLog(db).record("run-2", "agent", "step", "completed", actor_name=role)
        db.close()

    out = tmp_path / "audit.csv"
    assert cli(["audit", str(first), str(second), "--run", "run-1", "-o", str(out)]) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [(r["run_id"], r["actor_name"]) for r in rows] == [("run-1", "executor"), ("run-1", "triage")]

    # Without --output the CSV is printed.
    capsys.readouterr()
    assert cli(["audit", str(first)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == ",".join(COLUMNS)


def test_cli_rejects_missing_database(tmp_path):
    missing = tmp_path / "nope.sqlite3"
    assert cli(["audit", str(missing)]) == 1
    assert not missing.exists()


# --- Covers approvals (cluster) ---------------------------------------------

def test_cluster_approval_is_logged_with_approver(tmp_path, monkeypatch):
    path = tmp_path / "executor.sqlite3"
    node = Node("executor", str(path), {})
    try:
        message = envelope("run-7", "executor", {"action": "start_hardware", "arguments": {}})
        node.receive(message)
        node.tick()  # tier 3: waits for a human

        monkeypatch.setattr("builtins.input", lambda prompt: "APPROVE")
        approve(str(path), message["message_id"], by="alice")
        node.tick()  # runs again; no hardware adapter is installed, so it fails

        entries = node.orchestrator.audit.entries(run_id="run-7")
        assert [(e["actor"], e["outcome"], e["approver"]) for e in entries] == [
            ("agent", "approval_required", None),
            ("human", "approved", "alice"),
            ("agent", "authorized", "alice"),
            ("agent", "failed", "alice"),
        ]
        assert all(e["tier"] == 3 and e["action"] == "start_hardware" for e in entries)
        assert entries[0]["actor_name"] == "executor" and entries[1]["actor_name"] == "alice"
        # Everything alice allowed, and nothing else.
        assert node.orchestrator.audit.entries(approver="alice") == entries[1:]
    finally:
        node.db.close()


def test_cluster_denials_are_logged(tmp_path):
    node = Node("executor", str(tmp_path / "executor.sqlite3"), {})
    try:
        node.receive(envelope("run-8", "executor", {
            "action": "set_simulated_voltage", "arguments": {"voltage_v": 9}}))
        node.tick()
        [entry] = node.orchestrator.audit.entries(run_id="run-8")
        assert (entry["action"], entry["tier"], entry["outcome"]) == ("set_simulated_voltage", 2, "denied_bounds")
    finally:
        node.db.close()


# --- Covers retries, approvals and safe-holds (run state) -------------------

def test_run_with_retry_approval_and_safe_hold_is_logged(log):
    run = RunStateMachine("run-9", audit=log)
    for action in ["start_run", "setup_complete", "run_complete", "failed", "request_approval"]:
        run.apply(action)
    run.apply("approved", actor="human", name="alice")
    run.apply("rerun")
    run.apply("setup_complete")
    run.apply("safe_hold")
    with pytest.raises(PermissionError):
        run.apply("start_run")  # not allowed during a safe-hold
    run.apply("report_incident")

    entries = log.entries(run_id="run-9")
    outcomes = {e["action"]: e["outcome"] for e in entries}
    assert outcomes["approved"] == "await_approval -> retry"
    assert outcomes["rerun"] == "retry -> setup"
    assert outcomes["safe_hold"] == "run -> safe_hold"
    assert outcomes["start_run"] == "rejected in state safe_hold"
    assert outcomes["report_incident"] == "safe_hold -> report"

    [approval] = log.entries(approver="alice")
    assert (approval["actor"], approval["action"]) == ("human", "approved")


def test_run_state_entries_carry_policy_tier(log):
    run = RunStateMachine("run-10", audit=log)
    run.state = "run"
    run.apply("start_hardware")
    run.apply("safe_hold")
    tiers = [e["tier"] for e in log.entries()]
    assert tiers == [3, None]


def test_run_state_without_audit_log_still_works():
    run = RunStateMachine("run-11")
    assert run.apply("start_run") == "setup"

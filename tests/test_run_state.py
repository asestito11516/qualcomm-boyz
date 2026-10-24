import json
import logging

import pytest

from teststation.run_state.machine import CONFIG, IllegalTransition, RunStateMachine


STATES = {
    "idle", "setup", "run", "evaluate", "triage",
    "await_approval", "retry", "report", "safe_hold", "done",
}
LEGAL = [
    (state, action, target)
    for state, actions in json.loads(CONFIG.read_text())["states"].items()
    for action, target in actions.items()
]
# One action per state that an agent might plausibly attempt out of turn.
ILLEGAL = {
    "idle": "start_hardware",
    "setup": "run_complete",
    "run": "draft_report",
    "evaluate": "retry",
    "triage": "start_hardware",
    "await_approval": "start_hardware",
    "retry": "start_hardware",
    "report": "rerun",
    "safe_hold": "start_run",
    "done": "start_run",
}


def machine_in(state: str) -> RunStateMachine:
    m = RunStateMachine("run-1")
    m.state = state
    return m


def test_config_defines_exactly_the_run_states():
    assert RunStateMachine("run-1").transitions.keys() == STATES
    assert ILLEGAL.keys() == STATES


def test_starts_idle():
    assert RunStateMachine("run-1").state == "idle"


@pytest.mark.parametrize("state, action, target", LEGAL)
def test_legal_transition(state, action, target):
    m = machine_in(state)
    assert m.apply(action) == target
    assert m.state == target


@pytest.mark.parametrize("state, action", ILLEGAL.items())
def test_illegal_transition_rejected_and_logged(state, action, caplog):
    m = machine_in(state)
    assert action not in m.allowed()
    with caplog.at_level(logging.WARNING, logger="teststation.run_state.machine"):
        with pytest.raises(IllegalTransition):
            m.apply(action)
    assert m.state == state
    assert f"rejected {action!r} in state {state}" in caplog.text


def test_full_run_with_retry_reaches_done():
    m = RunStateMachine("run-1")
    for action in [
        "start_run", "setup_complete", "simulate_dut", "run_complete", "failed",
        "classify", "request_approval", "approved", "rerun", "setup_complete",
        "run_complete", "passed", "draft_report", "report_complete",
    ]:
        m.apply(action)
    assert m.state == "done"


def test_config_with_undefined_target_is_rejected(tmp_path):
    path = tmp_path / "states.json"
    path.write_text(json.dumps({"initial": "idle", "states": {"idle": {"start_run": "setup"}}}))
    with pytest.raises(ValueError, match="setup"):
        RunStateMachine("run-1", path)

import json
import logging
from pathlib import Path


CONFIG = Path(__file__).with_name("states.json")
# Run-state actions share their names with the cluster's action policy, so
# the policy gives each one its risk tier for the audit log. Actions that
# are only run steps (e.g. "retry", "safe_hold") have no tier.
POLICY = Path(__file__).parent.parent / "cluster" / "action_policy.json"
TIERS = {action: rule.get("tier") for action, rule in json.loads(POLICY.read_text()).items()}
log = logging.getLogger(__name__)


class IllegalTransition(PermissionError):
    pass


class RunStateMachine:
    """
    One test run's state. Agents may only take the actions states.json
    allows in the current state; anything else is rejected and logged.

    Given an AuditLog (teststation.audit), every action taken or rejected
    is also written to it, which records the run's retries, approvals and
    safe-holds.
    """

    def __init__(self, run_id: str, config_path: str | Path = CONFIG, audit=None):
        config = json.loads(Path(config_path).read_text())
        self.transitions: dict[str, dict[str, str]] = config["states"]
        undefined = {config["initial"], *(s for t in self.transitions.values() for s in t.values())}
        undefined -= self.transitions.keys()
        if undefined:
            raise ValueError(f"state config references undefined states: {sorted(undefined)}")
        self.run_id = run_id
        self.state: str = config["initial"]
        self.audit = audit

    def allowed(self) -> list[str]:
        return sorted(self.transitions[self.state])

    def apply(self, action: str, actor: str = "agent", name: str | None = None) -> str:
        """
        Take an action; returns the new state.

        actor is "agent" or "human" and name says which one. A human's
        action is their own decision (e.g. "approved", "rejected"), so they
        are logged as its approver.
        """
        next_state = self.transitions[self.state].get(action)
        approver = name if actor == "human" else None
        if next_state is None:
            log.warning("run %s: rejected %r in state %s", self.run_id, action, self.state)
            self._audit(action, actor, name, approver, "rejected in state " + self.state)
            raise IllegalTransition(f"{action!r} not allowed in state {self.state}")
        log.info("run %s: %s --%s--> %s", self.run_id, self.state, action, next_state)
        self._audit(action, actor, name, approver, f"{self.state} -> {next_state}")
        self.state = next_state
        return next_state

    def _audit(self, action, actor, name, approver, outcome):
        # Does nothing when the machine was made without an audit log.
        if self.audit is not None:
            self.audit.record(self.run_id, actor, action, outcome, actor_name=name,
                              tier=TIERS.get(action), approver=approver)

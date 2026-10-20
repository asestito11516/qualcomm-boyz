import json
import logging
from pathlib import Path


CONFIG = Path(__file__).with_name("states.json")
log = logging.getLogger(__name__)


class IllegalTransition(PermissionError):
    pass


class RunStateMachine:
    """
    One test run's state. Agents may only take the actions states.json
    allows in the current state; anything else is rejected and logged.
    """

    def __init__(self, run_id: str, config_path: str | Path = CONFIG):
        config = json.loads(Path(config_path).read_text())
        self.transitions: dict[str, dict[str, str]] = config["states"]
        undefined = {config["initial"], *(s for t in self.transitions.values() for s in t.values())}
        undefined -= self.transitions.keys()
        if undefined:
            raise ValueError(f"state config references undefined states: {sorted(undefined)}")
        self.run_id = run_id
        self.state: str = config["initial"]

    def allowed(self) -> list[str]:
        return sorted(self.transitions[self.state])

    def apply(self, action: str) -> str:
        """Take an agent action; returns the new state."""
        next_state = self.transitions[self.state].get(action)
        if next_state is None:
            log.warning("run %s: rejected %r in state %s", self.run_id, action, self.state)
            raise IllegalTransition(f"{action!r} not allowed in state {self.state}")
        log.info("run %s: %s --%s--> %s", self.run_id, self.state, action, next_state)
        self.state = next_state
        return next_state

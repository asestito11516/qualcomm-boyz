"""Versioned wire contract shared by the four Linux-side node services."""
import json
import uuid
from datetime import datetime, timezone

ROLES = ("executor", "monitor", "triage", "reasoner_reporter")
STEPS = ("execute", "measure", "classify", "report")
MAX_MESSAGE_BYTES = 65536


def next_message_id(message_id, step):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, message_id + ':' + step))


def validate(message):
    required = {"version", "message_id", "run_id", "step", "source", "target", "payload", "timestamp"}
    if not isinstance(message, dict) or set(message) != required:
        raise ValueError("message must contain exactly the contract fields")
    if type(message["version"]) is not int or message["version"] != 1:
        raise ValueError("unsupported contract version")
    for key in ("message_id", "run_id", "source"):
        if not isinstance(message[key], str) or not 1 <= len(message[key]) <= 128:
            raise ValueError(f"invalid {key}")
    if message["target"] not in ROLES:
        raise ValueError("unknown target role")
    index = ROLES.index(message["target"])
    feedback = (message["source"], message["target"], message["step"]) == ("triage", "executor", "retry")
    escalation = (message["source"], message["target"], message["step"]) == ("executor", "reasoner_reporter", "report")
    if not feedback and message["step"] != STEPS[index]:
        raise ValueError("step does not match target role")
    if not (feedback or escalation) and message["source"] != ("client" if index == 0 else ROLES[index - 1]):
        raise ValueError("source does not match role pipeline")
    if not isinstance(message["payload"], dict):
        raise ValueError("payload must be an object")
    try:
        stamp = datetime.fromisoformat(message["timestamp"].replace("Z", "+00:00"))
        if stamp.utcoffset() is None or stamp.utcoffset().total_seconds() != 0:
            raise ValueError("timestamp must use UTC")
    except (TypeError, AttributeError, ValueError) as exc:
        raise ValueError("invalid UTC timestamp") from exc
    encoded = json.dumps(message, allow_nan=False).encode()
    if len(encoded) > MAX_MESSAGE_BYTES:
        raise ValueError("message exceeds size limit")
    return message


def envelope(run_id, target, payload, source="client", message_id=None):
    step = "retry" if target == "executor" and source == "triage" else STEPS[ROLES.index(target)]
    return validate({
        "version": 1, "message_id": message_id or str(uuid.uuid4()),
        "run_id": run_id, "step": step,
        "source": source, "target": target, "payload": payload,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    })

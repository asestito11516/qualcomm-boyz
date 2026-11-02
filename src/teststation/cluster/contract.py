"""Versioned wire contract shared by the four Linux-side node services."""
import json
import uuid
from datetime import datetime, timezone

ROLES = ("executor", "monitor", "triage", "reasoner_reporter")
STEPS = ("execute", "measure", "classify", "report")
MAX_MESSAGE_BYTES = 65536


def validate(message):
    required = {"version", "message_id", "run_id", "step", "source", "target", "payload", "timestamp"}
    if not isinstance(message, dict) or set(message) != required:
        raise ValueError("message must contain exactly the contract fields")
    if type(message["version"]) is not int or message["version"] != 1:
        raise ValueError("unsupported contract version")
    for key in ("message_id", "run_id", "source"):
        if not isinstance(message[key], str) or not 1 <= len(message[key]) <= 128:
            raise ValueError(f"invalid {key}")
    if message["target"] not in ROLES or message["step"] != STEPS[ROLES.index(message["target"])]:
        raise ValueError("step does not match target role")
    index = ROLES.index(message["target"])
    rejection_route = (message["target"] == "reasoner_reporter" and message["source"] == "executor"
                       and isinstance(message["payload"], dict)
                       and isinstance(message["payload"].get("approval_rejection"), dict))
    if rejection_route:
        rejection = message['payload']['approval_rejection']
        if any(not isinstance(rejection.get(key), str) or not rejection[key].strip()
               for key in ('message_id', 'reason', 'proposed_action')):
            raise ValueError('invalid approval rejection')
    if not rejection_route and message["source"] != ("client" if index == 0 else ROLES[index - 1]):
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
    return validate({
        "version": 1, "message_id": message_id or str(uuid.uuid4()),
        "run_id": run_id, "step": STEPS[ROLES.index(target)],
        "source": source, "target": target, "payload": payload,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    })

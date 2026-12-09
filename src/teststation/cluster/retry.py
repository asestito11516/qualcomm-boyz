"""Automatic retry policy for the cluster's simulated DUT test."""

RETRYABLE_CLASSIFICATIONS = frozenset({"intermittent"})
MAX_RETRIES = 10
MAX_BACKOFF_S = 30


def eligible(triage):
    return (isinstance(triage, dict) and triage.get("result") == "fail"
            and triage.get("classification") in RETRYABLE_CLASSIFICATIONS)


def backoff_seconds(retry_number):
    return min(2 ** (retry_number - 1), MAX_BACKOFF_S)


def record_outcome(history, attempt, triage):
    outcome = {
        "attempt": attempt,
        "result": triage["result"],
        "classification": triage["classification"],
    }
    if triage["result"] == "fail":
        outcome["reasons"] = [item["reason"] for item in triage["reasons"]]
    return [*history, outcome]


def classify_history(history, persistent_threshold):
    # An interrupted or errored retry has no DUT verdict.
    if history and history[-1]["result"] == "error":
        history = history[:-1]
    if not history:
        return "undetermined"
    latest = history[-1]
    if latest["result"] == "pass":
        return "intermittent" if any(item["result"] == "fail" for item in history[:-1]) else "undetermined"

    matching = history[-persistent_threshold:]
    if len(matching) == persistent_threshold and all(
        item["attempt"] == latest["attempt"] - offset
        and item["result"] == "fail"
        and item["classification"] == latest["classification"]
        and item["reasons"] == latest["reasons"]
        for offset, item in enumerate(reversed(matching))
    ):
        return "persistent"
    return "undetermined"

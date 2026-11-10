"""Automatic retry policy for the cluster's simulated DUT test."""

RETRYABLE_CLASSIFICATIONS = frozenset({"intermittent"})
MAX_RETRIES = 10
MAX_BACKOFF_S = 30


def eligible(triage):
    return (isinstance(triage, dict) and triage.get("result") == "fail"
            and triage.get("classification") in RETRYABLE_CLASSIFICATIONS)


def backoff_seconds(retry_number):
    return min(2 ** (retry_number - 1), MAX_BACKOFF_S)

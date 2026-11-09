"""Run labeled classifier suites and report accuracy without exposing labels to triage."""

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .classifier import CATEGORIES, METHOD, classify
from .roles import SIMULATED_SAMPLES, simulated_dut_io, simulated_reference_measurement

LABELS = (*CATEGORIES, "unknown", "pass")
SOURCES = ("injected", "genuine", "control")


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _metrics(rows):
    labeled = [row for row in rows if row["ground_truth"] is not None]
    per_fault = []
    for label in LABELS[:-1]:
        tp = fp = fn = tn = 0
        for row in labeled:
            actual = row["ground_truth"]["classification"] == label
            predicted = row["triage"]["classification"] == label
            tp += actual and predicted
            fp += not actual and predicted
            fn += actual and not predicted
            tn += not actual and not predicted
        per_fault.append({
            "fault_type": label, "support": tp + fn,
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": _ratio(tp, tp + fp), "recall": _ratio(tp, tp + fn),
            "false_flag_rate": _ratio(fp, fp + tn),
        })
    controls = [row for row in labeled if row["ground_truth"]["classification"] == "pass"]
    correct = sum(row["correct"] for row in labeled)
    false_flags = sum(row["triage"]["result"] == "fail" for row in controls)
    return {
        "total": len(rows), "scored": len(labeled), "unlabeled": len(rows) - len(labeled),
        "correct": correct, "accuracy": _ratio(correct, len(labeled)),
        "controls": len(controls), "false_flags": false_flags,
        "false_flag_rate": _ratio(false_flags, len(controls)), "per_fault": per_fault,
    }


def _validate(cases):
    if not isinstance(cases, list) or not cases:
        raise ValueError("suite must be a non-empty JSON list of cases")
    ids = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("each suite case must be an object")
        run_id, payload = case.get("run_id"), case.get("payload")
        if not isinstance(run_id, str) or not run_id.strip() or run_id in ids:
            raise ValueError("each case needs a unique non-empty run_id")
        ids.add(run_id)
        if not isinstance(payload, dict):
            raise ValueError(f"{run_id}: payload must be an object")
        # Labels live outside the evidence, including any results from earlier runs.
        if any(key in payload for key in ("ground_truth", "triage", "report")):
            raise ValueError(f"{run_id}: payload must contain only classifier input")
        if "simulated_fault" in payload:
            fault = payload["simulated_fault"]
            if not isinstance(fault, str) or fault not in SIMULATED_SAMPLES:
                raise ValueError(f"{run_id}: unknown simulated_fault")
            if "execution" in payload or "reference" in payload:
                raise ValueError(f"{run_id}: supply simulated_fault or evidence, not both")
        truth = case.get("ground_truth")
        if truth is None:
            continue
        if (not isinstance(truth, dict) or truth.get("classification") not in LABELS
                or truth.get("source") not in SOURCES):
            raise ValueError(f"{run_id}: ground_truth needs a classification in {LABELS} and source in {SOURCES}")
        if (truth["classification"] == "pass") != (truth["source"] == "control"):
            raise ValueError(f"{run_id}: pass labels require control source; faults require injected or genuine")
        if "simulated_fault" in payload and truth["source"] == "genuine":
            raise ValueError(f"{run_id}: simulated faults cannot be labeled genuine")
        if payload.get("simulated_fault") == "none" and truth["source"] != "control":
            raise ValueError(f"{run_id}: simulated_fault none requires control source")
        if payload.get("simulated_fault", "none") != "none" and truth["source"] != "injected":
            raise ValueError(f"{run_id}: simulated faults require injected source")


def run_suite(cases):
    """Score independent, explicitly labeled cases; missing truth is never inferred.

    A payload contains either raw execution/reference evidence or an existing
    simulated_fault name. Ground truth is a separate {classification, source}
    object. The classifier sees evidence only. Unknown predictions count as
    misses for known causes; best_guess is never used for scoring.
    """
    _validate(cases)
    rows = []
    for case in cases:
        payload = dict(case["payload"])
        if "simulated_fault" in payload:
            payload = {"execution": simulated_dut_io(payload),
                       "reference": simulated_reference_measurement(payload)}
        triage = classify(payload)
        truth = case.get("ground_truth")
        rows.append({
            "run_id": case["run_id"], "payload": dict(case["payload"]),
            "ground_truth": dict(truth) if truth is not None else None,
            "source": truth["source"] if truth is not None else "unlabeled",
            "triage": triage,
            "correct": triage["classification"] == truth["classification"] if truth is not None else None,
        })
    return {
        "evaluated_at": datetime.now(timezone.utc).isoformat(), "method": METHOD,
        "metrics": _metrics(rows),
        "by_source": {source: _metrics([row for row in rows if row["source"] == source])
                      for source in (*SOURCES, "unlabeled")},
        "results": rows,
    }


def results_table(report):
    """Human-readable suite results, with undefined rates explicitly marked N/A."""
    def percent(value):
        return f"{value:.1%}" if value is not None else "N/A"

    lines = ["Run | Source | Ground truth | Predicted | Correct",
             "--- | --- | --- | --- | ---"]
    for row in report["results"]:
        truth = row["ground_truth"]
        lines.append(f"{row['run_id']} | {row['source']} | "
                     f"{truth['classification'] if truth else 'unlabeled'} | "
                     f"{row['triage']['classification']} | "
                     f"{('yes' if row['correct'] else 'no') if truth else 'N/A'}")
    for name, metrics in [("All cases", report["metrics"]), *report["by_source"].items()]:
        lines.extend([
            "", f"{name}: accuracy {percent(metrics['accuracy'])} "
            f"({metrics['correct']}/{metrics['scored']} scored; {metrics['unlabeled']} unlabeled), "
            f"false flags on controls {percent(metrics['false_flag_rate'])} "
            f"({metrics['false_flags']}/{metrics['controls']})",
            "Fault type | TP | FP | FN | TN | Precision | Recall | False-flag rate",
            "--- | --- | --- | --- | --- | --- | --- | ---",
        ])
        for fault in metrics["per_fault"]:
            lines.append(f"{fault['fault_type']} | {fault['tp']} | {fault['fp']} | "
                         f"{fault['fn']} | {fault['tn']} | {percent(fault['precision'])} | "
                         f"{percent(fault['recall'])} | {percent(fault['false_flag_rate'])}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="teststation classifier-suite", description=__doc__)
    parser.add_argument("suite", type=Path, help="JSON list of labeled cases")
    parser.add_argument("--output", type=Path, default=Path("data/classifier-results.json"),
                        help="report destination (default: data/classifier-results.json)")
    args = parser.parse_args(argv)
    temporary = None
    try:
        report = run_suite(json.loads(args.suite.read_text(encoding="utf-8")))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent,
                                         delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(report, stream, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"classifier-suite: {exc}\n")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(results_table(report))
    print(f"\nReport saved to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

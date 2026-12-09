"""Tests for the lead summary across runs (summary.py), its optional Gemini
narrative (gemini.py), the "summary" command and the /api/summary addresses.

Run with "python -m pytest". Each test copies the example presets and runs
into a temporary folder, so nothing in the repository is changed, and no
test reaches the network: Gemini is either unset or replaced.
"""

import io
import json
import shutil
import urllib.error
from pathlib import Path

import pytest
import yaml

from teststation import gemini, summary
from teststation.__main__ import main
from teststation.server import create_app

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def no_gemini(monkeypatch):
    monkeypatch.delenv("GCP_API_KEY", raising=False)
    monkeypatch.delenv("GCP_MODEL", raising=False)


@pytest.fixture
def folders(tmp_path):
    shutil.copytree(ROOT / "presets", tmp_path / "presets")
    shutil.copytree(ROOT / "runs", tmp_path / "runs")
    shutil.copytree(ROOT / "config", tmp_path / "config")
    return tmp_path


def _passing_only(folders):
    """Keeps only the passing example runs, stored and reviewed."""
    runs = folders / "runs"
    for path in runs.glob("*.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if (data.get("verdict") or {}).get("result") != "passed":
            path.unlink()
    assert list(runs.glob("*.yaml"))


def test_example_runs_give_pass_rate_failures_issues_and_readiness(folders):
    s = summary.build_summary(folders / "runs", folders / "presets")
    assert (s["runs"], s["passed"], s["failed"]) == (5, 2, 3)
    assert s["pass_rate"] == pytest.approx(0.4)
    assert s["readiness"]["level"] == "not_ready"
    assert any("40%" in r for r in s["readiness"]["reasons"])
    # Failure modes are said in words and link to the runs they came from.
    read_id = next(m for m in s["top_failures"] if m["step"] == "read_id")
    assert read_id["description"] == ("In “I2C sensor read”, the “read id” check gave the wrong value "
                                      "(60 instead of 165) in 1 run.")
    assert read_id["runs"] == [{"file": "i2c_sensor_read_003.yaml", "links": {
        "detail": "/runs/i2c_sensor_read_003.yaml", "report": "/api/runs/i2c_sensor_read_003.yaml/report"}}]
    # Every failure is unreviewed, so each is an open issue.
    assert sorted(i["file"] for i in s["open_issues"] if i["kind"] == "unreviewed_failure") == [
        "gpio_loopback_002.yaml", "i2c_sensor_read_002.yaml", "i2c_sensor_read_003.yaml"]
    assert s["narrative_by"] == "template"
    assert s["narrative"].startswith("Not ready. 2 of 5 test runs passed (40%).")
    assert s["generation_seconds"] < 60


def test_all_passing_reviewed_runs_are_ready(folders):
    _passing_only(folders)
    s = summary.build_summary(folders / "runs", folders / "presets")
    assert s["readiness"]["level"] == "ready"
    assert s["open_issues"] == [] and s["top_failures"] == []
    assert "Nothing is waiting on anyone." in s["narrative"]


def test_readiness_rules():
    assert summary._readiness(0, None, [])["level"] == "not_ready"
    assert summary._readiness(10, 0.9, [])["level"] == "at_risk"
    assert summary._readiness(20, 1.0, [{"kind": "unreviewed_failure"}])["level"] == "at_risk"
    assert summary._readiness(20, 1.0, [{"kind": "station_fault"}])["level"] == "at_risk"
    assert summary._readiness(20, 0.5, [{"kind": "stale"}])["level"] == "not_ready"
    assert summary._readiness(20, 1.0, [])["level"] == "ready"


def test_unreadable_and_unsaved_runs_are_open_issues(folders):
    (folders / "runs" / "broken.yaml").write_text("preset: no_such_preset\n", encoding="utf-8")
    run = folders / "runs" / "gpio_loopback_001.yaml"
    data = yaml.safe_load(run.read_text(encoding="utf-8"))
    data.pop("verdict", None)
    run.write_text(yaml.safe_dump(data), encoding="utf-8")
    s = summary.collect(folders / "runs", folders / "presets")
    kinds = {(i["kind"], i["file"]) for i in s["open_issues"]}
    assert ("unreadable", "broken.yaml") in kinds
    assert ("not_saved", "gpio_loopback_001.yaml") in kinds
    assert s["unreadable"] == 1


def test_ai_narrative_used_when_configured(folders, monkeypatch):
    monkeypatch.setenv("GCP_API_KEY", "test-key")
    seen = {}

    def fake(system, text, deadline_s):
        seen["evidence"] = json.loads(text)
        seen["deadline"] = deadline_s
        return "Not ready. Two of five runs passed.", {"llm_status": "completed"}

    monkeypatch.setattr(gemini, "generate", fake)
    s = summary.build_summary(folders / "runs", folders / "presets")
    assert s["narrative_by"] == "ai" and s["narrative"].startswith("Not ready.")
    # The model gets the worked-out facts, never file names or links.
    assert seen["evidence"]["readiness"]["label"] == "Not ready"
    assert seen["evidence"]["pass_rate_percent"] == 40
    assert ".yaml" not in json.dumps(seen["evidence"]["top_failures"])
    assert seen["deadline"] < 60
    # The AI may not change the numbers: they come from the rules.
    assert s["passed"] == 2 and s["readiness"]["level"] == "not_ready"


def test_ai_failure_falls_back_to_template(folders, monkeypatch):
    monkeypatch.setenv("GCP_API_KEY", "test-key")
    monkeypatch.setattr(gemini, "generate", lambda *a: (None, {"llm_status": "timeout"}))
    s = summary.build_summary(folders / "runs", folders / "presets")
    assert s["narrative_by"] == "template"
    assert s["llm"]["llm_status"] == "timeout"


def test_no_ai_flag_skips_gemini(folders, monkeypatch):
    monkeypatch.setenv("GCP_API_KEY", "test-key")
    monkeypatch.setattr(gemini, "generate", lambda *a: pytest.fail("must not call Gemini"))
    s = summary.build_summary(folders / "runs", folders / "presets", use_ai=False)
    assert s["llm"]["llm_status"] == "not_requested"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_gemini_generate_reads_text_and_hides_errors(monkeypatch):
    assert gemini.generate("s", "t") == (None, {"llm_status": "disabled_missing_key"})
    monkeypatch.setenv("GCP_API_KEY", "secret-key")
    monkeypatch.setenv("GCP_MODEL", "gemini-2.5-flash")
    body = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"text": "thinking", "thought": True}, {"text": "Ready."}]}}]}
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout: _Response(json.dumps(body).encode()))
    text, info = gemini.generate("s", "t", deadline_s=10)
    assert text == "Ready." and info["llm_status"] == "completed" and info["llm_model"] == "gemini-2.5-flash"

    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "secret-key in body", {}, None)

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    text, info = gemini.generate("s", "t", deadline_s=10)
    assert text is None and info["llm_status"] == "http_403"
    assert "secret-key" not in json.dumps(info)

    monkeypatch.setenv("GCP_MODEL", "bad model/../")
    assert gemini.generate("s", "t")[1]["llm_status"] == "configuration_error"


def test_api_summary_and_markdown(folders):
    client = create_app(folders / "presets", folders / "runs", folders / "config").test_client()
    data = client.get("/api/summary?ai=0").get_json()
    assert data["readiness"]["level"] == "not_ready" and data["runs"] == 5
    response = client.get("/api/summary/markdown?ai=0")
    assert response.mimetype == "text/markdown"
    text = response.get_data(as_text=True)
    assert text.startswith("# Test results summary\n\n**Not ready**")
    # Links go back to this server's run pages and reports.
    assert "(http://localhost/api/runs/i2c_sensor_read_003.yaml/report)" in text


def test_summary_command(folders, capsys, monkeypatch):
    monkeypatch.chdir(folders)
    assert main(["summary", "--no-ai"]) == 1
    assert "**Not ready** · 2 of 5 runs passed (40%)" in capsys.readouterr().out
    out = folders / "summary.json"
    assert main(["summary", "--json", "-o", str(out)]) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["passed"] == 2
    _passing_only(folders)
    assert main(["summary", "--no-ai"]) == 0


def test_evaluate_writes_summary_after_batch(folders, monkeypatch):
    monkeypatch.chdir(folders)
    out = folders / "summary.md"
    main(["evaluate", "runs", "--summary", str(out)])
    assert out.read_text(encoding="utf-8").startswith("# Test results summary")


# Per-run summaries ------------------------------------------------------

def _load(folders, name):
    from teststation import load_run
    return load_run(folders / "runs" / name, folders / "presets")


def test_run_summary_says_what_went_wrong_in_words(folders):
    s = summary.build_run_summary("i2c_sensor_read_003.yaml", *_load(folders, "i2c_sensor_read_003.yaml"))
    assert s["result"] == "failed" and s["narrative_by"] == "template"
    assert s["narrative"] == (
        "Failed. In “I2C sensor read” on station uno-q-02, 2 of 3 checks did not come out as expected: "
        "the “read id” check gave 60 when 165 was expected; the “read temperature” check never recorded "
        "a result. The test station was healthy, so the likely cause is the device being tested. "
        "An engineer should review the failure report next.")
    assert s["links"]["report"] == "/api/runs/i2c_sensor_read_003.yaml/report"
    passed = summary.build_run_summary("gpio_loopback_001.yaml", *_load(folders, "gpio_loopback_001.yaml"))
    assert passed["narrative"].startswith("Passed. All 2 checks in “GPIO loopback”")


def test_run_summary_ai_gets_facts_only(folders, monkeypatch):
    monkeypatch.setenv("GCP_API_KEY", "test-key")
    seen = {}

    def fake(system, text, deadline_s):
        seen["evidence"] = json.loads(text)
        return "Failed. The sensor gave the wrong ID.", {"llm_status": "completed"}

    monkeypatch.setattr(gemini, "generate", fake)
    s = summary.build_run_summary("i2c_sensor_read_003.yaml", *_load(folders, "i2c_sensor_read_003.yaml"))
    assert s["narrative_by"] == "ai" and s["narrative"] == "Failed. The sensor gave the wrong ID."
    assert seen["evidence"]["result"] == "Failed"
    assert seen["evidence"]["likely_cause"] == "the device being tested"
    assert ".yaml" not in json.dumps(seen["evidence"])


def test_api_run_summary_is_cached_until_the_file_changes(folders, monkeypatch):
    monkeypatch.setenv("GCP_API_KEY", "test-key")
    calls = []

    def fake(system, text, deadline_s):
        calls.append(1)
        return f"Summary {len(calls)}.", {"llm_status": "completed"}

    monkeypatch.setattr(gemini, "generate", fake)
    client = create_app(folders / "presets", folders / "runs", folders / "config").test_client()
    url = "/api/runs/gpio_loopback_002.yaml/summary"
    assert client.get(url).get_json()["narrative"] == "Summary 1."
    assert client.get(url).get_json()["narrative"] == "Summary 1."
    assert len(calls) == 1
    # Reviewing the run rewrites the file, so the summary is rebuilt.
    import os, time
    path = folders / "runs" / "gpio_loopback_002.yaml"
    os.utime(path, ns=(time.time_ns(), path.stat().st_mtime_ns + 10**9))
    assert client.get(url).get_json()["narrative"] == "Summary 2."
    assert client.get("/api/runs/nope.yaml/summary").status_code == 404


def test_api_run_summary_does_not_cache_ai_failures(folders, monkeypatch):
    monkeypatch.setenv("GCP_API_KEY", "test-key")
    answers = iter([(None, {"llm_status": "timeout"}), ("Now it works.", {"llm_status": "completed"})])
    monkeypatch.setattr(gemini, "generate", lambda *a: next(answers))
    client = create_app(folders / "presets", folders / "runs", folders / "config").test_client()
    url = "/api/runs/gpio_loopback_002.yaml/summary"
    assert client.get(url).get_json()["narrative_by"] == "template"
    assert client.get(url).get_json()["narrative"] == "Now it works."


def test_summary_command_for_run_files(folders, capsys, monkeypatch):
    monkeypatch.chdir(folders)
    assert main(["summary", "runs/gpio_loopback_002.yaml", "--no-ai"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("## gpio_loopback_002.yaml\n\nFailed. In “GPIO loopback”")

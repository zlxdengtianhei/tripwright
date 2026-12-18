"""Offline tests for release-check event parsing, verdicts and safe result files."""
from __future__ import annotations

import importlib.util
import inspect
import json
import secrets
import subprocess
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from subprocess import CompletedProcess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("release_check", ROOT / "scripts/release_check.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def event(kind, **fields):
    return json.dumps({"type": kind, **fields})


def test_codex_events_describe_activity_before_first_reply():
    lines = "\n".join([
        event("thread.started", thread_id="thread-1"),
        event("item.completed", item={"type": "mcp_tool_call", "server": "tripwright", "tool": "turn", "status": "completed"}),
        event("item.completed", item={"type": "web_search", "query": "gallery"}),
        event("item.completed", item={"type": "mcp_tool_call", "server": "tripwright", "tool": "state", "status": "failed"}),
        event("item.completed", item={"type": "agent_message", "text": "Progress, not the final reply"}),
        event("item.completed", item={"type": "mcp_tool_call", "server": "tripwright", "tool": "query", "status": "completed"}),
        event("item.completed", item={"type": "agent_message", "text": "Last reply"}),
        event("turn.completed", usage={"total_tokens": 42}),
    ])

    observed = release.parse_events(lines)

    assert observed["tools"] == ["turn", "state", "query"]
    assert observed["tool_sequence"] == ["turn", "web_search", "state", "query"]
    assert observed["first_tool_is_turn"] is True
    assert observed["web_searches"] == 1
    assert observed["reply"] == "Last reply"
    assert observed["replies"] == ["Progress, not the final reply", "Last reply"]
    assert observed["usage"] == {"total_tokens": 42}
    assert observed["thread_id"] == "thread-1"


def test_s1_needs_both_a_successful_call_and_the_seeded_trip():
    assert release.s1_passed({"successful_tools": ["turn"], "reply": "Fictional fjord friends — Oslo and Bergen"})
    assert release.s1_passed({"successful_tools": ["state"], "reply": "The id is fjord-friends."})
    assert not release.s1_passed({"successful_tools": [], "reply": "fjord-friends"})
    assert not release.s1_passed({"successful_tools": ["turn"], "reply": "No trip named"})


def test_missing_codex_is_not_verified(tmp_path, monkeypatch):
    monkeypatch.setattr(release.shutil, "which", lambda command: None if command == "codex" else "/usr/bin/npx")

    assert release.main(["--out", str(tmp_path), "--skip", "conformance"]) == 0
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert all(item["status"] == "not_verified" for name, item in result["checks"].items() if name.startswith("codex_"))
    assert all("codex" in item["reason"] for name, item in result["checks"].items() if name.startswith("codex_"))


def test_s3_reads_state_afterwards_even_without_a_commit(monkeypatch):
    state_reads = []

    async def fake_state(url):
        state_reads.append(url)
        return 3

    def fake_message(url, model, cwd, text, thread=None):
        observed = release.parse_events(event("item.completed", item={"type": "agent_message", "text": "not changed"}))
        observed.update(seconds=0.1, exit_code=0)
        return observed, ""

    monkeypatch.setattr(release, "service", lambda moment=release.MOMENT: nullcontext("http://127.0.0.1/mcp/test"))
    monkeypatch.setattr(release, "state_number_async", fake_state)
    monkeypatch.setattr(release, "codex_message", fake_message)
    check, _ = release.codex_scenario("s3_change_and_remember_zh", "test-model")
    assert check["status"] == "failed"
    assert len(state_reads) == 2


def test_s3_continues_in_the_same_thread_when_the_first_message_does_not_commit(monkeypatch):
    calls, state_reads = [], iter((3, 4))

    async def fake_state(url):
        return next(state_reads)

    def fake_message(url, model, cwd, text, thread=None):
        calls.append((text, thread))
        tool = "turn" if not calls or len(calls) == 1 else "commit"
        lines = "\n".join((event("thread.started", thread_id="thread-1"),
                           event("item.completed", item={"type": "mcp_tool_call", "server": "tripwright", "tool": tool,
                                                         "status": "completed"})))
        observed = release.parse_events(lines)
        observed.update(seconds=0.1, exit_code=0)
        return observed, ""

    monkeypatch.setattr(release, "service", lambda moment=release.MOMENT: nullcontext("http://127.0.0.1/mcp/test"))
    monkeypatch.setattr(release, "state_number_async", fake_state)
    monkeypatch.setattr(release, "codex_message", fake_message)

    check, _ = release.codex_scenario("s3_change_and_remember_zh", "test-model")

    assert check["status"] == "passed"
    assert calls[-1] == ("继续", "thread-1") and len(check["messages"]) == 2


def test_s3_fails_after_continuing_when_neither_message_commits(monkeypatch):
    calls = []

    async def fake_state(url):
        return 3

    def fake_message(url, model, cwd, text, thread=None):
        calls.append((text, thread))
        observed = release.parse_events(event("thread.started", thread_id="thread-1"))
        observed.update(seconds=0.1, exit_code=0)
        return observed, ""

    monkeypatch.setattr(release, "service", lambda moment=release.MOMENT: nullcontext("http://127.0.0.1/mcp/test"))
    monkeypatch.setattr(release, "state_number_async", fake_state)
    monkeypatch.setattr(release, "codex_message", fake_message)

    check, _ = release.codex_scenario("s3_change_and_remember_zh", "test-model")

    assert check["status"] == "failed"
    assert calls[-1] == ("继续", "thread-1") and len(check["messages"]) == 2


def test_s3_pins_the_service_clock_to_the_scenario_moment(monkeypatch):
    # Q19: the check must report real regressions. The scenario writes `now: 16:00`; the check used to pin 20:30 and
    # overwrite TRIPWRIGHT_NOW, so "move the dinner from 17:00 to 19:00" arrived at an already passed hour, the model
    # sometimes only asked and never committed, and s3 flipped between green and red.
    seen = []

    @contextmanager
    def fake_service(moment=release.MOMENT):
        seen.append(moment)
        yield "http://127.0.0.1/mcp/test"

    async def fake_state(url):
        return 3

    def fake_message(url, model, cwd, text, thread=None):
        observed = release.parse_events(event("thread.started", thread_id="thread-1"))
        observed.update(seconds=0.1, exit_code=0)
        return observed, ""

    monkeypatch.setattr(release, "service", fake_service)
    monkeypatch.setattr(release, "state_number_async", fake_state)
    monkeypatch.setattr(release, "codex_message", fake_message)

    release.codex_scenario("s3_change_and_remember_zh", "test-model")

    moment = datetime.fromisoformat("2030-06-10T16:00:00+02:00")
    assert seen == [moment]
    assert release.service_environment(seen[0])["TRIPWRIGHT_NOW"] == "2030-06-10T16:00:00+02:00"


def test_a_scenario_without_now_keeps_the_fixed_moment():
    assert release.moment_of({"messages": ["hello"]}) == release.MOMENT
    assert release.moment_of({"now": "2030-06-10T16:00:00+02:00"}) == datetime.fromisoformat("2030-06-10T16:00:00+02:00")
    with pytest.raises(ValueError, match="UTC offset"):
        release.moment_of({"now": "2030-06-10T16:00"})


def test_conformance_keeps_the_fixed_moment():
    assert inspect.signature(release.service).parameters["moment"].default == release.MOMENT


def test_saved_json_redacts_url_key(tmp_path):
    path = tmp_path / "result.json"
    release.write_json(path, {"url": "http://127.0.0.1:8000/mcp/private-key", "output": "GET /mcp/private-key HTTP/1.1"})
    saved = path.read_text(encoding="utf-8")
    assert "private-key" not in saved
    assert saved.count("/mcp/***") == 2


def test_codex_runs_without_the_logged_in_accounts_app_connectors(monkeypatch, tmp_path):
    # 2026-11-12: a Codex account with Google Calendar and Gmail connected read them for “move the dinner”; the check
    # must see only the tripwright server, never the account's own apps.
    seen = []

    def fake_external(command, cwd=None):
        seen.append(command)
        return type("Done", (), dict(stdout="", stderr="", returncode=0))(), 0.0

    monkeypatch.setattr(release, "external", fake_external)
    release.codex_message("http://127.0.0.1:1/mcp/key", "model", tmp_path, "hello")
    release.codex_message("http://127.0.0.1:1/mcp/key", "model", tmp_path, "again", thread="thread-1")
    for command in seen:
        assert command[command.index("--disable") + 1] == "apps"


def test_redact_strips_mcp_key_from_cmd_and_json(tmp_path):
    key = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1/mcp/{key}?format=json"
    raw = f"$ check --url {url}\nstderr: GET {url}\n" + json.dumps({"url": url})
    assert release.redact(raw).count("/mcp/***") == 3
    assert key not in release.redact(raw)
    assert key not in release.redact(url.replace("/", "%2F"))
    assert key not in release.redact(url.replace("/", r"\/"))

    def fail():
        raise RuntimeError(f'--url="{url}"')

    check = release.execute(tmp_path, "error", fail)
    release.write_json(tmp_path / "result.json", check)
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "failed"
    assert all(key not in path.read_text() for path in tmp_path.iterdir())


@pytest.fixture
def payloads():
    return [
        {"tools": [{"name": str(i)} for i in range(7)]},
        *[{"isError": False, "structuredContent": data} for data in
          ({"number": 0}, {"next": "continue"}, {"ask": []}, {"trips": []})],
    ]


def test_validate_inspector_results_happy_path(payloads):
    # The limit is inclusive and measured in UTF-8 bytes.
    size = len(json.dumps(payloads[0]).encode())
    payloads[0]["tools"][0]["name"] += "é" + "x" * (20_000 - size - 2)
    ok, summary, errors = release.validate_inspector_results(*payloads)
    assert ok and not errors
    assert summary == {"tools_count": 7, "tools_bytes": 20_000}
    payloads[0]["tools"][0]["name"] += "x"
    assert not release.validate_inspector_results(*payloads)[0]


@pytest.mark.parametrize("index,patch", [
    (0, {"tools": [{}] * 6}),
    (0, {"tools": "1234567"}),
    (0, {"tools": [{"name": "é" * 1500}] * 7}),
    *((i, {"isError": True}) for i in range(5)),
    (1, {"structuredContent": {}}),
    (1, {"structuredContent": {"number": True}}),
    (2, {"structuredContent": {}}),
    (2, {"structuredContent": {"next": ""}}),
    (2, {"structuredContent": {"next": 1}}),
    (3, {"structuredContent": {"ask": ["reply"]}}),
    (3, {"structuredContent": None}),
    (4, {"structuredContent": {}}),
    (4, {"structuredContent": {"trips": {}}}),
])
def test_validate_inspector_results_rejects_bad_payloads(payloads, index, patch):
    payloads[index].update(patch)
    ok, _, errors = release.validate_inspector_results(*payloads)
    assert not ok and errors


def test_parse_json_output_handles_leading_noise_and_rejects_invalid():
    assert release.parse_json_output('npm warn\n{"tools": []}\n') == {"tools": []}
    for text in ("command failed", "{invalid}", '[]'):
        with pytest.raises(ValueError, match="JSON"):
            release.parse_json_output(text)


@pytest.mark.parametrize("failure", [None, "exit", "invalid"])
def test_inspector_smoke_calls_and_report(payloads, monkeypatch, tmp_path, failure):
    key = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1/mcp/{key}"
    monkeypatch.setattr(release, "service", lambda: nullcontext(url))
    calls = []

    def external(command, *, timeout):
        assert timeout == 180
        assert command[:7] == ["npx", "-y", release.INSPECTOR_PACKAGE, "--cli", url, "--transport", "http"]
        i = len(calls)
        calls.append(command[7:])
        stdout = "invalid" if i == 2 and failure == "invalid" else json.dumps(payloads[i])
        rc = 1 if i == 2 and failure == "exit" else 0
        return CompletedProcess(command, rc, stdout, f"stderr {url}"), 1.0

    monkeypatch.setattr(release, "external", external)
    check = release.execute(tmp_path, "smoke", release.inspector_smoke)
    assert check["status"] == ("failed" if failure else "passed"), check
    assert check["reason"] and check["seconds"] == 5
    assert calls[0] == ["--method", "tools/list"]
    assert [args[3] for args in calls[1:]] == ["state", "turn", "turn", "state"]
    assert "from_user=true" in calls[2] and "from_user=false" in calls[3]
    assert "view=trips" in calls[4]
    report = (tmp_path / "smoke.txt").read_text()
    assert key not in report and report.count("stderr ") == 5


def test_main_require_l1_fails_on_not_verified_and_failed(tmp_path, monkeypatch, capsys):
    args = ["--out", str(tmp_path), "--skip", "codex"]
    monkeypatch.setattr(release.shutil, "which", lambda _: None)
    assert release.main(args) == 0
    assert release.main([*args, "--require-l1"]) == 1
    assert "npx" in capsys.readouterr().err
    monkeypatch.setattr(release.shutil, "which", lambda name: name)
    monkeypatch.setattr(release, "conformance", lambda _: (dict(status="passed"), ""))
    monkeypatch.setattr(release, "inspector_smoke", lambda: (dict(status="failed", reason="bad result"), ""))
    assert release.main([*args, "--require-l1"]) == 1
    assert release.main(args) == 1
    monkeypatch.setattr(release, "inspector_smoke", lambda: (dict(status="passed"), ""))
    for group in ("inspector", "conformance"):
        assert release.main([*args, "--skip", group, "--require-l1"]) == 1
        assert "skipped" in capsys.readouterr().err


def test_main_require_l1_passes_when_all_four_l1_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(release.shutil, "which", lambda name: name)
    monkeypatch.setattr(release, "conformance", lambda _: (dict(status="passed"), ""))
    monkeypatch.setattr(release, "inspector_smoke", lambda: (dict(status="passed"), ""))
    assert release.main(["--out", str(tmp_path), "--skip", "codex", "--require-l1"]) == 0
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["conformance_version"] == release.CONFORMANCE_VERSION
    assert result["inspector_version"] == release.INSPECTOR_VERSION
    assert {name for name, check in result["checks"].items() if check["status"] == "passed"} == {
        "conformance_server-initialize", "conformance_ping", "conformance_tools-list", "inspector_smoke",
    }


def test_report_records_commit_before_writing_inside_checkout(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "seed")
    monkeypatch.setattr(release, "REPO", tmp_path)
    out = tmp_path / "l1-report"
    assert release.main(["--out", str(out), "--skip", "codex", "--skip", "conformance"]) == 0
    assert json.loads((out / "result.json").read_text())["commit"] == git("rev-parse", "HEAD")
    assert release.source_commit(tmp_path).endswith("+dirty")


def test_npx_timeouts_leave_codex_budget_intact(monkeypatch, tmp_path, payloads):
    calls = []

    def run(command, **kwargs):
        calls.append((command[0], kwargs["timeout"]))
        stdout = json.dumps(payloads.pop(0)) if "--cli" in command else ""
        return CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(release, "service", lambda: nullcontext("http://localhost"))
    monkeypatch.setattr(release.subprocess, "run", run)
    release.conformance("ping")
    release.inspector_smoke()
    release.codex_message("http://localhost", "model", tmp_path, "hello")
    assert calls == [("npx", 180)] * 6 + [("codex", 900)]


def test_workflow_includes_mcp_l1_job():
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert "pytest" in jobs and "mcp-l1" in jobs
    job = jobs["mcp-l1"]
    assert not job.get("needs") and job["timeout-minutes"] == 15
    assert any(step.get("uses") == "actions/setup-node@v4" and step["with"]["node-version"] == "22"
               for step in job["steps"])
    assert any("scripts/release_check.py" in cmd and "--require-l1" in cmd and "--skip codex" in cmd
               for cmd in (step.get("run", "") for step in job["steps"]))
    assert any(step.get("if") == "always()" and "l1-report/result.json" in step.get("run", "")
               for step in job["steps"])

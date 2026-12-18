#!/usr/bin/env python3
"""Run release preflight checks against fresh, local, synthetic TripWright servers.

Each check seeds demo-coords on the clock its scenario writes in `now` (2030-06-10T20:30:00+02:00 when the scenario
writes none), starts an HTTP server on 127.0.0.1 with a random URL key, and stops it afterwards. Conformance invokes
``npx -y @modelcontextprotocol/conformance@0.1.16``. Inspector exercises tools over HTTP via npx.
Codex checks invoke the separately installed, already logged-in ``codex`` CLI (model gpt-6-luna by default).
Thus npx/network access and Codex login are prerequisites for those respective checks.

result.json separates passed, failed and not_verified checks and contains Codex
observations; each check's redacted raw output is in <check>.txt. Failures make the
exit code 1. With --require-l1, skipped or unavailable MCP checks also fail the run.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import httpx2
import yaml
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chat_host import REPO, seed_database, source_commit  # noqa: E402

CONFORMANCE_VERSION = "0.1.16"
CONFORMANCE_PACKAGE = f"@modelcontextprotocol/conformance@{CONFORMANCE_VERSION}"
CONFORMANCE_SCENARIOS = ("server-initialize", "ping", "tools-list")
INSPECTOR_VERSION = "2.19.0"
INSPECTOR_PACKAGE = f"@modelcontextprotocol/inspector@{INSPECTOR_VERSION}"
L1_CHECKS = tuple(f"conformance_{s}" for s in CONFORMANCE_SCENARIOS) + ("inspector_smoke",)
CODEX_SCENARIOS = ("s1_first_use_en", "s2_on_the_road_zh", "s3_change_and_remember_zh")
MOMENT = datetime.fromisoformat("2030-06-10T20:30:00+02:00")
SCENARIO_DIRECTORY = REPO / "scripts" / "chat_scenarios"


def redact(text: str) -> str:
    # Commands, nested JSON strings and percent-encoded URLs can all appear in CLI errors.
    slash = r"(?:\\*/|%2[fF])"
    return re.sub(rf"{slash}mcp{slash}[^\s\"'<>\\]+", "/mcp/***", text)


def write_json(path: Path, data) -> None:
    path.write_text(redact(json.dumps(data, ensure_ascii=False, indent=2)) + "\n", encoding="utf-8")

def parse_events(text: str) -> dict:
    observed = dict(thread_id=None, tools=[], successful_tools=[], tool_sequence=[], first_tool_is_turn=False,
                    web_searches=0, replies=[], reply="", usage=None)
    for line in text.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if data.get("type") == "thread.started":
            observed["thread_id"] = data.get("thread_id")
        elif data.get("type") == "turn.completed":
            observed["usage"] = data.get("usage")
        item = data.get("item") or {}
        if data.get("type") != "item.completed":
            continue
        if item.get("type") == "agent_message":
            reply = item.get("text") or ""
            observed["replies"].append(reply)
            observed["reply"] = reply
        elif item.get("type") == "web_search":
            observed["web_searches"] += 1
            observed["tool_sequence"].append("web_search")
        elif item.get("type") == "mcp_tool_call" and item.get("server") == "tripwright":
            tool = item.get("tool")
            observed["tools"].append(tool)
            observed["tool_sequence"].append(tool)
            result = item.get("result") or {}
            failed = item.get("error") or result.get("isError") or result.get("is_error")
            if item.get("status") in ("completed", "success") and not failed:
                observed["successful_tools"].append(tool)
    observed["first_tool_is_turn"] = bool(observed["tools"]) and observed["tools"][0] == "turn"
    return observed


def s1_passed(observed: dict) -> bool:
    reply = observed.get("reply") or ""
    return bool(observed.get("successful_tools")) and ("fjord-friends" in reply or "Fictional fjord friends" in reply)

def observation_view(observed: dict) -> dict:
    view = dict(observed)
    view["replies"] = [reply[:300] for reply in observed["replies"]]
    view["reply"] = (observed.get("reply") or "")[:300]
    return view


def load_scenario(stem: str) -> dict:
    return yaml.safe_load((SCENARIO_DIRECTORY / f"{stem}.yaml").read_text(encoding="utf-8"))


def moment_of(scenario: dict) -> datetime:
    """The server clock the scenario asks for; MOMENT when the scenario writes no `now`."""
    now = scenario.get("now")
    if not now:
        return MOMENT
    moment = datetime.fromisoformat(str(now))
    if moment.tzinfo is None:
        raise ValueError("scenario `now` needs a UTC offset, e.g. 2030-06-10T20:30:00+02:00")
    return moment


def service_environment(moment: datetime) -> dict:
    """The variables that pin the synthetic service's clock, from the check's own moment."""
    return dict(TRIPWRIGHT_PROVIDERS="synthetic", TRIPWRIGHT_NOW=moment.isoformat(),
                TRIPWRIGHT_NOW_SET_AT=str(time.time()))


@contextmanager
def service(moment: datetime = MOMENT):
    with tempfile.TemporaryDirectory(prefix="release-check-") as scratch:
        directory = Path(scratch)
        database = seed_database(directory, "local", moment, "demo-coords")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        key = secrets.token_urlsafe(32)
        environment = dict(os.environ, TRIPWRIGHT_URL_KEY=key, **service_environment(moment))
        process = subprocess.Popen([sys.executable, "-m", "tripwright.cli", "--db", str(database), "serve", "--http",
                                    "--host", "127.0.0.1", "--port", str(port)], cwd=REPO, env=environment,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            for _ in range(200):
                if process.poll() is not None:
                    raise RuntimeError("HTTP server exited: " + process.stderr.read())
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                raise RuntimeError("HTTP server did not start")
            yield f"http://127.0.0.1:{port}/mcp/{key}"
        finally:
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def external(command: list[str], cwd: Path | None = None, timeout: int = 900) -> tuple[subprocess.CompletedProcess, float]:
    started = time.monotonic()
    # npx otherwise saves the command line (including the local URL key) in npm debug logs.
    env = dict(os.environ, npm_config_logs_max="0") if command[0] == "npx" else None
    done = subprocess.run(command, cwd=cwd or REPO, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=timeout)
    return done, round(time.monotonic() - started, 2)


def conformance(scenario: str) -> tuple[dict, str]:
    with service() as url:
        command = ["npx", "-y", CONFORMANCE_PACKAGE, "server", "--url", url, "--scenario", scenario]
        done, seconds = external(command, timeout=180)
    raw = "$ " + " ".join(command) + "\n" + done.stdout + done.stderr
    status = "passed" if done.returncode == 0 else "failed"
    return dict(status=status, reason=f"exit code {done.returncode}", seconds=seconds), raw


def parse_json_output(raw: str) -> dict:
    """Ignore CLI notices before the first JSON object."""
    try:
        payload = json.loads(raw[raw.index("{"):])
    except ValueError as error:
        raise ValueError("expected an Inspector JSON object") from error
    return payload


def validate_inspector_results(tools_payload: dict, state_payload: dict, turn_user_payload: dict,
                               turn_nonuser_payload: dict, trips_payload: dict) -> tuple[bool, dict, list[str]]:
    errors = []
    tools = tools_payload.get("tools")
    count = len(tools) if isinstance(tools, list) else 0
    size = len(json.dumps({"tools": tools}, ensure_ascii=False).encode("utf-8"))
    if tools_payload.get("isError"):
        errors.append("tools/list: isError")
    if count != 7 or size > 20_000:
        errors.append(f"tools/list: expected 7 tools within 20000 bytes, got {count} in {size} bytes")

    def content(name, payload):
        if payload.get("isError"):
            errors.append(f"{name}: isError")
        data = payload.get("structuredContent")
        if not isinstance(data, dict):
            errors.append(f"{name}: expected structuredContent object")
            return {}
        return data

    if type(content("state", state_payload).get("number")) is not int:
        errors.append("state: expected integer number")
    next_step = content("user turn", turn_user_payload).get("next")
    if not isinstance(next_step, str) or not next_step.strip():
        errors.append("user turn: expected nonempty next")
    if (content("non-user turn", turn_nonuser_payload).get("ask") or []) != []:
        errors.append("non-user turn: expected no questions")
    if not isinstance(content("state(trips)", trips_payload).get("trips"), list):
        errors.append("state(trips): expected trips list")
    return not errors, dict(tools_count=count, tools_bytes=size), errors


def inspector_smoke() -> tuple[dict, str]:
    calls = [
        ("tools/list", []),
        ("state", ["--tool-name", "state"]),
        ("user turn", ["--tool-name", "turn", "--tool-arg", "text=Check trip status",
                       "--tool-arg", "scenario=status", "--tool-arg", "from_user=true"]),
        ("non-user turn", ["--tool-name", "turn", "--tool-arg", "text=[system wakeup] status sync",
                           "--tool-arg", "scenario=plan", "--tool-arg", "from_user=false"]),
        ("state(trips)", ["--tool-name", "state", "--tool-arg", "view=trips"]),
    ]
    outputs, raw, errors = [], [], []
    seconds = 0.0
    with service() as url:
        for name, args in calls:
            method = "tools/call" if args else "tools/list"
            command = ["npx", "-y", INSPECTOR_PACKAGE, "--cli", url, "--transport", "http", "--method", method, *args]
            done, elapsed = external(command, timeout=180)
            seconds += elapsed
            raw.extend(["$ " + " ".join(command), done.stdout, done.stderr])
            if done.returncode:
                errors.append(f"{name}: exit code {done.returncode}")
            try:
                outputs.append(parse_json_output(done.stdout))
            except ValueError as error:
                errors.append(f"{name}: {error}")
                outputs.append({})
    _, summary, issues = validate_inspector_results(*outputs)
    errors.extend(issues)
    return dict(status="failed" if errors else "passed",
                reason="; ".join(errors) or "all five Inspector calls passed",
                seconds=round(seconds, 2), **summary), "\n".join(raw)


async def state_number_async(url: str) -> int:
    async with httpx2.AsyncClient(timeout=60) as client:
        async with streamable_http_client(url, http_client=client) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                result = await session.call_tool("state", {})
                if result.is_error:
                    raise RuntimeError("state returned an error")
                return int(result.structured_content["number"])


def codex_message(url: str, model: str, cwd: Path, text: str, thread: str | None = None) -> tuple[dict, str]:
    # `--disable apps`: the logged-in account's own connectors (calendar, mail) stay out of the check (2026-11-12)
    config = f'mcp_servers.tripwright.url="{url}"'
    if thread:
        command = ["codex", "exec", "resume", thread, "-m", model, "--skip-git-repo-check", "--json", "--disable", "apps",
                   "-c", config, text]
    else:
        command = ["codex", "exec", "-m", model, "--skip-git-repo-check", "-C", str(cwd), "-s", "read-only",
                   "--json", "--disable", "apps", "-c", config, text]
    done, seconds = external(command, cwd)
    observed = parse_events(done.stdout)
    observed.update(seconds=seconds, exit_code=done.returncode)
    return observed, "$ " + " ".join(command) + "\n" + done.stdout + done.stderr


def codex_scenario(stem: str, model: str) -> tuple[dict, str]:
    scenario = load_scenario(stem)
    observations, raw_parts = [], []
    with service(moment_of(scenario)) as url, tempfile.TemporaryDirectory(prefix="codex-release-") as scratch:
        before = asyncio.run(state_number_async(url)) if stem.startswith("s3_") else None
        thread = None
        for text in scenario["messages"]:
            observed, raw = codex_message(url, model, Path(scratch), text, thread)
            observations.append(observed)
            raw_parts.append(raw)
            thread = thread or observed.get("thread_id")
            if observed["exit_code"] != 0:
                break
        successful = [tool for item in observations for tool in item["successful_tools"]]
        if stem.startswith("s3_") and len(observations) == 1 and observations[0]["exit_code"] == 0 and "commit" not in successful:
            observed, raw = codex_message(url, model, Path(scratch), "继续", thread)
            observations.append(observed)
            raw_parts.append(raw)
            successful = [tool for item in observations for tool in item["successful_tools"]]
        if stem.startswith("s1_"):
            passed = bool(observations) and observations[0]["exit_code"] == 0 and s1_passed(observations[0])
            reason = "requires exit 0, a successful TripWright call and fjord-friends or its title in the reply"
        elif stem.startswith("s2_"):
            passed = len(observations) == 2 and all(item["exit_code"] == 0 for item in observations)
            reason = "requires both messages to finish with exit code 0; tool choice is observational"
        else:
            after = asyncio.run(state_number_async(url))
            passed = "commit" in successful and after is not None and before is not None and after > before
            reason = f"requires successful commit and state version increase (before={before}, after={after})"
        if any(item["exit_code"] != 0 for item in observations):
            reason += "; Codex exit codes: " + str([item["exit_code"] for item in observations])
    return dict(status="passed" if passed else "failed", reason=reason,
                messages=[observation_view(item) for item in observations]), "\n".join(raw_parts)


def unavailable(out: Path, name: str, reason: str) -> dict:
    (out / f"{name}.txt").write_text(reason + "\n", encoding="utf-8")
    return dict(status="not_verified", reason=reason)


def execute(out: Path, name: str, callback) -> dict:
    try:
        check, raw = callback()
    except Exception as error:
        check, raw = dict(status="failed", reason=f"{type(error).__name__}: {error}"), f"{type(error).__name__}: {error}\n"
    (out / f"{name}.txt").write_text(redact(raw), encoding="utf-8")
    return check


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="gpt-6-luna")
    parser.add_argument("--skip", action="append", default=[], choices=("conformance", "inspector", "codex"),
                        help="repeat to skip multiple groups; conformance skips all npx checks")
    parser.add_argument("--require-l1", action="store_true", help="require all conformance and Inspector checks")
    arguments = parser.parse_args(argv)
    commit = source_commit(REPO)  # The report itself may create untracked files in this checkout.
    arguments.out.mkdir(parents=True, exist_ok=True)
    checks = {}
    # Keep --skip conformance usable on hosts that cannot run npx.
    for name in L1_CHECKS:
        if "conformance" in arguments.skip:
            checks[name] = unavailable(arguments.out, name, "skipped by --skip conformance")
        elif name == "inspector_smoke" and "inspector" in arguments.skip:
            checks[name] = unavailable(arguments.out, name, "skipped by --skip inspector")
        elif not shutil.which("npx"):
            checks[name] = unavailable(arguments.out, name, "npx not found")
        elif name == "inspector_smoke":
            checks[name] = execute(arguments.out, name, inspector_smoke)
        else:
            scenario = name.removeprefix("conformance_")
            checks[name] = execute(arguments.out, name, lambda scenario=scenario: conformance(scenario))
    for stem in CODEX_SCENARIOS:
        name = f"codex_{stem}"
        if "codex" in arguments.skip:
            checks[name] = unavailable(arguments.out, name, "skipped by --skip codex")
        elif not shutil.which("codex"):
            checks[name] = unavailable(arguments.out, name, "codex not found; Codex checks not verified")
        else:
            checks[name] = execute(arguments.out, name, lambda stem=stem: codex_scenario(stem, arguments.model))
    write_json(arguments.out / "result.json", dict(commit=commit, model=arguments.model,
               conformance_version=CONFORMANCE_VERSION, inspector_version=INSPECTOR_VERSION, checks=checks))
    for status, label in (("passed", "passed"), ("failed", "failed"), ("not_verified", "not verified")):
        print(label + ": " + (", ".join(name for name, check in checks.items() if check["status"] == status) or "none"))
    if arguments.require_l1:
        missing = [name for name in L1_CHECKS if checks[name]["status"] != "passed"]
        if missing:
            for name in missing:
                check = checks[name]
                reason = check.get("reason", check["status"])
                print(redact(f"Required L1 check {name} {check['status']}: {reason}"), file=sys.stderr)
            return 1
    return int(any(check["status"] == "failed" for check in checks.values()))

if __name__ == "__main__":
    sys.exit(main())

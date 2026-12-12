"""S4a: the steps of every message come from one source (core.yaml) and read the same in every entry.

An entry that has only the MCP server (豆包工作) reads the server instructions and what turn returns; Claude Code reads
CLAUDE.md (which imports AGENTS.md) and the skill; Codex reads AGENTS.md first. Each step is one action with a check
a tool result can show (td/apps-github.md 4.2, 5.3)."""
from __future__ import annotations

import re

import pytest

from tripwright.agents import server_instructions, user_repo_files
from tripwright.agents.__main__ import main
from tripwright.agents.assemble import (CORE, GENERATED, INSTRUCTIONS_LIMIT, AssembleError, build, core_step_lines, load_sources,
                                        parse_core)

MAIN = "skills/tripwright-main/SKILL.md"
WORKFLOW_PLACES = (MAIN, f"{GENERATED}/repo/AGENTS.init.md")


def test_server_instructions_hold_six_chat_rules_within_the_limit(sources):
    text = server_instructions()
    core = sources.core
    assert len(core.steps) == 6 and len(core.always) == 6
    assert all(f"\n{number}. {rule}" in text for number, rule in enumerate(core.always, 1))
    assert "Done when:" not in text and "second_part_due" not in text
    assert INSTRUCTIONS_LIMIT == 3600 and len(text.encode()) <= INSTRUCTIONS_LIMIT
    assert sum(bool(re.search(r"`turn`|commit|query result|first text|second heading|reply is complete", done))
               for _, done in core.steps) == 6


def test_the_build_refuses_instructions_over_the_limit_and_a_step_without_its_check(sources):
    long = sources.core.__class__(sources.core.intro, sources.core.steps,
                                  sources.core.always + ("Read every file. " * 300,), sources.core.read)
    with pytest.raises(AssembleError, match="over 3600"):
        build(sources.__class__(sources.roles, sources.single, sources.fragments, long, sources.agents_template))
    with pytest.raises(AssembleError, match="each one action and the check"):
        parse_core("intro: x\nsteps:\n  - do: Call turn.\nalways: []\nread: y\n")


def test_the_workflow_places_carry_the_same_steps(outputs, sources):
    lines = core_step_lines(sources.core)
    for path in WORKFLOW_PLACES:
        text = outputs[path]
        found = [text.index(line) for line in lines]
        assert found == sorted(found), path  # every step, in order
        assert all(f"- {rule}" in text for rule in sources.core.always), path
    # What init writes into a trip repository (CLAUDE.md imports it) and the generated host workflow.
    written = user_repo_files()["AGENTS.md"].decode()
    assert written.startswith("<!-- 由 tripwright init 生成") and all(line in written for line in lines)
    assert user_repo_files()["CLAUDE.md"] == b"@AGENTS.md\n"


def test_a_changed_step_reaches_every_place_only_through_the_build(checkout, capsys):
    core = checkout / CORE
    core.write_text(core.read_text(encoding="utf-8").replace('done: "`turn` returned."', 'done: "`turn` returned its result."'),
                    encoding="utf-8")
    # bad sample: the source moved and the outputs did not
    assert main(["build", "--check", "--root", str(checkout)]) == 1
    stale = capsys.readouterr().err
    assert all(f"{path}: differs from a fresh build" in stale for path in WORKFLOW_PLACES)
    # control: one build, and every place says the new check
    assert main(["build", "--root", str(checkout)]) == 0
    assert all("Done when: `turn` returned its result." in (checkout / path).read_text(encoding="utf-8") for path in WORKFLOW_PLACES)
    assert main(["build", "--check", "--root", str(checkout)]) == 0


def test_codex_is_told_to_spawn_the_researcher_and_no_entry_must_have_subagents(outputs):
    agents = outputs[f"{GENERATED}/repo/AGENTS.init.md"]
    assert "spawn `tripwright_researcher` for step 3" in agents
    for path in WORKFLOW_PLACES:
        assert "background `tripwright-researcher`" in outputs[path] and "no second turn was called" in outputs[path]
        assert not re.search(r"(?:searches|lookups) at once|in parallel|请并行", outputs[path]), path
    # the old line of the skill, which assumed searches side by side, is gone
    assert "several searches at once" not in outputs[MAIN]


def test_the_main_skill_did_not_grow(outputs):
    # S4a: 12,130 bytes before; the core steps replaced the skill's own steps and check section
    # S4h-b: 12,225 bytes, step 1's wait-for-the-tools sentence (a deliberate growth, pinned once)
    # 2026-11-13: 12,245 bytes, the turn-first rule says reading the plan needs only state (analysis item 19)
    # 2026-11-19 (round 4 review): 13,076 bytes, the road question with no first part opens with a short message before
    # any lookup and the answer comes before the save (baseline: 13 of 15 waited 4 to 19 minutes for their first text)
    # 2026-11-19 (round 4 review 3): 13,882 bytes, that short message must give one thing to act on, plan times are
    # archived and unchecked, the first message holds one part only, and every message is the answer itself
    # 2026-11-24: 14,166 bytes, a hit's `snippet` line is copied word for word with its source (user Q20; the rule had
    # been written only into fragments that no role includes)
    # 2026-12-12: 14,270 bytes, each price is looked up with a fare tool or page and recorded as a fare before it is
    # quoted (fare replays: about 50 fare-tool calls a build, no price recorded; the role saying it was never read)
    # 2026-12-12: 14,321 bytes, trivago for rooms and copy the recording's `cite` after the price (second fare build:
    # trivago called 0 times; about a third of the prices said where, when and with which link they were found)
    assert len(outputs[MAIN].encode()) <= 14321


def test_sources_load_the_core_from_the_checkout():
    assert load_sources().core.path == CORE


def test_the_small_requirements_the_user_said_before_are_in_the_guides(outputs):
    # G9 (analysis 2026-11-13): voice typing, unmentioned is no "no", cards and passes, one area a day, forecast, reminders
    from tripwright.agents.promises import PROMISES, promise_problems

    ids = {"voice-typed-words-are-asked", "unmentioned-is-no-no", "cards-and-passes-priced", "planning-days", "english-place-names"}
    chosen = tuple(promise for promise in PROMISES if promise.id in ids)
    assert {promise.id for promise in chosen} == ids and promise_problems(outputs, chosen) == []
    # bad sample: the single-agent page without the voice-typing line
    path = "skills/tripwright-main/references/single-agent.md"
    stripped = dict(outputs, **{path: outputs[path].replace("voice-typed message can mishear a word", "message")})
    assert any("voice-typed-words-are-asked" in problem for problem in promise_problems(stripped, chosen))

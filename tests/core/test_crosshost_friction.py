"""First-turn requests from hosts following the published role and tool descriptions."""
import re
from pathlib import Path

import pytest

from tripwright.agents import role_steps
from tripwright.ledger import Decision, Fact, PendingCheck

MAIN = Path(__file__).resolve().parents[2] / "skills/tripwright-main"


def test_main_only_sends_known_speakers():
    skill = (MAIN / "SKILL.md").read_bytes()
    assert len(skill) <= 14_299
    assert 'only when known from state (a person ID or name, never "user"/"我"; omit otherwise)' in skill.decode()


def test_records_reference_covers_required_fields():
    text = (MAIN / "references/records.md").read_text()
    assert "Required fields in changes" in text
    for part, model in MODELS.items():
        row = next(line for line in text.splitlines() if line.startswith(f"- `{part}`"))
        assert all(name in row for name, field in model.model_fields.items() if field.is_required())
    assert "YYYY-MM-DDTHH:MM:SS+HH:MM" in text


def test_role_accepts_the_published_reference_path_only():
    short = role_steps("tripwright-main/records.md")
    assert role_steps("tripwright-main/references/records.md") == short
    assert short["file"] == "records.md" and short["text"]
    for path in ("../SKILL.md", "sub/records.md", "nope.md", "references/records.md", ""):
        with pytest.raises(ValueError, match="Unknown file"):
            role_steps("tripwright-main/references/" + path)


MODELS = {"facts": Fact, "pending_checks": PendingCheck, "decisions": Decision}
BAD = {
    "facts": dict(key="note", text="test", quote="test"),
    "pending_checks": dict(text="Check?", due_at="2030-01-01T10:00:00+00:00"),
    "decisions": dict(question="Which?", options=["A", "B"], choice="A", key="test", quote="A"),
}


@pytest.mark.parametrize("part,missing,extra", [
    ("facts", ["value", "true_from", "invalidated_by"], ["quote"]),
    ("pending_checks", ["question", "responsible", "consequence", "alternative"], ["text"]),
    ("decisions", ["decided_by"], ["key", "quote"]),
])
@pytest.mark.parametrize("entry", ["turn", "propose"])
def test_shape_hint_preserves_field_errors(service, entry, part, missing, extra):
    changes = {part: [dict(BAD[part], subject=["*"], source={"event": "this"})]}
    if entry == "turn":
        result = service.turn("owner", "Test", record=changes)
        message = result["recorded"]["not_recorded"][0]["reason"]
        if part == "decisions":
            assert "send decisions with propose and commit" in message
        assert "Invalid record: " in message
        root = "record"
    else:
        turn = service.turn("owner", "Test")
        with pytest.raises(ValueError, match="Invalid changes: ") as caught:
            service.propose("owner", ctx_id=turn["ctx_id"], base_version=turn["base_version"], changes=changes)
        message, root = str(caught.value), "changes"
    for field in missing:
        assert f"{root}.{part}.0.{field} is required" in message
    for field in extra:
        assert f"{root}.{part}.0.{field} is not a known field" in message
    assert re.findall(r"Hint (\w+) shape:", message) == [part]
    hint = message.split("Hint ")[1]
    assert all(name in hint for name, field in MODELS[part].model_fields.items() if field.is_required())
    assert "source:{event}" in hint


def test_multiple_errors_give_one_hint_per_collection_in_error_order(service):
    turn = service.turn("owner", "Test")
    with pytest.raises(ValueError) as caught:
        service.propose("owner", ctx_id=turn["ctx_id"], base_version=turn["base_version"],
                        changes={"pending_checks": [{}], "facts": [{}, {}], "decisions": [{}]})
    assert re.findall(r"Hint (\w+) shape:", str(caught.value)) == ["facts", "decisions", "pending_checks"]


def test_new_trip_in_single_trip_mode(service):
    with pytest.raises(ValueError) as caught:
        service.turn("owner", "Test", new_trip="another")
    assert str(caught.value).startswith("Opening a new trip needs a trip repository (tripwright --repo <folder>)")
    assert "omit new_trip and continue in the active trip" in str(caught.value)

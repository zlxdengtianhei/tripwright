"""GuidancePack v1 loading and validation."""
from __future__ import annotations

import ast
import os
import re
import string
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

PACK_ID_RE = re.compile(r"^[a-z0-9._-]{3,64}$")
CARD_ID_RE = re.compile(r"^[a-z0-9_]{3,64}$")
TOPIC_KEY_RE = re.compile(r"^[a-z0-9_-]{2,32}$")
SLUG_RE = re.compile(r"^[a-z0-9-]{2,32}$")

DOMAINS = {"style", "verify", "reminder", "page", "system"}
SCOPES = {"session", "trip_local", "turn_only"}
CLUSTER_KINDS = {"module", "compare", "topic"}

MOMENT_SLOTS: dict[str, set[str]] = {
    "turn.system": {"turn.next"},
    "turn.opening": {"turn.next"},
    "turn.verify_todo": {"turn.after_first_part", "guidance.cards"},
    "turn.ask": {"turn.ask[].say", "turn.ask[].style_rule"},
    "turn.page_cue": {"turn.page_cue.text", "turn.after_first_part", "guidance.cards"},
    "propose.after_check": {"propose.tell_user.verify_triage", "guidance.cards"},
    "commit.after_publish": {"commit.tell_user.page_say", "guidance.cards"},
    "commit.closing": {"commit.tell_user.closing_check", "guidance.cards"},
}

MOMENT_SIGNALS: dict[str, dict[str, type]] = {
    "turn.system": {"from_user": bool, "channel": str},
    "turn.opening": {"from_user": bool, "has_first_part": bool, "has_fares": bool, "scenario": str},
    "turn.verify_todo": {"verify_todo_count": int, "urgent_72h_count": int},
    "turn.ask": {
        "ask_count": int,
        "what": str,
        "price": str,
        "source": str,
        "fetched_at": str,
        "deadline_clause": str,
        "default_choice": str,
    },
    "turn.page_cue": {
        "topic_cue_action": str,
        "hits": int,
        "topic_key": str,
        "topic_label": str,
        "fare_n": int,
        "slug": str,
        "kind": str,
        "zh": str,
        "en": str,
        "existing_url": str,
    },
    "propose.after_check": {"unverified_scanned": int, "scanned_ids": str, "canvas_refusal_count": int},
    "commit.after_publish": {"subpages_changed": int, "title_zh": str, "title_en": str, "subpage_url": str, "main_url": str, "nav_mounted": bool},
    "commit.closing": {"unverified_remaining": int, "subpages_changed": int},
}


class PackValidationError(ValueError):
    """A pack failed load-time validation; `errors` contains every problem found."""

    def __init__(self, errors: Iterable[str]):
        self.errors = list(errors)
        super().__init__("GuidancePack validation failed: " + "; ".join(self.errors))


@dataclass(frozen=True)
class Meta:
    schema_version: str
    pack_id: str
    pack_version: str
    owner: str
    max_dynamic_chars_per_turn: int
    max_cards_per_turn: int
    default_cooldown_turns: int
    low_adoption_min_sends: int = 20
    low_adoption_min_rate: float = 0.05
    low_adoption_window_days: int = 14


@dataclass(frozen=True)
class TopicCluster:
    topic_key: str
    default_slug: str
    kind: str
    title_zh: str
    title_en: str
    keywords_zh: tuple[str, ...] = ()
    keywords_en: tuple[str, ...] = ()
    fare_types: tuple[str, ...] = ()


@dataclass(frozen=True)
class TopicTrackerConfig:
    enabled: bool = True
    budget_min_fares: int = 3
    default_repeat_threshold: int = 2
    min_options_or_vars: int = 2
    window_turns: int = 20
    explicit_request_keywords_zh: tuple[str, ...] = ()
    explicit_request_keywords_en: tuple[str, ...] = ()
    clusters: tuple[TopicCluster, ...] = ()


@dataclass(frozen=True)
class Guards:
    forbidden_urging_words_zh: tuple[str, ...] = ()
    forbidden_urging_words_en: tuple[str, ...] = ()
    required_calm_ending_zh: str = "不改不用回"
    required_calm_ending_en: str = "No reply needed unless you want to change it."
    unverified_scan_regex: str = "没核|未核|待核|unchecked|unverified"
    unverified_scan_authority: str = "verify_ledger.py"


@dataclass(frozen=True)
class Card:
    id: str
    domain: str
    moments: tuple[str, ...]
    slot: str
    scope: str
    priority: int
    when: str
    max_chars: int
    max_chars_en: int
    cooldown_turns: int
    follow_signal: str
    vars: tuple[str, ...]
    template_zh: str
    template_en: str
    role_ref: str | None = None
    resource_uri: str | None = None
    retire_when: str | None = None
    when_ast: Any = field(default=None, repr=False, compare=False)
    native_owned: bool = False
    native_source: str | None = None


@dataclass(frozen=True)
class GuidancePack:
    meta: Meta
    static_refs: dict[str, Any]
    topic_tracker: TopicTrackerConfig
    guards: Guards
    cards: tuple[Card, ...]
    source_path: str | None = None

    @classmethod
    def empty(cls) -> "GuidancePack":
        return cls(
            meta=Meta("1.0", "tripwright.empty", "0", "tripwright", 600, 2, 5),
            static_refs={},
            topic_tracker=TopicTrackerConfig(enabled=False),
            guards=Guards(),
            cards=(),
            source_path=None,
        )


def default_pack_path() -> Path:
    return Path(__file__).resolve().parent / "packs" / "default.toml"


def configured_pack_path() -> Path:
    return Path(os.environ.get("TRIPWRIGHT_GUIDANCE_PACK", default_pack_path())).expanduser()


def load_pack(path: str | Path | None = None, *, allow_missing: bool = False) -> GuidancePack:
    """Load a pack. TRIPWRIGHT_GUIDANCE_PACK replaces the whole pack when it has [meta],
    or overlays individual cards by id when the file only carries [[card]] tables."""
    if path is not None:
        return _load_single_pack(Path(path).expanduser(), allow_missing=allow_missing)
    configured = os.environ.get("TRIPWRIGHT_GUIDANCE_PACK")
    if configured:
        override = Path(configured).expanduser()
        if not override.exists() and allow_missing:
            return GuidancePack.empty()
        return load_hot_pack(default_pack_path(), override, allow_missing=allow_missing)
    return _load_single_pack(default_pack_path(), allow_missing=allow_missing)


def _read_toml(source: Path, *, allow_missing: bool = False) -> dict[str, Any] | None:
    if not source.exists():
        if allow_missing:
            return None
        raise PackValidationError([f"pack file does not exist: {source}"])
    try:
        return tomllib.loads(source.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise PackValidationError([f"{source}: invalid TOML: {exc}"]) from exc


def _load_single_pack(source: Path, *, allow_missing: bool = False) -> GuidancePack:
    raw = _read_toml(source, allow_missing=allow_missing)
    if raw is None:
        return GuidancePack.empty()
    return validate_pack(raw, source=str(source))


def load_hot_pack(base_path: str | Path, override_path: str | Path, *, allow_missing: bool = False) -> GuidancePack:
    """Load the base pack and apply a hot-plug file: full replacement with [meta], or card-id overlay without it."""
    base = _load_single_pack(Path(base_path).expanduser(), allow_missing=allow_missing)
    override_file = Path(override_path).expanduser()
    raw = _read_toml(override_file, allow_missing=allow_missing)
    if raw is None:
        return base
    if "meta" in raw:
        return validate_pack(raw, source=str(override_file))
    cards = raw.get("card", raw.get("cards"))
    if not isinstance(cards, list) or not cards:
        raise PackValidationError([f"{override_file}: overlay needs [meta] for replacement or at least one [[card]] for card-id overlay"])
    overlay_raw = {
        "meta": {
            "schema_version": base.meta.schema_version,
            "pack_id": base.meta.pack_id,
            "pack_version": base.meta.pack_version,
            "owner": base.meta.owner,
            "max_dynamic_chars_per_turn": base.meta.max_dynamic_chars_per_turn,
            "max_cards_per_turn": base.meta.max_cards_per_turn,
            "default_cooldown_turns": base.meta.default_cooldown_turns,
            "low_adoption_min_sends": base.meta.low_adoption_min_sends,
            "low_adoption_min_rate": base.meta.low_adoption_min_rate,
            "low_adoption_window_days": base.meta.low_adoption_window_days,
        },
        "guards": raw.get("guards", {
            "forbidden_urging_words_zh": list(base.guards.forbidden_urging_words_zh),
            "forbidden_urging_words_en": list(base.guards.forbidden_urging_words_en),
            "required_calm_ending_zh": base.guards.required_calm_ending_zh,
            "required_calm_ending_en": base.guards.required_calm_ending_en,
            "unverified_scan_regex": base.guards.unverified_scan_regex,
            "unverified_scan_authority": base.guards.unverified_scan_authority,
        }),
        "card": cards,
    }
    if "static_refs" in raw:
        overlay_raw["static_refs"] = raw["static_refs"]
    if "topic_tracker" in raw:
        overlay_raw["topic_tracker"] = raw["topic_tracker"]
    override = validate_pack(overlay_raw, source=str(override_file))
    return merge_packs(base, override)


def merge_packs(base: GuidancePack, override: GuidancePack) -> GuidancePack:
    """Apply a hot-plug override pack: cards with the same id replace base cards; new ids append."""
    by_id = {card.id: card for card in base.cards}
    order = [card.id for card in base.cards]
    for card in override.cards:
        if card.id not in by_id:
            order.append(card.id)
        by_id[card.id] = card
    return GuidancePack(
        meta=override.meta,
        static_refs=override.static_refs or base.static_refs,
        topic_tracker=override.topic_tracker if override.topic_tracker.clusters else base.topic_tracker,
        guards=override.guards,
        cards=tuple(by_id[card_id] for card_id in order),
        source_path=override.source_path or base.source_path,
    )


def validate_pack(raw: dict[str, Any], *, source: str = "<memory>") -> GuidancePack:
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise PackValidationError([f"{source}: top level must be a TOML table"])

    meta_raw = raw.get("meta")
    if not isinstance(meta_raw, dict):
        errors.append("meta: required table is missing")
        meta_raw = {}
    meta = Meta(
        schema_version=str(meta_raw.get("schema_version", "")),
        pack_id=str(meta_raw.get("pack_id", "")),
        pack_version=str(meta_raw.get("pack_version", "")),
        owner=str(meta_raw.get("owner", "")),
        max_dynamic_chars_per_turn=_int(meta_raw.get("max_dynamic_chars_per_turn"), errors, "meta.max_dynamic_chars_per_turn"),
        max_cards_per_turn=_int(meta_raw.get("max_cards_per_turn"), errors, "meta.max_cards_per_turn"),
        default_cooldown_turns=_int(meta_raw.get("default_cooldown_turns"), errors, "meta.default_cooldown_turns"),
        low_adoption_min_sends=_int(meta_raw.get("low_adoption_min_sends", 20), errors, "meta.low_adoption_min_sends"),
        low_adoption_min_rate=_float(meta_raw.get("low_adoption_min_rate", 0.05), errors, "meta.low_adoption_min_rate"),
        low_adoption_window_days=_int(meta_raw.get("low_adoption_window_days", 14), errors, "meta.low_adoption_window_days"),
    )
    if meta.schema_version != "1.0":
        errors.append('meta.schema_version: must be "1.0"')
    if not PACK_ID_RE.fullmatch(meta.pack_id):
        errors.append("meta.pack_id: must match ^[a-z0-9._-]{3,64}$")
    if not meta.pack_version:
        errors.append("meta.pack_version: required")
    if not (0 < meta.max_dynamic_chars_per_turn <= 600):
        errors.append("meta.max_dynamic_chars_per_turn: must be >0 and <=600")
    if not (0 < meta.max_cards_per_turn <= 2):
        errors.append("meta.max_cards_per_turn: must be >0 and <=2")
    if meta.default_cooldown_turns < 0:
        errors.append("meta.default_cooldown_turns: must be >=0")

    guards_raw = raw.get("guards") or {}
    if not isinstance(guards_raw, dict):
        errors.append("guards: must be a table")
        guards_raw = {}
    authority = guards_raw.get("unverified_scan_authority", Guards.unverified_scan_authority)
    if not isinstance(authority, str):
        errors.append("guards.unverified_scan_authority: must be a string")
    guards = Guards(
        unverified_scan_authority=authority,
        forbidden_urging_words_zh=_str_tuple(guards_raw.get("forbidden_urging_words_zh", []), errors, "guards.forbidden_urging_words_zh"),
        forbidden_urging_words_en=_str_tuple(guards_raw.get("forbidden_urging_words_en", []), errors, "guards.forbidden_urging_words_en"),
        required_calm_ending_zh=str(guards_raw.get("required_calm_ending_zh", "不改不用回")),
        required_calm_ending_en=str(guards_raw.get("required_calm_ending_en", "No reply needed unless you want to change it.")),
        unverified_scan_regex=str(guards_raw.get("unverified_scan_regex", "没核|未核|待核|unchecked|unverified")),
    )

    topic = _parse_topic_tracker(raw.get("topic_tracker") or {}, errors)

    cards_raw = raw.get("card")
    if cards_raw is None and "cards" in raw:
        cards_raw = raw.get("cards")
    if not isinstance(cards_raw, list) or not cards_raw:
        errors.append("card: at least one [[card]] table is required")
        cards_raw = []

    cards: list[Card] = []
    seen: set[str] = set()
    for index, card_raw in enumerate(cards_raw):
        label = f"card[{index}]"
        if not isinstance(card_raw, dict):
            errors.append(f"{label}: must be a table")
            continue
        card_id = str(card_raw.get("id", ""))
        if card_id:
            label = f"card {card_id}"
        if not CARD_ID_RE.fullmatch(card_id):
            errors.append(f"{label}.id: must match ^[a-z0-9_]{{3,64}}$")
        elif card_id in seen:
            errors.append(f"{label}.id: duplicate card id")
        seen.add(card_id)

        moments_raw = card_raw.get("moment")
        if isinstance(moments_raw, str):
            moments = (moments_raw,)
        elif isinstance(moments_raw, list) and all(isinstance(item, str) for item in moments_raw):
            moments = tuple(moments_raw)
        else:
            moments = ()
            errors.append(f"{label}.moment: must be a list of moment names")
        if not moments:
            errors.append(f"{label}.moment: at least one moment is required")
        for moment in moments:
            if moment not in MOMENT_SLOTS:
                errors.append(f"{label}.moment: unknown moment {moment!r}")

        domain = str(card_raw.get("domain", ""))
        if domain not in DOMAINS:
            errors.append(f"{label}.domain: unknown domain {domain!r}")
        slot = str(card_raw.get("slot", ""))
        valid_slots = set.intersection(*(MOMENT_SLOTS.get(moment, set()) for moment in moments)) if moments else set()
        if slot not in valid_slots:
            errors.append(f"{label}.slot: {slot!r} is not valid for moment(s) {', '.join(moments) or '<none>'}")
        scope = str(card_raw.get("scope", "trip_local"))
        if scope not in SCOPES:
            errors.append(f"{label}.scope: unknown scope {scope!r}")
        priority = _int(card_raw.get("priority", 50), errors, f"{label}.priority")
        if not 1 <= priority <= 100:
            errors.append(f"{label}.priority: must be in 1..100")
        max_chars = _int(card_raw.get("max_chars"), errors, f"{label}.max_chars")
        if not 0 < max_chars <= 600:
            errors.append(f"{label}.max_chars: must be >0 and <=600")
        max_chars_en = _int(card_raw.get("max_chars_en", min(600, round(max_chars * 1.8))), errors, f"{label}.max_chars_en")
        if not 0 < max_chars_en <= 600:
            errors.append(f"{label}.max_chars_en: must be >0 and <=600")
        cooldown = _int(card_raw.get("cooldown_turns", meta.default_cooldown_turns), errors, f"{label}.cooldown_turns")
        if cooldown < 0:
            errors.append(f"{label}.cooldown_turns: must be >=0")

        when = card_raw.get("when")
        if not isinstance(when, str) or not when.strip():
            errors.append(f"{label}.when: required non-empty predicate")
            when = "false"
        allowed_names = set.intersection(*(set(MOMENT_SIGNALS.get(moment, {})) for moment in moments)) if moments else set()
        try:
            when_ast = compile_when(when, allowed_names)
        except PackValidationError as exc:
            when_ast = compile_when("false", set())
            errors.extend(f"{label}.when: {error}" for error in exc.errors)

        if "vars" not in card_raw:
            errors.append(f"{label}.vars: required list; use [] when the template has no placeholders")
        vars_tuple = _str_tuple(card_raw.get("vars", []), errors, f"{label}.vars")
        declared = set(vars_tuple)
        if len(declared) != len(vars_tuple):
            errors.append(f"{label}.vars: duplicate variable name")
        template_zh = card_raw.get("template_zh")
        template_en = card_raw.get("template_en")
        if not isinstance(template_zh, str) or not template_zh.strip():
            errors.append(f"{label}.template_zh: required non-empty template")
            template_zh = ""
        if not isinstance(template_en, str) or not template_en.strip():
            errors.append(f"{label}.template_en: required non-empty template")
            template_en = ""
        for lang, template, limit in (("zh", template_zh, max_chars), ("en", template_en, max_chars_en)):
            placeholders, template_errors = template_placeholders(template, label, lang)
            errors.extend(template_errors)
            for name in placeholders:
                if name not in declared:
                    errors.append(f"{label}.template_{lang}: placeholder {name!r} is not declared in vars")
                if name not in allowed_names:
                    errors.append(f"{label}.template_{lang}: placeholder {name!r} is not exposed at moment(s) {', '.join(moments)}")
            sample = sample_values(placeholders, allowed_names, moments)
            try:
                rendered = safe_format(template, sample)
            except (KeyError, ValueError) as exc:
                errors.append(f"{label}.template_{lang}: cannot render sample placeholders: {exc}")
            else:
                if len(rendered) > limit:
                    errors.append(f"{label}.template_{lang}: rendered sample is {len(rendered)} chars, over limit {limit}")

        if slot == "turn.ask[].say" or domain == "reminder":
            scan_zh = _without_quoted_examples(template_zh) if slot == "turn.ask[].style_rule" else template_zh
            scan_en = _without_quoted_examples(template_en) if slot == "turn.ask[].style_rule" else template_en
            for word in guards.forbidden_urging_words_zh:
                if word and word in scan_zh:
                    errors.append(f"{label}.template_zh: forbidden urging word {word!r}")
            lowered = scan_en.casefold()
            for word in guards.forbidden_urging_words_en:
                if word and word.casefold() in lowered:
                    errors.append(f"{label}.template_en: forbidden urging word {word!r}")

        follow_signal = str(card_raw.get("follow_signal", ""))
        if not follow_signal:
            errors.append(f"{label}.follow_signal: required; use 'none' when not measured")
        elif not _valid_follow_signal(follow_signal):
            errors.append(f"{label}.follow_signal: must be none, tool:<name>[.<arg>], guard:<name> or output:<name>")

        native_owned = card_raw.get("native_owned", False)
        if not isinstance(native_owned, bool):
            errors.append(f"{label}.native_owned: must be a boolean")
        native_source = card_raw.get("native_source")
        if native_source is not None and not isinstance(native_source, str):
            errors.append(f"{label}.native_source: must be a string")

        cards.append(Card(
            id=card_id,
            native_owned=native_owned,
            native_source=native_source,
            domain=domain,
            moments=moments,
            slot=slot,
            scope=scope,
            priority=priority,
            when=when,
            max_chars=max_chars,
            max_chars_en=max_chars_en,
            cooldown_turns=cooldown,
            role_ref=_optional_str(card_raw.get("role_ref")),
            resource_uri=_optional_str(card_raw.get("resource_uri")),
            follow_signal=follow_signal,
            vars=vars_tuple,
            template_zh=template_zh,
            template_en=template_en,
            retire_when=_optional_str(card_raw.get("retire_when")),
            when_ast=when_ast,
        ))

    if errors:
        raise PackValidationError(errors)
    static_refs = raw.get("static_refs") or {}
    if not isinstance(static_refs, dict):
        raise PackValidationError(["static_refs: must be a table"])
    return GuidancePack(meta=meta, static_refs=static_refs, topic_tracker=topic, guards=guards, cards=tuple(cards), source_path=source)


def _parse_topic_tracker(raw: dict[str, Any], errors: list[str]) -> TopicTrackerConfig:
    if not isinstance(raw, dict):
        errors.append("topic_tracker: must be a table")
        return TopicTrackerConfig(enabled=False)
    clusters: list[TopicCluster] = []
    keys: set[str] = set()
    slugs: set[str] = set()
    for index, item in enumerate(raw.get("cluster", []) or []):
        label = f"topic_tracker.cluster[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label}: must be a table")
            continue
        key = str(item.get("topic_key", ""))
        slug = str(item.get("default_slug", ""))
        kind = str(item.get("kind", ""))
        if not TOPIC_KEY_RE.fullmatch(key):
            errors.append(f"{label}.topic_key: must match ^[a-z0-9_-]{{2,32}}$")
        elif key in keys:
            errors.append(f"{label}.topic_key: duplicate topic key")
        if not SLUG_RE.fullmatch(slug):
            errors.append(f"{label}.default_slug: must match ^[a-z0-9-]{{2,32}}$")
        elif slug in slugs:
            errors.append(f"{label}.default_slug: duplicate slug")
        if kind not in CLUSTER_KINDS:
            errors.append(f"{label}.kind: must be module, compare or topic")
        keys.add(key)
        slugs.add(slug)
        clusters.append(TopicCluster(
            topic_key=key,
            default_slug=slug,
            kind=kind,
            title_zh=str(item.get("title_zh", "")),
            title_en=str(item.get("title_en", "")),
            keywords_zh=_str_tuple(item.get("keywords_zh", []), errors, f"{label}.keywords_zh"),
            keywords_en=_str_tuple(item.get("keywords_en", []), errors, f"{label}.keywords_en"),
            fare_types=_str_tuple(item.get("fare_types", []), errors, f"{label}.fare_types"),
        ))
    return TopicTrackerConfig(
        enabled=bool(raw.get("enabled", True)),
        budget_min_fares=_int(raw.get("budget_min_fares", 3), errors, "topic_tracker.budget_min_fares"),
        default_repeat_threshold=_int(raw.get("default_repeat_threshold", 2), errors, "topic_tracker.default_repeat_threshold"),
        min_options_or_vars=_int(raw.get("min_options_or_vars", 2), errors, "topic_tracker.min_options_or_vars"),
        window_turns=_int(raw.get("window_turns", 20), errors, "topic_tracker.window_turns"),
        explicit_request_keywords_zh=_str_tuple(raw.get("explicit_request_keywords_zh", []), errors, "topic_tracker.explicit_request_keywords_zh"),
        explicit_request_keywords_en=_str_tuple(raw.get("explicit_request_keywords_en", []), errors, "topic_tracker.explicit_request_keywords_en"),
        clusters=tuple(clusters),
    )


def compile_when(expression: str, allowed_names: set[str]) -> ast.AST:
    """Compile the frozen predicate subset without ever using Python eval."""
    errors: list[str] = []
    source = re.sub(r"\btrue\b", "True", expression)
    source = re.sub(r"\bfalse\b", "False", source)
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as exc:
        raise PackValidationError([f"syntax error: {exc.msg}"]) from exc

    allowed_nodes = (
        ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.Compare,
        ast.Name, ast.Load, ast.Constant, ast.List, ast.Eq, ast.NotEq, ast.Lt, ast.LtE,
        ast.Gt, ast.GtE, ast.In, ast.NotIn,
    )
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            errors.append(f"operator or syntax {type(node).__name__} is not allowed")
        if isinstance(node, ast.Name) and node.id not in allowed_names and node.id not in {"True", "False"}:
            errors.append(f"unknown signal variable {node.id!r}")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (bool, int, str)):
            errors.append(f"literal {node.value!r} is not allowed")
        if isinstance(node, ast.List):
            for element in node.elts:
                if not isinstance(element, ast.Constant) or not isinstance(element.value, (bool, int, str)):
                    errors.append("lists may contain only simple string, integer or boolean literals")
    if errors:
        raise PackValidationError(errors)
    return tree


def eval_when(tree: ast.AST, signals: dict[str, Any]) -> bool:
    """Evaluate a predicate tree produced by compile_when."""
    def value(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return value(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return signals.get(node.id)
        if isinstance(node, ast.List):
            return [value(element) for element in node.elts]
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                result = True
                for item in node.values:
                    result = value(item)
                    if not result:
                        return result
                return result
            result = False
            for item in node.values:
                result = value(item)
                if result:
                    return result
            return result
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not value(node.operand)
        if isinstance(node, ast.Compare):
            left = value(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = value(comparator)
                try:
                    if isinstance(op, ast.Eq):
                        ok = left == right
                    elif isinstance(op, ast.NotEq):
                        ok = left != right
                    elif isinstance(op, ast.Lt):
                        ok = left < right
                    elif isinstance(op, ast.LtE):
                        ok = left <= right
                    elif isinstance(op, ast.Gt):
                        ok = left > right
                    elif isinstance(op, ast.GtE):
                        ok = left >= right
                    elif isinstance(op, ast.In):
                        ok = left in right
                    elif isinstance(op, ast.NotIn):
                        ok = left not in right
                    else:
                        raise ValueError("operator not allowed")
                except TypeError:
                    ok = False
                if not ok:
                    return False
                left = right
            return True
        raise ValueError(f"operator or syntax {type(node).__name__} is not allowed")

    return bool(value(tree))


def template_placeholders(template: str, label: str, lang: str) -> tuple[set[str], list[str]]:
    names: set[str] = set()
    errors: list[str] = []
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        return names, [f"{label}.template_{lang}: malformed braces: {exc}"]
    for _, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if not field_name:
            errors.append(f"{label}.template_{lang}: empty positional placeholder is not allowed")
            continue
        if not field_name.isidentifier() or "." in field_name or "[" in field_name or "]" in field_name:
            errors.append(f"{label}.template_{lang}: placeholder {field_name!r} uses forbidden attribute or index access")
            continue
        if conversion is not None:
            errors.append(f"{label}.template_{lang}: conversions are not allowed in {field_name!r}")
        if "{" in format_spec or "}" in format_spec:
            errors.append(f"{label}.template_{lang}: nested format fields are not allowed in {field_name!r}")
        names.add(field_name)
    return names, errors


def sample_values(names: set[str], allowed_names: set[str], moments: tuple[str, ...]) -> dict[str, Any]:
    types: dict[str, type] = {}
    for moment in moments:
        types.update(MOMENT_SIGNALS.get(moment, {}))
    values: dict[str, Any] = {}
    for name in names | set(allowed_names):
        kind = types.get(name, str)
        if kind is bool:
            values[name] = True
        elif kind is int:
            values[name] = 2
        else:
            values[name] = "sample"
    return values


class _Missing(dict):
    def __missing__(self, key):
        return ""


def safe_format(template: str, values: dict[str, Any]) -> str:
    return string.Formatter().vformat(template, (), _Missing(values))


def _int(value: Any, errors: list[str], label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append(f"{label}: must be an integer")
        return 0
    return value


def _float(value: Any, errors: list[str], label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"{label}: must be a number")
        return 0.0
    return float(value)


def _str_tuple(value: Any, errors: list[str], label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        errors.append(f"{label}: must be a list of strings")
        return ()
    return tuple(value)


def _without_quoted_examples(template: str) -> str:
    return re.sub(r"[“\"]([^”\"]+)[”\"]", "", template)


def _valid_follow_signal(value: str) -> bool:
    if value == "none":
        return True
    return bool(re.fullmatch(r"(?:tool|guard|output):[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?", value))


def _optional_str(value: Any) -> str | None:
    return str(value) if value is not None else None

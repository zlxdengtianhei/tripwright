"""Runtime routing of validated GuidancePack cards."""
from __future__ import annotations

import inspect
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, MutableMapping

from tripwright.guidance.pack import Card, GuidancePack, eval_when, load_pack, safe_format


@dataclass(frozen=True)
class RenderedCard:
    id: str
    slot: str
    text: str
    lang: str
    chars: int
    priority: int
    follow_signal: str
    role_ref: str | None = None
    resource_uri: str | None = None


@dataclass(frozen=True)
class GuidanceDispatch:
    cards: tuple[RenderedCard, ...]
    slots: dict[str, Any]
    role_refs: tuple[str, ...]
    telemetry_events: tuple[dict[str, Any], ...]


@dataclass
class TelemetryEvent:
    seq: int
    owner: str
    trip_id: str
    session_id: str
    card_id: str
    moment: str
    chars: int
    ts: float
    follow_signal: str
    followed: bool = False
    follow_deadline_seq: int = 0

    def public(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "trip_id": self.trip_id,
            "session_id": self.session_id,
            "card_id": self.card_id,
            "moment": self.moment,
            "chars": self.chars,
            "ts": self.ts,
            "followed": self.followed,
        }


@dataclass(frozen=True)
class CardTelemetry:
    card_id: str
    sends: int
    followed: int
    adoption_rate: float
    low_adoption: bool


def _format_calm_reminder(template: str, signals: dict[str, Any], language: str, limit: int) -> str:
    """Compose the default v1 phrases before interpolation so signal text stays literal."""
    en = language == "en"
    citation = " ({source}, checked {fetched_at})" if en else "（{source}，{fetched_at} 查）"
    if citation not in template:  # A replacement pack can supply its own wording.
        return safe_format(template, signals)

    fields = ("what", "price", "source", "fetched_at", "deadline_clause", "default_choice")
    values = signals.copy()
    for key in fields:
        value = signals.get(key)
        values[key] = str(value).strip() if value is not None else ""
    if not values["what"]:
        values["what"] = "This item" if en else "这项安排"

    parts = []
    if values["source"]:
        parts.append("{source}")
    if values["fetched_at"]:
        parts.append("checked {fetched_at}" if en else "{fetched_at} 查")
    source = (", " if en else "，").join(parts)
    clause = f" ({source})" if en else f"（{source}）"
    template = template.replace(citation, clause if parts else "")
    if not values["price"]:
        template = template.replace(" is currently {price}" if en else "现价 {price}", "")
    if not values["default_choice"]:
        if en:
            template = template.replace("Kept as '{default_choice}'", "Keeping the current plan")
        else:
            template = template.replace("“{default_choice}”排", "现有安排留着")
    if en and values["deadline_clause"] and not values["deadline_clause"].startswith((",", ";", ".")):
        values["deadline_clause"] = " " + values["deadline_clause"]

    # Shorten oversized values before the router's hard cap can cut off the calm ending.
    text = safe_format(template, values)
    if len(text) > limit:
        for key in sorted(fields, key=lambda k: len(values[k]), reverse=True):
            keep = max(0, len(values[key]) - (len(text) - limit) - 1)
            values[key] = values[key][:keep].rstrip() + "…"
            text = safe_format(template, values)
            if len(text) <= limit:
                break
    return text


class GuidanceRouter:
    """Evaluate cards at one lifecycle moment, with silence, cooldown and dynamic-size budgets."""

    def __init__(
        self,
        pack: GuidancePack | None = None,
        *,
        pack_path: str | None = None,
        role_provider: Callable[[str, str], Any] | None = None,
        history_state: MutableMapping[str, int] | None = None,
    ):
        self.pack = pack if pack is not None else load_pack(pack_path, allow_missing=True)
        self.role_provider = role_provider
        self.history: MutableMapping[str, int] = history_state if history_state is not None else {}
        self._events: list[TelemetryEvent] = []
        self._seq = 0
        self._tool_seq = 0
        self._lock = threading.RLock()

    def evaluate(
        self,
        moment: str,
        scope: str,
        signals: dict[str, Any],
        lang: str,
        turn_no: int,
        history_state: MutableMapping[str, int] | None = None,
        *,
        skip_native_owned: bool = False,
    ) -> GuidanceDispatch:
        """Set skip_native_owned when the host already supplies the marked cards' slots."""
        language = "en" if str(lang).lower().startswith("en") else "zh"
        history = history_state if history_state is not None else self.history
        candidates = []
        for card in self.pack.cards:
            if moment not in card.moments or (skip_native_owned and card.native_owned):
                continue
            try:
                matched = eval_when(card.when_ast, signals)
            except (ValueError, TypeError):
                matched = False
            if matched:
                candidates.append(card)
        candidates.sort(key=lambda card: (card.priority, card.id))

        selected: list[RenderedCard] = []
        native_used: set[str] = set()
        dynamic_chars = 0
        dynamic_count = 0
        for card in candidates:
            if self._cooling_down(card, scope, signals, turn_no, history):
                continue
            rendered = self._render(card, signals, language)
            if card.slot == "guidance.cards":
                if dynamic_count >= self.pack.meta.max_cards_per_turn:
                    continue
                if dynamic_chars + rendered.chars > self.pack.meta.max_dynamic_chars_per_turn:
                    continue
                dynamic_chars += rendered.chars
                dynamic_count += 1
            else:
                if card.slot in native_used:
                    continue
                native_used.add(card.slot)
            selected.append(rendered)
            self._mark_sent(card, scope, signals, turn_no, history)

        slots: dict[str, Any] = {}
        general: list[str] = []
        for rendered in selected:
            if rendered.slot == "guidance.cards":
                general.append(rendered.text)
            else:
                slots[rendered.slot] = rendered.text
        if general:
            slots["guidance.cards"] = general

        telemetry = [self._record_delivery(card, moment, signals) for card in selected]
        role_refs = tuple(dict.fromkeys(rendered.role_ref for rendered in selected if rendered.role_ref))
        return GuidanceDispatch(cards=tuple(selected), slots=slots, role_refs=role_refs, telemetry_events=tuple(telemetry))

    def get_role_doc(self, role_ref: str, lang: str = "zh") -> dict[str, Any]:
        """Read a long role document through the same model-controlled state(view="role") channel."""
        resolved = self._resolve_role_ref(role_ref)
        if self.role_provider is not None:
            language = "en" if str(lang).lower().startswith("en") else "zh"
            try:
                parameters = list(inspect.signature(self.role_provider).parameters.values())
                positional = [item for item in parameters if item.kind in (item.POSITIONAL_ONLY, item.POSITIONAL_OR_KEYWORD)]
                variadic = any(item.kind == item.VAR_POSITIONAL for item in parameters)
            except (TypeError, ValueError):
                positional, variadic = [None, None], False
            if variadic or len(positional) >= 2:
                value = self.role_provider(resolved, language)
            else:
                value = self.role_provider(resolved)
        else:
            from pathlib import Path
            from tripwright import agents

            try:
                value = agents.role_steps(resolved)
            except Exception:
                doc_name = Path(resolved).name
                if not doc_name.endswith(".md"):
                    doc_name += ".md"
                bundled = Path(__file__).resolve().parent / "role_docs" / doc_name
                if bundled.is_file():
                    value = {"role": resolved, "text": bundled.read_text(encoding="utf-8")}
                else:
                    raise
        if isinstance(value, str):
            payload = {"text": value}
        else:
            payload = dict(value)
        payload.setdefault("role", resolved)
        payload["state_call"] = f'state(view="role", role="{resolved}")'
        return payload

    def record_follow(self, owner: str, session_id: str, tool_name: str, args_summary: dict[str, Any] | None = None) -> int:
        """Attribute a later tool call to unfollowed cards sent within the next three tool calls."""
        with self._lock:
            self._seq += 1
            self._tool_seq += 1
            marked = 0
            for event in self._events:
                if event.followed or self._tool_seq > event.follow_deadline_seq:
                    continue
                if owner and event.owner and event.owner != owner:
                    continue
                if session_id and event.session_id and event.session_id != session_id:
                    continue
                if not event.follow_signal.startswith("tool:"):
                    continue
                parts = event.follow_signal[5:].split(".")
                if parts[0] != tool_name:
                    continue
                if len(parts) > 1:
                    args = args_summary or {}
                    needle = parts[1]
                    if needle not in args and needle not in {str(value) for value in args.values()}:
                        continue
                event.followed = True
                marked += 1
            return marked

    def record_guard(self, owner: str, session_id: str, guard_name: str, *, passed: bool = True) -> int:
        return self._record_named(owner, session_id, "guard:" + guard_name, passed)

    def record_output_probe(self, owner: str, session_id: str, probe: str, *, passed: bool = True) -> int:
        return self._record_named(owner, session_id, "output:" + probe, passed)

    def stats(self, since_days: int | None = None) -> list[CardTelemetry]:
        window_days = self.pack.meta.low_adoption_window_days if since_days is None else since_days
        cutoff = time.time() - window_days * 86400
        grouped: dict[str, list[TelemetryEvent]] = {}
        with self._lock:
            events = [event for event in self._events if event.ts >= cutoff]
        for event in events:
            grouped.setdefault(event.card_id, []).append(event)
        out: list[CardTelemetry] = []
        for card_id, rows in sorted(grouped.items()):
            sends = len(rows)
            followed = sum(1 for row in rows if row.followed)
            rate = followed / sends if sends else 0.0
            low = sends >= self.pack.meta.low_adoption_min_sends and rate < self.pack.meta.low_adoption_min_rate
            out.append(CardTelemetry(card_id=card_id, sends=sends, followed=followed, adoption_rate=rate, low_adoption=low))
        return out

    def _record_named(self, owner: str, session_id: str, signal: str, passed: bool) -> int:
        if not passed:
            return 0
        with self._lock:
            marked = 0
            for event in self._events:
                if event.followed or event.follow_signal != signal:
                    continue
                if owner and event.owner and event.owner != owner:
                    continue
                if session_id and event.session_id and event.session_id != session_id:
                    continue
                event.followed = True
                marked += 1
            return marked

    def _render(self, card: Card, signals: dict[str, Any], language: str) -> RenderedCard:
        template = card.template_en if language == "en" else card.template_zh
        limit = card.max_chars_en if language == "en" else card.max_chars
        if card.id == "m6_page_cue_create" and int(signals.get("hits") or 0) <= 0:
            if language == "en":
                prefix = "User asked about '{topic_label}' #{hits} times ({fare_n} fares stored)"
                auto = "Trip has {fare_n} fares stored for '{topic_label}'"
            else:
                prefix = "用户第 {hits} 次问到“{topic_label}”（已存 {fare_n} 条价格证据）"
                auto = "行程已存 {fare_n} 条价格证据，尚未建“{topic_label}”"
            if template.startswith(prefix):
                template = auto + template[len(prefix):]
        elif card.id == "m6_page_cue_update" and not signals.get("en"):
            signals = dict(signals, en=signals.get("zh") or "")
        elif card.id == "m7_commit_page_say" and not signals.get("title_en"):
            signals = dict(signals, title_en=signals.get("title_zh") or "")
        if card.id == "m5_calm_reminder_say":
            text = _format_calm_reminder(template, signals, language, limit)
        else:
            text = safe_format(template, signals)
        if len(text) > limit:
            text = text[:limit]
        return RenderedCard(
            id=card.id,
            slot=card.slot,
            text=text,
            lang=language,
            chars=len(text),
            priority=card.priority,
            follow_signal=card.follow_signal,
            role_ref=card.role_ref,
            resource_uri=card.resource_uri,
        )

    def _cooldown_key(self, card: Card, scope: str, signals: dict[str, Any]) -> str:
        owner = str(signals.get("owner", ""))
        trip_id = str(signals.get("trip_id", ""))
        session_id = str(signals.get("session_id", ""))
        if card.scope == "trip_local":
            namespace = (owner, trip_id)
        elif card.scope == "session":
            namespace = (owner, session_id)
        else:
            namespace = (owner, trip_id, session_id)
        return "|".join((card.id, card.scope, str(scope), *namespace))

    def _cooling_down(self, card: Card, scope: str, signals: dict[str, Any], turn_no: int, history: MutableMapping[str, int]) -> bool:
        if card.cooldown_turns <= 0:
            return False
        last = history.get(self._cooldown_key(card, scope, signals))
        return last is not None and turn_no - last < card.cooldown_turns

    def _mark_sent(self, card: Card, scope: str, signals: dict[str, Any], turn_no: int, history: MutableMapping[str, int]) -> None:
        history[self._cooldown_key(card, scope, signals)] = turn_no

    def _record_delivery(self, rendered: RenderedCard, moment: str, signals: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            event = TelemetryEvent(
                seq=self._seq,
                owner=str(signals.get("owner", "")),
                trip_id=str(signals.get("trip_id", "")),
                session_id=str(signals.get("session_id", "")),
                card_id=rendered.id,
                moment=moment,
                chars=rendered.chars,
                ts=time.time(),
                follow_signal=rendered.follow_signal,
                follow_deadline_seq=self._tool_seq + 3,
            )
            self._events.append(event)
            return event.public()

    def _resolve_role_ref(self, role_ref: str) -> str:
        role_docs = (self.pack.static_refs.get("role_docs") or {}) if isinstance(self.pack.static_refs, dict) else {}
        return str(role_docs.get(role_ref, role_ref))

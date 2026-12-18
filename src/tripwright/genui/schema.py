"""Low-friction PageDoc v1 Pydantic models for Agent-authored semantic pages.

Agents emit concise, domain-level PageDoc declarations (human-readable arithmetic
formulas + semantic blocks) instead of deep hand-written JSON-UI trees. The platform
compiler validates against the verified ledger and deterministically emits three-plane
zero-eval render IR and multi-target static/app payloads.
"""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Union
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}[a-z0-9]$")
IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# A2UI v1.0 Decoupled Branding: reject raw visual styling keys from AI specs.
FORBIDDEN_STYLE_KEYS: frozenset[str] = frozenset({
    "color", "backgroundColor", "background", "fontSize", "fontFamily",
    "borderRadius", "boxShadow", "shadow", "style", "css", "className", "hex",
})


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _reject_branding_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            bad = FORBIDDEN_STYLE_KEYS.intersection(data.keys())
            if bad:
                names = ", ".join(sorted(bad))
                raise ValueError(
                    f"Decoupled Branding violation: raw visual style field(s) {names} are forbidden; "
                    "use semantic tone ('neutral'|'positive'|'warning') instead"
                )
        return data


class Bilingual(_StrictModel):
    zh: str
    en: str

    @model_validator(mode="before")
    @classmethod
    def _coerce_str(cls, data: Any) -> Any:
        if isinstance(data, str):
            text = data.strip()
            return {"zh": text, "en": text}
        if isinstance(data, dict):
            zh = str(data.get("zh") or data.get("en") or "").strip()
            en = str(data.get("en") or data.get("zh") or "").strip()
            return {"zh": zh, "en": en}
        return data

    @field_validator("zh", "en")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("Bilingual text must not be empty")
        return text


BilingualText = Annotated[Bilingual, Field(description="String or {zh, en} bilingual label")]


def bilingual(value: str | Bilingual | dict[str, str] | None) -> dict[str, str] | None:
    if value is None:
        return None
    if isinstance(value, Bilingual):
        return {"zh": value.zh, "en": value.en}
    if isinstance(value, dict):
        coerced = Bilingual.model_validate(value)
        return {"zh": coerced.zh, "en": coerced.en}
    coerced = Bilingual.model_validate(str(value))
    return {"zh": coerced.zh, "en": coerced.en}


class ControlOption(_StrictModel):
    value: int | str
    label: BilingualText
    fare_id: str | None = None
    assumption_key: str | None = None
    assumption: bool = False
    amount_minor: int | None = Field(default=None, ge=0)


class ControlSpec(_StrictModel):
    key: str
    label: BilingualText
    type: Literal["number", "slider", "select", "toggle", "day_override"] = "number"
    default: int | bool | str
    min: int | None = None
    max: int | None = None
    step: int = Field(default=1, ge=1)
    unit: str | None = None
    options: list[ControlOption] = Field(default_factory=list)
    day: str | None = None

    @field_validator("key")
    @classmethod
    def _valid_key(cls, value: str) -> str:
        if not IDENT_RE.fullmatch(value):
            raise ValueError(f"Control key {value!r} must match ^[a-z][a-z0-9_]{{0,47}}$")
        return value

    @field_validator("day")
    @classmethod
    def _valid_day(cls, value: str | None) -> str | None:
        if value is not None and not DATE_RE.fullmatch(value):
            raise ValueError(f"Control day {value!r} must be YYYY-MM-DD")
        return value


class AssumptionSpec(_StrictModel):
    label: BilingualText
    amount_minor: int = Field(ge=0)
    currency: str = "EUR"
    note: BilingualText | None = None
    assumption: Literal[True] = True


class DayOption(_StrictModel):
    id: str
    label: BilingualText
    fare_id: str | None = None
    assumption_key: str | None = None
    assumption: bool = False
    amount_minor: int | None = Field(default=None, ge=0)
    currency: str | None = None


class DailyDefaultItem(_StrictModel):
    """R-18 per-day flexible default row: supports per-day override, 'Modified' badge, and per-day reset."""
    day: str
    label: BilingualText
    control_key: str
    default_option: str
    options: list[DayOption] = Field(min_length=1)

    @field_validator("control_key")
    @classmethod
    def _valid_control_key(cls, value: str) -> str:
        if not IDENT_RE.fullmatch(value):
            raise ValueError(f"Daily default control_key {value!r} must match ^[a-z][a-z0-9_]{{0,47}}$")
        return value

    @model_validator(mode="after")
    def _default_exists(self) -> "DailyDefaultItem":
        ids = {opt.id for opt in self.options}
        if self.default_option not in ids:
            raise ValueError(f"default_option {self.default_option!r} not in options {sorted(ids)}")
        return self


class BudgetLine(_StrictModel):
    label: BilingualText
    fare_id: str | None = None
    formula_ref: str | None = None
    assumption_key: str | None = None
    assumption: bool = False
    amount_minor: int | None = Field(default=None, ge=0)
    currency: str | None = None
    note: BilingualText | None = None


class BudgetScenario(_StrictModel):
    id: str
    label: BilingualText
    formula_ref: str
    highlight: bool = False
    badge: BilingualText | None = None
    fare_ids: list[str] = Field(default_factory=list)
    breakdown: list[BudgetLine] = Field(default_factory=list)


class BudgetCalcBlock(_StrictModel):
    type: Literal["budget_calc"] = "budget_calc"
    title: BilingualText | None = None
    currency: str | None = None
    scenarios: list[BudgetScenario] = Field(min_length=1)
    daily_defaults: list[DailyDefaultItem] = Field(default_factory=list)
    show_reset_controls: bool = True
    winner_mode: Literal["lowest", "highest", "none"] = "lowest"


class AssumptionPrice(_StrictModel):
    amount_minor: int = Field(ge=0)
    currency: str = "EUR"
    assumption: Literal[True] = True
    note: BilingualText | None = None


class SpotCard(_StrictModel):
    id: str
    name: str
    area: str
    entry_fare_id: str | None = None
    entry_assumption: AssumptionPrice | None = None
    rental_fare_id: str | None = None
    rental_assumption: AssumptionPrice | None = None
    hours_evidence_id: str | None = None
    hours_text: str | None = None
    transit: BilingualText | None = None
    highlights: list[BilingualText] = Field(default_factory=list)
    recommended: bool = False
    recommend_reason: BilingualText | None = None
    url: str | None = None
    price_text: str | None = None  # Inspected by SpecLedgerGuard to catch unverified bare prices.

    @field_validator("url")
    @classmethod
    def _safe_url(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        parsed = urlparse(value.strip())
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"SpotCard url must be http(s), got {value!r}")
        return value.strip()


class SpotCardsBlock(_StrictModel):
    type: Literal["spot_cards"] = "spot_cards"
    title: BilingualText | None = None
    topic_tag: str | None = None
    cards: list[SpotCard] = Field(min_length=1)


class TableColumn(_StrictModel):
    key: str
    label: BilingualText


class TableCellRef(_StrictModel):
    fare_id: str | None = None
    evidence_id: str | None = None
    formula_ref: str | None = None
    assumption_key: str | None = None
    assumption: bool = False
    amount_minor: int | None = Field(default=None, ge=0)
    currency: str | None = None
    text: BilingualText | None = None


TableCellValue = Union[str, TableCellRef]


class TableRow(_StrictModel):
    id: str
    label: BilingualText
    cells: dict[str, TableCellValue]
    recommended: bool = False


class ComparisonTableBlock(_StrictModel):
    type: Literal["comparison_table"] = "comparison_table"
    title: BilingualText | None = None
    columns: list[TableColumn] = Field(min_length=1)
    rows: list[TableRow] = Field(min_length=1)


class MatrixCriterion(_StrictModel):
    key: str
    label: BilingualText
    weight: int = Field(default=1, ge=1, le=10)


class MatrixOption(_StrictModel):
    id: str
    label: BilingualText
    scores: dict[str, int]
    summary: BilingualText | None = None
    fare_ids: list[str] = Field(default_factory=list)
    recommended: bool = False


class DecisionMatrixBlock(_StrictModel):
    type: Literal["decision_matrix"] = "decision_matrix"
    title: BilingualText | None = None
    criteria: list[MatrixCriterion] = Field(min_length=1)
    options: list[MatrixOption] = Field(min_length=1)


class EvidenceGraphBlock(_StrictModel):
    type: Literal["evidence_graph"] = "evidence_graph"
    title: BilingualText | None = None
    include_unverified_gaps: bool = True
    hide_ai_process: bool = True
    graph: dict[str, Any] | None = None


class MarkdownNoteBlock(_StrictModel):
    type: Literal["markdown_note"] = "markdown_note"
    title: BilingualText | None = None
    body: BilingualText
    tone: Literal["neutral", "positive", "warning"] = "neutral"


SemanticBlock = Annotated[
    Union[
        BudgetCalcBlock,
        SpotCardsBlock,
        ComparisonTableBlock,
        DecisionMatrixBlock,
        EvidenceGraphBlock,
        MarkdownNoteBlock,
    ],
    Field(discriminator="type"),
]


class PageDoc(_StrictModel):
    """Low-friction Agent-authored page declaration (PageDoc v1)."""
    schema_version: Literal["pagedoc/v1"] = "pagedoc/v1"
    slug: str
    kind: Literal["module", "topic", "graph"] = "topic"
    title: BilingualText | None = None
    pin_nav: bool = True
    placement: Literal["nav", "home_slot", "drawer"] = "nav"
    day: str | None = None
    topic_key: str | None = None
    triggered_by: Literal["default_module", "user_request", "frequent_topic"] = "user_request"
    public_share: bool = True
    summary: BilingualText | None = None
    controls: list[ControlSpec] = Field(default_factory=list)
    assumptions: dict[str, AssumptionSpec] = Field(default_factory=dict)
    formulas: dict[str, str] = Field(default_factory=dict)
    blocks: list[SemanticBlock] = Field(default_factory=list)
    delete: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            raw = dict(data)
            if raw.get("kind") in ("compare", "comparison"):
                raw["kind"] = "topic"
            return raw
        return data

    @field_validator("slug")
    @classmethod
    def _valid_slug(cls, value: str) -> str:
        if not SLUG_RE.fullmatch(value):
            raise ValueError(f"PageDoc slug {value!r} must match ^[a-z0-9][a-z0-9-]{{0,30}}[a-z0-9]$ (2-32 chars)")
        return value

    @field_validator("day")
    @classmethod
    def _valid_day(cls, value: str | None) -> str | None:
        if value is not None and not DATE_RE.fullmatch(value):
            raise ValueError(f"PageDoc day {value!r} must be YYYY-MM-DD")
        return value

    @field_validator("formulas")
    @classmethod
    def _valid_formula_keys(cls, value: dict[str, str]) -> dict[str, str]:
        for name in value:
            if not IDENT_RE.fullmatch(name):
                raise ValueError(f"Formula name {name!r} must match ^[a-z][a-z0-9_]{{0,47}}$")
        return value

    @model_validator(mode="after")
    def _require_title_unless_delete(self) -> "PageDoc":
        if not self.delete and self.title is None:
            raise ValueError("PageDoc requires title unless delete=True")
        return self

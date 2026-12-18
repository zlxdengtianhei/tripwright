"""Low-friction Format C (Markdown + Typed Fenced Directives) and YAML frontend parser.

Accepts either:
  - Format C: Markdown prose interleaved with fenced `:::block{key="val"} ... :::` directives
    (and optional YAML frontmatter `--- ... ---`), supporting fault isolation per block and
    inline `:fare[fare_id]` ledger tokens.
  - Format B2: Pure YAML `PageDoc v1` string.
  - Format B1: Standard JSON string or `dict` / `PageDoc`.

All formats deterministically normalize into `PageDoc` and feed the exact same
`SpecLedgerGuard` + zero-eval AST `compile_pagedoc()` pipeline.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml

from tripwright.genui.schema import PageDoc

_FENCE_OPEN_RE = re.compile(r"^:::([a-z][a-z0-9_]*)(?:\{([^}]*)\})?\s*$")
_ATTR_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\']+))')
_INLINE_FARE_RE = re.compile(r":fare\[([a-zA-Z0-9_.-]+)\]")
_CONTROL_CALL_RE = re.compile(r"^([a-z_]+)\((.*)\)$")


@dataclass
class DirectiveParseResult:
    doc: PageDoc
    source_format: str
    skipped_blocks: list[dict[str, str]] = field(default_factory=list)


def _parse_attrs(raw: str | None) -> dict[str, str]:
    if not raw or not raw.strip():
        return {}
    out: dict[str, str] = {}
    for m in _ATTR_RE.finditer(raw):
        key = m.group(1)
        val = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else m.group(4))
        out[key] = val
    return out


def _coerce_scalar(val: str) -> Any:
    low = val.strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if re.fullmatch(r"-?\d+", val.strip()):
        return int(val.strip())
    return val.strip()


def _parse_control_entry(key: str, spec: Any) -> dict[str, Any]:
    if isinstance(spec, dict):
        d = dict(spec)
        d.setdefault("key", key)
        if d.get("type") == "stepper":
            d["type"] = "number"
        return d
    text = str(spec).strip()
    m = _CONTROL_CALL_RE.match(text)
    if not m:
        return {"key": key, "label": key, "type": "number", "default": _coerce_scalar(text)}
    kind = m.group(1)
    ctype = {"stepper": "number", "number": "number", "slider": "slider", "toggle": "toggle", "select": "select"}.get(kind, "number")
    args = [p.strip() for p in m.group(2).split(",") if p.strip()]
    label = key
    ctrl: dict[str, Any] = {"key": key, "type": ctype}
    for idx, part in enumerate(args):
        if "=" in part:
            ak, av = part.split("=", 1)
            ctrl[ak.strip()] = _coerce_scalar(av)
        elif idx == 0:
            label = part.strip("\"'")
    ctrl.setdefault("label", label)
    ctrl.setdefault("default", False if ctype == "toggle" else 1)
    return ctrl


def _parse_budget_body(attrs: dict[str, str], body: str, controls: list[dict], assumptions: dict[str, dict], formulas: dict[str, str]) -> dict[str, Any]:
    section = ""
    scenarios: list[dict[str, Any]] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line in ("controls:", "assumptions:", "formulas:", "options:", "scenarios:"):
            section = line[:-1]
            continue
        if section == "controls" and ":" in line:
            k, v = line.split(":", 1)
            controls.append(_parse_control_entry(k.strip(), v.strip()))
        elif section == "assumptions" and ":" in line:
            k, v = line.split(":", 1)
            val_part, _, note_part = v.partition("#")
            assumptions[k.strip()] = {
                "label": (note_part.strip() or k.strip()),
                "amount_minor": int(val_part.strip()),
                "currency": attrs.get("currency", "EUR"),
                "assumption": True,
            }
        elif section == "formulas":
            if "=" in line:
                k, v = line.split("=", 1)
                formulas[k.strip()] = v.strip()
            elif ":" in line:
                k, v = line.split(":", 1)
                formulas[k.strip()] = v.strip()
        elif section in ("options", "scenarios") and line.startswith("-"):
            parts = [p.strip() for p in line[1:].split("|")]
            if len(parts) >= 2:
                label, fref = parts[0], parts[1]
                sid = re.sub(r"[^a-z0-9_]+", "_", fref.lower()).strip("_") or f"sc_{len(scenarios) + 1}"
                sc: dict[str, Any] = {"id": sid, "label": label, "formula_ref": fref}
                if len(parts) >= 3 and parts[2]:
                    sc["badge"] = parts[2]
                scenarios.append(sc)
    block: dict[str, Any] = {
        "type": "budget_calc",
        "currency": attrs.get("currency", "EUR"),
        "scenarios": scenarios,
    }
    if attrs.get("title"):
        block["title"] = attrs["title"]
    return block


def _parse_table_body(attrs: dict[str, str], body: str) -> dict[str, Any]:
    data = yaml.safe_load(body)
    if not isinstance(data, dict) or "columns" not in data or "rows" not in data:
        raise ValueError("comparison_table directive requires YAML dict with 'columns' and 'rows'")
    block: dict[str, Any] = {"type": "comparison_table", "columns": data["columns"], "rows": data["rows"]}
    if attrs.get("title"):
        block["title"] = attrs["title"]
    return block


def parse_markdown_directives(raw_text: str) -> DirectiveParseResult:
    """Parse Format C (Markdown + `:::` typed fenced directives) into a PageDoc with per-block fault isolation."""
    text = raw_text.lstrip("\ufeff")
    meta: dict[str, Any] = {}
    body_text = text
    if text.startswith("---\n") or text.startswith("---\r\n"):
        parts = re.split(r"^---\s*$", text, maxsplit=2, flags=re.M)
        if len(parts) == 3:
            loaded = yaml.safe_load(parts[1]) or {}
            if isinstance(loaded, dict):
                meta = loaded
            body_text = parts[2].lstrip("\r\n")

    lines = body_text.splitlines()
    blocks: list[dict[str, Any]] = []
    pending_spots: list[dict[str, Any]] = []
    prose_buf: list[str] = []
    controls: list[dict[str, Any]] = list(meta.get("controls") or [])
    assumptions: dict[str, dict[str, Any]] = dict(meta.get("assumptions") or {})
    formulas: dict[str, str] = dict(meta.get("formulas") or {})
    skipped: list[dict[str, str]] = []

    def flush_prose() -> None:
        chunk = "\n".join(prose_buf).strip()
        prose_buf.clear()
        if chunk:
            blocks.append({"type": "markdown_note", "body": chunk})

    def flush_spots() -> None:
        if pending_spots:
            blocks.append({"type": "spot_cards", "cards": list(pending_spots)})
            pending_spots.clear()

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if line.startswith(":::"):
            m = _FENCE_OPEN_RE.match(line)
            block_lines: list[str] = []
            idx += 1
            closed = False
            while idx < len(lines):
                if lines[idx].strip() == ":::":
                    closed = True
                    idx += 1
                    break
                block_lines.append(lines[idx])
                idx += 1
            if not m or not closed:
                skipped.append({"directive": line[:60], "reason": "malformed or unclosed ::: directive fence"})
                continue
            dtype, raw_attrs = m.group(1), m.group(2)
            # Detect broken/unbalanced brace in directive header for fault isolation
            if "{" in line and "}" not in line:
                skipped.append({"directive": line[:60], "reason": "unclosed attribute brace"})
                continue
            attrs = _parse_attrs(raw_attrs)
            inner = "\n".join(block_lines).strip()
            try:
                flush_prose()
                if dtype == "spot_card":
                    name = attrs.get("name")
                    if not name:
                        raise ValueError("spot_card requires name attribute")
                    cid = attrs.get("id") or re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")
                    card: dict[str, Any] = {
                        "id": cid,
                        "name": name,
                        "area": attrs.get("area") or attrs.get("district") or "Local",
                    }
                    if attrs.get("entry") or attrs.get("entry_fare_id"):
                        card["entry_fare_id"] = attrs.get("entry") or attrs.get("entry_fare_id")
                    if attrs.get("rental") or attrs.get("shoe") or attrs.get("rental_fare_id"):
                        card["rental_fare_id"] = attrs.get("rental") or attrs.get("shoe") or attrs.get("rental_fare_id")
                    if attrs.get("hours") or attrs.get("hours_evidence_id"):
                        card["hours_evidence_id"] = attrs.get("hours") or attrs.get("hours_evidence_id")
                    if attrs.get("transit"):
                        card["transit"] = attrs["transit"]
                    if attrs.get("recommended", "").lower() == "true" or attrs.get("badge"):
                        card["recommended"] = attrs.get("recommended", "").lower() == "true"
                    if attrs.get("badge"):
                        card["recommend_reason"] = attrs["badge"]
                    if inner:
                        card["highlights"] = [ln.lstrip("-• ").strip() for ln in inner.splitlines() if ln.strip()]
                    pending_spots.append(card)
                elif dtype == "budget_calc":
                    flush_spots()
                    blocks.append(_parse_budget_body(attrs, inner, controls, assumptions, formulas))
                elif dtype == "comparison_table":
                    flush_spots()
                    blocks.append(_parse_table_body(attrs, inner))
                elif dtype == "evidence_graph":
                    flush_spots()
                    gb: dict[str, Any] = {"type": "evidence_graph"}
                    if attrs.get("title"):
                        gb["title"] = attrs["title"]
                    blocks.append(gb)
                else:
                    raise ValueError(f"unsupported directive type {dtype!r}")
            except Exception as exc:  # noqa: BLE001 - isolate bad block so remaining blocks survive
                skipped.append({"directive": dtype, "reason": str(exc)})
            continue
        if pending_spots and line.strip():
            flush_spots()
        prose_buf.append(line)
        idx += 1

    flush_prose()
    flush_spots()

    doc_dict: dict[str, Any] = {
        "slug": meta.get("slug", "topic-page"),
        "kind": meta.get("kind", "topic"),
        "title": meta.get("title", "Topic Page"),
        "pin_nav": bool(meta.get("pin_nav", True)),
        "controls": controls,
        "assumptions": assumptions,
        "formulas": formulas,
        "blocks": blocks,
    }
    if meta.get("summary"):
        doc_dict["summary"] = meta["summary"]
    if meta.get("topic_key"):
        doc_dict["topic_key"] = meta["topic_key"]

    return DirectiveParseResult(doc=PageDoc.model_validate(doc_dict), source_format="markdown_directives", skipped_blocks=skipped)


def parse_canvas_any(raw_input: PageDoc | dict[str, Any] | str) -> DirectiveParseResult:
    """Dual-entry parser supporting PageDoc, JSON dict/str, YAML PageDoc, or Format C Markdown Directives."""
    if isinstance(raw_input, PageDoc):
        return DirectiveParseResult(doc=raw_input, source_format="pagedoc")
    if isinstance(raw_input, dict):
        return DirectiveParseResult(doc=PageDoc.model_validate(raw_input), source_format="pagedoc_dict")
    if isinstance(raw_input, str):
        stripped = raw_input.lstrip()
        if "\n:::" in stripped or stripped.startswith(":::") or (stripped.startswith("---") and "\n---" in stripped[3:]):
            return parse_markdown_directives(stripped)
        loaded = yaml.safe_load(stripped)
        if not isinstance(loaded, dict):
            raise ValueError("Canvas YAML/JSON input must deserialize to a mapping object")
        fmt = "pagedoc_json" if stripped.startswith("{") else "pagedoc_yaml"
        return DirectiveParseResult(doc=PageDoc.model_validate(loaded), source_format=fmt)
    raise TypeError(f"Unsupported canvas input type: {type(raw_input).__name__}")


def strip_verified_inline_refs(text: str) -> str:
    """Remove `:fare[fare_id]` verified ledger references before scanning free prose for bare prices."""
    return _INLINE_FARE_RE.sub("", text)


def extract_inline_fare_refs(text: str) -> list[str]:
    return _INLINE_FARE_RE.findall(text or "")

"""TripWright GenUI: two-layer low-friction PageDoc v1 semantic page compiler."""
from __future__ import annotations

from tripwright.genui.compiler import CanvasGuardError, CompiledPage, compile_canvas_any, compile_pagedoc
from tripwright.genui.directives import DirectiveParseResult, parse_canvas_any, parse_markdown_directives
from tripwright.genui.evidence_graph import build_evidence_graph
from tripwright.genui.expr import (
    JSON_AST_SPEC,
    MAX_AST_DEPTH,
    OPERATORS,
    FormulaDepthError,
    FormulaError,
    FormulaEvalError,
    FormulaSyntaxError,
    ast_constants,
    ast_depth,
    ast_variables,
    bind_ast,
    eval_ast,
    parse_formula,
)
from tripwright.genui.guard import GuardRefusal, GuardResult, LedgerFare, PriceLedger, SpecLedgerGuard
from tripwright.genui.schema import PageDoc

__all__ = [
    "CanvasGuardError",
    "CompiledPage",
    "FormulaDepthError",
    "FormulaError",
    "FormulaEvalError",
    "FormulaSyntaxError",
    "GuardRefusal",
    "GuardResult",
    "JSON_AST_SPEC",
    "LedgerFare",
    "MAX_AST_DEPTH",
    "OPERATORS",
    "PageDoc",
    "PriceLedger",
    "SpecLedgerGuard",
    "ast_constants",
    "ast_depth",
    "ast_variables",
    "bind_ast",
    "build_evidence_graph",
    "compile_pagedoc",
    "eval_ast",
    "parse_formula",
]

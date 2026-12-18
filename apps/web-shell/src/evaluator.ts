/**
 * TripWright zero-eval integer-cent evaluator (TypeScript port, cent-for-cent
 * parity with the Python 12-operator JSON-AST evaluator in genui/expr.py and
 * the embedded <12 KB island runtime in site/islands.py).
 *
 * Hard guarantees:
 * - Zero eval / zero new Function / zero floating-point drift: every value is
 *   a safe integer in minor units (cents), checked at every step.
 * - 12 operators only: add, sub, mul, roundDiv, ceilDiv, min, max, if, eq,
 *   gte, and, or. Leaves: $const, $var, $fare, $control, $assumption, $formula.
 * - Depth cap 24, integer overflow guard (2^53-1), formula cycle detection,
 *   division by zero evaluates to 0 (never throws for /0).
 */

export const MAX_DEPTH = 24
export const MAX_SAFE_INT = 9007199254740991 // 2**53 - 1, exact JS safe-integer parity

export const OPERATORS: readonly string[] = [
  'add', 'sub', 'mul', 'roundDiv', 'ceilDiv', 'min', 'max', 'if', 'eq', 'gte', 'and', 'or',
]

const OPERATOR_SET: ReadonlySet<string> = new Set(OPERATORS)

const LEAF_KEYS: readonly string[] = ['$var', '$fare', '$control', '$assumption']

/** Error thrown for invalid ASTs, missing variables, cycles, overflow or depth overflow. */
export class FormulaError extends Error {
  code: 'eval' | 'depth'
  constructor(message: string, code: 'eval' | 'depth' = 'eval') {
    super(message)
    this.name = 'FormulaError'
    this.code = code
  }
}

export type AstNode = {
  [key: string]: unknown
}

export type Env = Record<string, number | boolean>

function chk(value: unknown): number {
  if (typeof value === 'boolean') return value ? 1 : 0
  if (typeof value !== 'number' || !Number.isInteger(value)) {
    throw new FormulaError(`Expected integer, got ${value === null ? 'null' : typeof value}`)
  }
  if (Math.abs(value) > MAX_SAFE_INT) {
    throw new FormulaError(`Integer overflow: |${value}| exceeds safe bound ${MAX_SAFE_INT}`)
  }
  return value
}

/** Symmetric half-away-from-zero rounded integer division (islands.py rdiv). */
function roundDiv(a: number, b: number): number {
  if (b === 0) return 0
  const neg = a < 0 !== b < 0
  const qa = Math.abs(a)
  const qb = Math.abs(b)
  const q = Math.floor(qa / qb)
  const r = qa % qb
  const res = r * 2 >= qb ? q + 1 : q
  return chk(neg && res !== 0 ? -res : res)
}

/** Mathematical ceiling integer division, sign-symmetric (islands.py cdiv). */
function ceilDiv(a: number, b: number): number {
  if (b === 0) return 0
  const qa = Math.abs(a)
  const qb = Math.abs(b)
  // Adding qb - 1 before division could exceed the safe-integer range.
  const q = Math.floor(qa / qb)
  if ((a >= 0) === (b > 0)) return chk(q + (qa % qb === 0 ? 0 : 1))
  return q === 0 ? 0 : -q
}

/**
 * Evaluate a compiled 12-operator JSON-AST strictly in integer cents.
 * Mirrors Python eval_ast(node, env, formulas, max_depth, _depth, _seen).
 */
export function evalAst(
  node: AstNode,
  env: Env,
  formulas?: Record<string, AstNode>,
  maxDepth: number = MAX_DEPTH,
  depth: number = 1,
  seen: ReadonlySet<string> = new Set(),
): number {
  if (depth > maxDepth) {
    throw new FormulaError(`AST evaluation depth exceeds maximum ${maxDepth}`, 'depth')
  }
  if (node === null || typeof node !== 'object' || Array.isArray(node)) {
    throw new FormulaError('AST node must be an object')
  }

  if ('$const' in node) return chk(node.$const)

  for (const leaf of LEAF_KEYS) {
    if (leaf in node) {
      const name = node[leaf]
      if (typeof name !== 'string' || !(name in env)) {
        throw new FormulaError(`Missing variable ${String(name)} (${leaf})`)
      }
      return chk(env[name])
    }
  }

  if ('$formula' in node) {
    const fname = node.$formula
    if (typeof fname !== 'string') throw new FormulaError('Invalid $formula reference')
    if (fname in env) return chk(env[fname])
    if (formulas == null || !(fname in formulas)) {
      throw new FormulaError(`Unknown formula reference ${fname}`)
    }
    if (seen.has(fname)) {
      throw new FormulaError(`Cyclic formula reference involving ${fname}`)
    }
    const nextSeen = new Set(seen)
    nextSeen.add(fname)
    return evalAst(formulas[fname], env, formulas, maxDepth, depth + 1, nextSeen)
  }

  const op = node.op
  if (typeof op !== 'string' || !OPERATOR_SET.has(op)) {
    throw new FormulaError(`Unsupported operator ${String(op)}`)
  }
  const args = node.args
  if (!Array.isArray(args) || args.length === 0) {
    throw new FormulaError(`Operator ${op} requires a non-empty args list`)
  }

  const ev = (child: AstNode): number => evalAst(child, env, formulas, maxDepth, depth + 1, seen)

  if (op === 'if') {
    if (args.length !== 3) throw new FormulaError("'if' requires 3 args")
    return ev(args[0] as AstNode) !== 0
      ? ev(args[1] as AstNode)
      : ev(args[2] as AstNode)
  }
  if (op === 'and') {
    for (const child of args) {
      if (ev(child as AstNode) === 0) return 0
    }
    return 1
  }
  if (op === 'or') {
    for (const child of args) {
      if (ev(child as AstNode) !== 0) return 1
    }
    return 0
  }

  const vals = args.map((child) => ev(child as AstNode))
  if (op === 'add') {
    let acc = 0
    for (const v of vals) acc = chk(acc + v)
    return acc
  }
  if (op === 'sub') {
    if (vals.length !== 2) throw new FormulaError("'sub' requires 2 args")
    return chk(vals[0] - vals[1])
  }
  if (op === 'mul') {
    let acc = 1
    for (const v of vals) acc = chk(acc * v)
    return acc
  }
  if (op === 'roundDiv') {
    if (vals.length !== 2) throw new FormulaError("'roundDiv' requires 2 args")
    return roundDiv(vals[0], vals[1])
  }
  if (op === 'ceilDiv') {
    if (vals.length !== 2) throw new FormulaError("'ceilDiv' requires 2 args")
    return ceilDiv(vals[0], vals[1])
  }
  if (op === 'min') return Math.min(...vals)
  if (op === 'max') return Math.max(...vals)
  if (op === 'eq') {
    if (vals.length !== 2) throw new FormulaError("'eq' requires 2 args")
    return vals[0] === vals[1] ? 1 : 0
  }
  if (op === 'gte') {
    if (vals.length !== 2) throw new FormulaError("'gte' requires 2 args")
    return vals[0] >= vals[1] ? 1 : 0
  }
  throw new FormulaError(`Unhandled operator ${op}`)
}

/**
 * Format integer cents exactly like islands.py fmtCents / _fmt_cents:
 * "-€848.00" style, en-US thousands grouping, 2-digit fraction, no float math.
 */
export function fmtCents(cents: number, currency: string = 'EUR'): string {
  const cur = (currency || 'EUR').toUpperCase()
  const sign = cents < 0 ? '-' : ''
  const abs = Math.abs(Math.trunc(cents))
  const whole = Math.floor(abs / 100)
  const frac = String(abs % 100).padStart(2, '0')
  const sym =
    cur === 'EUR' ? '€' : cur === 'USD' ? '$' : cur === 'GBP' ? '£' : cur === 'CNY' ? '¥' : cur === 'CHF' ? 'CHF ' : `${cur} `
  return `${sign}${sym}${whole.toLocaleString('en-US')}.${frac}`
}

// ---------------------------------------------------------------------------
// Canvas IR evaluation (shared by web shell, TMA, MCP Apps and miniapp views)
// ---------------------------------------------------------------------------

export interface CanvasFare {
  amountMinor: number
  currency?: string
  label?: string | { zh?: string; en?: string }
  evidenceId?: string | null
  stale?: boolean
}

export interface ControlOption {
  value?: string | number | boolean
  id?: string
  label?: unknown
  amountMinor?: number
}

export interface ControlSpec {
  key: string
  label?: unknown
  type?: string
  default?: unknown
  min?: number | null
  max?: number | null
  step?: number | null
  unit?: string | { zh?: string; en?: string } | null
  options?: ControlOption[]
}

export interface DayOverride {
  day: string
  label?: unknown
  controlKey: string
  defaultOption: string
  options?: ControlOption[]
}

export interface CanvasState {
  _ledger?: { fares?: Record<string, CanvasFare>; evidence?: Record<string, object> }
  controls?: { defaults?: Record<string, unknown>; specs?: ControlSpec[]; dayOverrides?: DayOverride[] }
  assumptions?: Record<string, { amountMinor: number; currency?: string; label?: unknown; note?: unknown }>
  formulas?: Record<string, AstNode>
}

export interface CanvasIr {
  slug?: string
  kind?: string
  title?: unknown
  summary?: unknown
  containsAssumption?: boolean
  degraded?: boolean
  state?: CanvasState
  [key: string]: unknown
}

export interface CanvasEvaluation {
  env: Env
  results: Record<string, number>
  errors: Record<string, string>
}

/**
 * Build the flat integer-cent evaluation environment for a canvas IR under the
 * given control values (mirrors islands.py buildEnv).
 */
export function buildEnv(ir: CanvasIr, currentControls: Record<string, unknown>): Env {
  const state = ir.state ?? {}
  const ledger = state._ledger?.fares ?? {}
  const assumptions = state.assumptions ?? {}
  const ctrlMeta = state.controls ?? {}
  const env: Env = {}

  for (const fid of Object.keys(ledger)) {
    const fare = ledger[fid]
    if (fare && typeof fare.amountMinor === 'number') env[fid] = fare.amountMinor
  }
  for (const ak of Object.keys(assumptions)) {
    const asm = assumptions[ak]
    if (asm && typeof asm.amountMinor === 'number') env[ak] = asm.amountMinor
  }
  for (const c of ctrlMeta.specs ?? []) {
    const val = currentControls[c.key]
    if (c.options && c.options.length > 0) {
      const found = c.options.find((o) => String(o.value) === String(val))
      env[c.key] = typeof found?.amountMinor === 'number' ? found.amountMinor : 0
    } else if (typeof val === 'boolean') {
      env[c.key] = val ? 1 : 0
    } else {
      env[c.key] = parseInt(String(val ?? 0), 10) || 0
    }
  }
  for (const d of ctrlMeta.dayOverrides ?? []) {
    const sel = currentControls[d.controlKey]
    const opt = (d.options ?? []).find((o) => o.id === sel) ?? d.options?.[0]
    env[d.controlKey] = typeof opt?.amountMinor === 'number' ? opt.amountMinor : 0
  }
  return env
}

/**
 * Evaluate every formula of a canvas IR locally with pure integer cents
 * (zero network, zero eval). Returns per-formula results and readable errors.
 */
export function evaluateCanvas(ir: CanvasIr, currentControls: Record<string, unknown>): CanvasEvaluation {
  const env = buildEnv(ir, currentControls)
  const formulas = ir.state?.formulas ?? {}
  const results: Record<string, number> = {}
  const errors: Record<string, string> = {}
  for (const fname of Object.keys(formulas)) {
    try {
      results[fname] = evalAst(formulas[fname], env, formulas)
    } catch (err) {
      errors[fname] = err instanceof Error ? err.message : String(err)
    }
  }
  return { env, results, errors }
}

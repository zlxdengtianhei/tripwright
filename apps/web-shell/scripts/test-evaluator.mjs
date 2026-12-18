/**
 * Standalone Node test for the zero-eval integer-cent evaluator.
 * Runs directly with `node scripts/test-evaluator.mjs` (Node >= 22.18 strips
 * plain TS type syntax natively). Exit code 0 == all assertions passed.
 *
 * Covers: all 12 operators, negative roundDiv/ceilDiv, division by zero,
 * depth cap 24, formula cycle detection, integer overflow, missing variables,
 * short-circuit and/or, fmtCents exact formatting, evaluateCanvas parity with
 * the hand-computed fictional demo budget.
 */
import assert from 'node:assert/strict'
import { evalAst, fmtCents, evaluateCanvas, buildEnv, MAX_SAFE_INT } from '../src/evaluator.ts'

let passed = 0
function ok(name, fn) {
  fn()
  passed++
  console.log(`  ok ${passed}  ${name}`)
}
function throwsCode(fn, substr) {
  let threw = null
  try {
    fn()
  } catch (err) {
    threw = err
  }
  assert.ok(threw, 'expected an exception')
  assert.match(threw.message, new RegExp(substr.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')), `unexpected message: ${threw.message}`)
}

const C = (n) => ({ $const: n })
const V = (n) => ({ $var: n })
const F = (n) => ({ $fare: n })
const op = (o, ...args) => ({ op: o, args })

console.log('== leaves ==')
ok('$const', () => assert.equal(evalAst(C(4242), {}), 4242))
ok('$var / $fare / $control / $assumption all read env', () => {
  const env = { people: 2, alpha: 6400, nights: 4, lunch: 1800 }
  assert.equal(evalAst(V('people'), env), 2)
  assert.equal(evalAst(F('alpha'), env), 6400)
  assert.equal(evalAst({ $control: 'nights' }, env), 4)
  assert.equal(evalAst({ $assumption: 'lunch' }, env), 1800)
})
ok('boolean env value coerces to 1/0', () => {
  assert.equal(evalAst(V('flag'), { flag: true }), 1)
  assert.equal(evalAst(V('flag'), { flag: false }), 0)
})
ok('missing variable throws', () => throwsCode(() => evalAst(V('nope'), {}), 'Missing variable'))
ok('non-integer env value throws', () => throwsCode(() => evalAst(V('x'), { x: 1.5 }), 'Expected integer'))

console.log('== 12 operators ==')
ok('add folds n args with overflow check', () => {
  assert.equal(evalAst(op('add', C(100), C(250), C(50)), {}), 400)
  assert.equal(evalAst(op('add', C(-40), C(40)), {}), 0)
})
ok('sub requires exactly 2 args', () => {
  assert.equal(evalAst(op('sub', C(500), C(200)), {}), 300)
  throwsCode(() => evalAst(op('sub', C(1), C(2), C(3)), {}), "'sub' requires 2 args")
})
ok('mul folds n args', () => {
  assert.equal(evalAst(op('mul', C(3), C(4500), C(1)), {}), 13500)
  assert.equal(evalAst(op('mul', C(2), C(2900), C(3)), {}), 17400)
})
ok('roundDiv half away from zero', () => {
  assert.equal(evalAst(op('roundDiv', C(7), C(2)), {}), 4)
  assert.equal(evalAst(op('roundDiv', C(8), C(3)), {}), 3)
  assert.equal(evalAst(op('roundDiv', C(-7), C(2)), {}), -4)
  assert.equal(evalAst(op('roundDiv', C(-5), C(2)), {}), -3)
  assert.equal(evalAst(op('roundDiv', C(5), C(-2)), {}), -3)
  assert.equal(evalAst(op('roundDiv', C(-5), C(-2)), {}), 3)
  assert.equal(evalAst(op('roundDiv', C(-1), C(3)), {}), 0)
})
ok('ceilDiv mathematical ceiling, sign-symmetric', () => {
  assert.equal(evalAst(op('ceilDiv', C(5), C(2)), {}), 3)
  assert.equal(evalAst(op('ceilDiv', C(4), C(2)), {}), 2)
  assert.equal(evalAst(op('ceilDiv', C(-5), C(2)), {}), -2)
  assert.equal(evalAst(op('ceilDiv', C(-5), C(-2)), {}), 3)
  assert.equal(evalAst(op('ceilDiv', C(2), C(3)), {}), 1)
  assert.equal(evalAst(op('ceilDiv', C(-1), C(3)), {}), 0)
  assert.equal(evalAst(op('ceilDiv', C(MAX_SAFE_INT), C(2)), {}), 4503599627370496)
})
ok('min / max over n args', () => {
  assert.equal(evalAst(op('min', C(500), C(200), C(900)), {}), 200)
  assert.equal(evalAst(op('max', C(500), C(200)), {}), 500)
  assert.equal(evalAst(op('min', C(-3), C(-9)), {}), -9)
})
ok('if picks then/else on nonzero condition', () => {
  assert.equal(evalAst(op('if', C(1), C(111), C(222)), {}), 111)
  assert.equal(evalAst(op('if', C(0), C(111), C(222)), {}), 222)
  assert.equal(evalAst(op('if', V('has'), V('disc'), V('full')), { has: true, disc: 4950, full: 6400 }), 4950)
  throwsCode(() => evalAst(op('if', C(1), C(2)), {}), "'if' requires 3 args")
})
ok('eq / gte return booleans as 1/0', () => {
  assert.equal(evalAst(op('eq', C(4), C(4)), {}), 1)
  assert.equal(evalAst(op('eq', C(4), C(5)), {}), 0)
  assert.equal(evalAst(op('gte', C(6400), C(6400)), {}), 1)
  assert.equal(evalAst(op('gte', C(5200), C(6400)), {}), 0)
})
ok('and / or short-circuit (later missing var not evaluated)', () => {
  assert.equal(evalAst(op('and', C(2), C(1)), {}), 1)
  assert.equal(evalAst(op('and', C(0), V('missing')), {}), 0)
  assert.equal(evalAst(op('or', C(1), V('missing')), {}), 1)
  assert.equal(evalAst(op('or', C(0), C(0)), {}), 0)
})
ok('unsupported operator and empty args rejected', () => {
  throwsCode(() => evalAst({ op: 'pow', args: [C(2), C(3)] }, {}), 'Unsupported operator')
  throwsCode(() => evalAst({ op: 'add', args: [] }, {}), 'non-empty args')
  throwsCode(() => evalAst(op('eq', C(1), C(2), C(3)), {}), "'eq' requires 2 args")
})

console.log('== division by zero ==')
ok('roundDiv/ceilDiv by zero evaluate to 0 (no throw)', () => {
  assert.equal(evalAst(op('roundDiv', C(5000), C(0)), {}), 0)
  assert.equal(evalAst(op('ceilDiv', C(5000), C(0)), {}), 0)
})

console.log('== $formula references ==')
ok('$formula resolves via formulas map and via env override', () => {
  const formulas = { rental: op('mul', V('people'), F('rent_day')) }
  const env = { people: 2, rent_day: 2900 }
  assert.equal(evalAst(Fx('rental'), env, formulas), 5800)
  const envOverride = { people: 2, rent_day: 2900, rental: 9999 }
  assert.equal(evalAst(Fx('rental'), envOverride, formulas), 9999)
})
function Fx(name) {
  return { $formula: name }
}
ok('unknown $formula throws', () => throwsCode(() => evalAst(Fx('ghost'), {}, {}), 'Unknown formula reference'))
ok('cycle detection (a -> b -> a)', () => {
  const cyclic = { a: Fx('b'), b: Fx('a') }
  throwsCode(() => evalAst(Fx('a'), {}, cyclic), 'Cyclic formula reference')
})
ok('self-referencing formula is a cycle', () => {
  throwsCode(() => evalAst(Fx('x'), {}, { x: Fx('x') }), 'Cyclic formula reference')
})

console.log('== depth cap 24 ==')
ok('depth 24 chain passes, depth 25 chain throws', () => {
  let node = C(42)
  for (let i = 0; i < 23; i++) node = op('add', node, C(1))
  assert.equal(evalAst(node, {}), 42 + 23) // ast depth 24 -> leaf evaluated at _depth 24
  let deep = C(42)
  for (let i = 0; i < 24; i++) deep = op('add', deep, C(1))
  throwsCode(() => evalAst(deep, {}), 'depth exceeds maximum 24')
})
ok('custom maxDepth override respected', () => {
  throwsCode(() => evalAst(op('add', C(1), C(2)), {}, undefined, 1), 'depth exceeds maximum 1')
})

console.log('== integer overflow ==')
ok('mul overflow beyond 2^53-1 throws', () => {
  throwsCode(() => evalAst(op('mul', C(1000000000), C(1000000000)), {}), 'Integer overflow')
  assert.equal(MAX_SAFE_INT, 9007199254740991)
})

console.log('== fmtCents ==')
ok('exact formatting parity with Python _fmt_cents', () => {
  assert.equal(fmtCents(84800, 'EUR'), '€848.00')
  assert.equal(fmtCents(-5, 'EUR'), '-€0.05')
  assert.equal(fmtCents(0, 'EUR'), '€0.00')
  assert.equal(fmtCents(123456789, 'USD'), '$1,234,567.89')
  assert.equal(fmtCents(5, 'CNY'), '¥0.05')
  assert.equal(fmtCents(700, 'CHF'), 'CHF 7.00')
  assert.equal(fmtCents(100000, 'JPY'), 'JPY 1,000.00')
  assert.equal(fmtCents(1042, 'eur'), '€10.42')
})

console.log('== evaluateCanvas (fictional vienna-alps demo IR) ==')
// Hand-built slice of the demo budget canvas: people=2, rental_days=2,
// nights=4, day2=stuhleck 4900, day3=semmering 4500, day4=boulder 1650.
const demoIr = {
  slug: 'vienna-alps-demo',
  state: {
    _ledger: {
      fares: {
        stuhleck_day_pass: { amountMinor: 4900, currency: 'EUR' },
        semmering_day_pass: { amountMinor: 4500, currency: 'EUR' },
        stuhleck_3day_pass: { amountMinor: 13200, currency: 'EUR' },
        ski_rental_day: { amountMinor: 2900, currency: 'EUR' },
        alpine_chalet_night: { amountMinor: 11500, currency: 'EUR' },
        boulderbar_nord_entry: { amountMinor: 1650, currency: 'EUR' },
      },
    },
    assumptions: { mountain_lunch: { amountMinor: 1800, currency: 'EUR' } },
    controls: {
      defaults: { people: 2, rental_days: 2, nights: 4, day2_resort: 'stuhleck', day3_resort: 'semmering', day4_resort: 'vienna_boulder' },
      specs: [
        { key: 'people', type: 'slider', default: 2, min: 1, max: 6, step: 1 },
        { key: 'rental_days', type: 'slider', default: 2, min: 0, max: 4, step: 1 },
        { key: 'nights', type: 'slider', default: 4, min: 1, max: 7, step: 1 },
      ],
      dayOverrides: [
        {
          day: '2027-02-11', label: { zh: '第 2 天', en: 'Day 2' }, controlKey: 'day2_resort', defaultOption: 'stuhleck',
          options: [
            { id: 'stuhleck', amountMinor: 4900 },
            { id: 'semmering', amountMinor: 4500 },
            { id: 'vienna_boulder', amountMinor: 1650 },
          ],
        },
        {
          day: '2027-02-12', label: { zh: '第 3 天', en: 'Day 3' }, controlKey: 'day3_resort', defaultOption: 'semmering',
          options: [
            { id: 'stuhleck', amountMinor: 4900 },
            { id: 'semmering', amountMinor: 4500 },
            { id: 'vienna_boulder', amountMinor: 1650 },
          ],
        },
        {
          day: '2027-02-13', label: { zh: '第 4 天', en: 'Day 4' }, controlKey: 'day4_resort', defaultOption: 'vienna_boulder',
          options: [
            { id: 'stuhleck', amountMinor: 4900 },
            { id: 'semmering', amountMinor: 4500 },
            { id: 'vienna_boulder', amountMinor: 1650 },
          ],
        },
      ],
    },
    formulas: {
      rental_cost: op('mul', { $control: 'people' }, F('ski_rental_day'), { $control: 'rental_days' }),
      stay_cost: op('mul', op('ceilDiv', { $control: 'people' }, C(2)), { $control: 'nights' }, F('alpine_chalet_night')),
      lunch_est: op('mul', { $control: 'people' }, { $assumption: 'mountain_lunch' }, C(3)),
      flex_daily_total: op(
        'add',
        op('mul', { $control: 'people' }, op('add', { $control: 'day2_resort' }, { $control: 'day3_resort' }, { $control: 'day4_resort' })),
        { $formula: 'rental_cost' },
        { $formula: 'stay_cost' },
        { $formula: 'lunch_est' },
      ),
      stuhleck_combo_total: op(
        'add',
        op('mul', { $control: 'people' }, F('stuhleck_3day_pass')),
        { $formula: 'rental_cost' },
        { $formula: 'stay_cost' },
        { $formula: 'lunch_est' },
      ),
    },
  },
}
ok('buildEnv resolves day override amounts from selected option id (string state)', () => {
  const env = buildEnv(demoIr, {
    people: 2, rental_days: 2, nights: 4,
    day2_resort: 'stuhleck', day3_resort: 'semmering', day4_resort: 'vienna_boulder',
  })
  assert.deepEqual(
    { people: env.people, rental_days: env.rental_days, nights: env.nights, day2: env.day2_resort, day3: env.day3_resort, day4: env.day4_resort, lunch: env.mountain_lunch },
    { people: 2, rental_days: 2, nights: 4, day2: 4900, day3: 4500, day4: 1650, lunch: 1800 },
  )
})
ok('default totals match hand math (flex 90500, combo 94800)', () => {
  const { results, errors } = evaluateCanvas(demoIr, {
    people: 2, rental_days: 2, nights: 4,
    day2_resort: 'stuhleck', day3_resort: 'semmering', day4_resort: 'vienna_boulder',
  })
  assert.deepEqual(errors, {})
  assert.equal(results.rental_cost, 11600)
  assert.equal(results.stay_cost, 46000)
  assert.equal(results.lunch_est, 10800)
  assert.equal(results.flex_daily_total, 90500)
  assert.equal(results.stuhleck_combo_total, 94800)
})
ok('day switch recomputes live: day4 -> semmering, rental_days 3 (flex 102000 vs combo 100600)', () => {
  const { results } = evaluateCanvas(demoIr, {
    people: 2, rental_days: 3, nights: 4,
    day2_resort: 'stuhleck', day3_resort: 'semmering', day4_resort: 'semmering',
  })
  assert.equal(results.rental_cost, 17400)
  assert.equal(results.flex_daily_total, 2 * (4900 + 4500 + 4500) + 17400 + 46000 + 10800)
  assert.equal(results.flex_daily_total, 102000)
  assert.equal(results.stuhleck_combo_total, 100600)
  assert.ok(results.stuhleck_combo_total < results.flex_daily_total)
})
ok('evaluateCanvas isolates formula errors instead of throwing', () => {
  const broken = { state: { formulas: { bad: Fx('missing'), good: C(7) } } }
  const { results, errors } = evaluateCanvas(broken, {})
  assert.equal(results.good, 7)
  assert.match(errors.bad, /Unknown formula reference/)
})

console.log(`\nAll ${passed} test groups passed (exit 0).`)

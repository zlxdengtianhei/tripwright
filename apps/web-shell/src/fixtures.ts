/**
 * Built-in 100% fictional demo data for the TripWright thin shell.
 *
 * Every fare, gym, resort, evidence source and traveller below is invented for
 * showcase purposes: the trip is a fictional "2027-02 Vienna bouldering x
 * dual alpine ski resorts, 5 days, with Lina & Jonas". All URLs use the
 * reserved .example.invalid domain so nothing can ever resolve to a real
 * site. The IR shape matches the genuine canvas compiler output
 * (TripCostWorkbench / SpotCardGrid / EvidenceGraphView elements + pure
 * 12-operator AST state), so the same views render live-API and demo data.
 */

export type Bi = { zh: string; en: string }

export const bi = (zh: string, en: string): Bi => ({ zh, en })

export interface LedgerFare {
  id: string
  amountMinor: number
  currency: string
  unit: string
  label: Bi
  evidenceId: string | null
  url: string
  quote: string
  fetchedAt: string
  stale: boolean
}

export interface EvidenceEntry {
  id: string
  type?: string
  source?: string
  url?: string
  claim?: string
  quote?: string
  counts_as_checked?: boolean
  fetchedAt?: string
  stale?: boolean
}

export const demoLedger: { fares: Record<string, LedgerFare>; evidence: Record<string, EvidenceEntry> } = {
  fares: {
    // Dual fictional alpine resorts (Stuhleck vs Semmering area demo twins)
    stuhleck_day_pass: {
      id: 'stuhleck_day_pass', amountMinor: 4900, currency: 'EUR', unit: 'per_person_day',
      label: bi('Stuhleck 单日雪票（虚构示例）', 'Stuhleck 1-Day Lift Pass (fictional)'),
      evidenceId: 'EV-STUHLECK-PASS', url: 'https://stuhleck.example.invalid/tickets',
      quote: 'Adult 1-day lift pass: EUR 49.00', fetchedAt: '2026-12-17T10:00:00+00:00', stale: false,
    },
    semmering_day_pass: {
      id: 'semmering_day_pass', amountMinor: 4500, currency: 'EUR', unit: 'per_person_day',
      label: bi('Semmering 单日雪票（虚构示例）', 'Semmering 1-Day Lift Pass (fictional)'),
      evidenceId: 'EV-SEMMERING-PASS', url: 'https://semmering.example.invalid/prices',
      quote: 'Standard day pass EUR 45.00', fetchedAt: '2026-12-17T10:00:00+00:00', stale: false,
    },
    stuhleck_3day_pass: {
      id: 'stuhleck_3day_pass', amountMinor: 13200, currency: 'EUR', unit: 'per_person_3days',
      label: bi('Stuhleck 3 日联票（虚构示例）', 'Stuhleck 3-Day Combo Pass (fictional)'),
      evidenceId: 'EV-STUHLECK-3D', url: 'https://stuhleck.example.invalid/tickets',
      quote: '3-day combo pass: EUR 132.00', fetchedAt: '2026-12-17T10:00:00+00:00', stale: false,
    },
    ski_rental_day: {
      id: 'ski_rental_day', amountMinor: 2900, currency: 'EUR', unit: 'per_person_day',
      label: bi('全套雪具租赁（虚构示例）', 'All-Mountain Ski Set Rental (fictional)'),
      evidenceId: 'EV-RENTAL', url: 'https://alps-gear.example.invalid/rental',
      quote: 'Ski + boots + poles: EUR 29/day', fetchedAt: '2026-12-17T09:00:00+00:00', stale: false,
    },
    alpine_chalet_night: {
      id: 'alpine_chalet_night', amountMinor: 11500, currency: 'EUR', unit: 'per_night',
      label: bi('山景木屋双人间（虚构示例）', 'Alpine Chalet Double Room (fictional)'),
      evidenceId: 'EV-CHALET', url: 'https://timberline-stay.example.invalid/rates',
      quote: 'Double room EUR 115.00 / night', fetchedAt: '2026-12-16T08:00:00+00:00', stale: true,
    },
    // Vienna fictional bouldering gyms
    boulderbar_nord_entry: {
      id: 'boulderbar_nord_entry', amountMinor: 1650, currency: 'EUR', unit: 'per_person',
      label: bi('Boulderbar Nord 单日票（虚构示例）', 'Boulderbar Nord Day Entry (fictional)'),
      evidenceId: 'EV-NORD-PRICE', url: 'https://boulderbar-nord.example.invalid/prices',
      quote: 'Single adult entry EUR 16.50', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    boulderbar_nord_shoes: {
      id: 'boulderbar_nord_shoes', amountMinor: 450, currency: 'EUR', unit: 'per_person',
      label: bi('Boulderbar Nord 租鞋（虚构示例）', 'Boulderbar Nord Shoe Rental (fictional)'),
      evidenceId: 'EV-NORD-PRICE', url: 'https://boulderbar-nord.example.invalid/prices',
      quote: 'Climbing shoe rental EUR 4.50', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    blockfabrik_sued_entry: {
      id: 'blockfabrik_sued_entry', amountMinor: 1500, currency: 'EUR', unit: 'per_person',
      label: bi('Blockfabrik Süd 单日票（虚构示例）', 'Blockfabrik Sued Day Entry (fictional)'),
      evidenceId: 'EV-SUED-PRICE', url: 'https://blockfabrik-sued.example.invalid/preise',
      quote: 'Tageskarte Erwachsene EUR 15.00', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    blockfabrik_sued_shoes: {
      id: 'blockfabrik_sued_shoes', amountMinor: 400, currency: 'EUR', unit: 'per_person',
      label: bi('Blockfabrik Süd 租鞋（虚构示例）', 'Blockfabrik Sued Shoe Rental (fictional)'),
      evidenceId: 'EV-SUED-PRICE', url: 'https://blockfabrik-sued.example.invalid/preise',
      quote: 'Leihschuhe EUR 4.00', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    kletterhalle_west_entry: {
      id: 'kletterhalle_west_entry', amountMinor: 1800, currency: 'EUR', unit: 'per_person',
      label: bi('Kletterhalle West 单日票（虚构示例）', 'Kletterhalle West Day Entry (fictional)'),
      evidenceId: 'EV-WEST-PRICE', url: 'https://kletterhalle-west.example.invalid/eintritt',
      quote: 'Full-day boulder pass EUR 18.00', fetchedAt: '2026-12-16T07:00:00+00:00', stale: true,
    },
  },
  evidence: {
    'EV-STUHLECK-PASS': {
      id: 'EV-STUHLECK-PASS', type: 'fare', source: 'stuhleck.example.invalid',
      url: 'https://stuhleck.example.invalid/tickets',
      claim: 'Stuhleck adult 1-day lift pass EUR 49.00 (fictional showcase fare)',
      quote: 'Adult 1-day lift pass: EUR 49.00', fetchedAt: '2026-12-17T10:00:00+00:00', stale: false,
    },
    'EV-STUHLECK-3D': {
      id: 'EV-STUHLECK-3D', type: 'fare', source: 'stuhleck.example.invalid',
      url: 'https://stuhleck.example.invalid/tickets',
      claim: 'Stuhleck 3-day combo pass EUR 132.00 (fictional showcase fare)',
      quote: '3-day combo pass: EUR 132.00', fetchedAt: '2026-12-17T10:00:00+00:00', stale: false,
    },
    'EV-SEMMERING-PASS': {
      id: 'EV-SEMMERING-PASS', type: 'fare', source: 'semmering.example.invalid',
      url: 'https://semmering.example.invalid/prices',
      claim: 'Semmering 1-day lift pass EUR 45.00 (fictional showcase fare)',
      quote: 'Standard day pass EUR 45.00', fetchedAt: '2026-12-17T10:00:00+00:00', stale: false,
    },
    'EV-RENTAL': {
      id: 'EV-RENTAL', type: 'fare', source: 'alps-gear.example.invalid',
      url: 'https://alps-gear.example.invalid/rental',
      claim: 'Ski set rental EUR 29.00 per person per day (fictional showcase fare)',
      quote: 'Ski + boots + poles: EUR 29/day', fetchedAt: '2026-12-17T09:00:00+00:00', stale: false,
    },
    'EV-CHALET': {
      id: 'EV-CHALET', type: 'fare', source: 'timberline-stay.example.invalid',
      url: 'https://timberline-stay.example.invalid/rates',
      claim: 'Alpine chalet double room EUR 115.00/night (fictional, evidence older than 12h)',
      quote: 'Double room EUR 115.00 / night', fetchedAt: '2026-12-16T08:00:00+00:00', stale: true,
    },
    'EV-NORD-PRICE': {
      id: 'EV-NORD-PRICE', type: 'fare', source: 'boulderbar-nord.example.invalid',
      url: 'https://boulderbar-nord.example.invalid/prices',
      claim: 'Boulderbar Nord day entry EUR 16.50, shoe rental EUR 4.50 (fictional showcase fares)',
      quote: 'Single adult entry EUR 16.50; shoes EUR 4.50', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    'EV-NORD-HOURS': {
      id: 'EV-NORD-HOURS', type: 'opening_hours', source: 'boulderbar-nord.example.invalid',
      url: 'https://boulderbar-nord.example.invalid/hours',
      claim: 'Boulderbar Nord daily 09:00-23:00 (fictional showcase hours)',
      quote: 'Mon-Sun 09:00-23:00', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    'EV-SUED-PRICE': {
      id: 'EV-SUED-PRICE', type: 'fare', source: 'blockfabrik-sued.example.invalid',
      url: 'https://blockfabrik-sued.example.invalid/preise',
      claim: 'Blockfabrik Sued day entry EUR 15.00, shoe rental EUR 4.00 (fictional showcase fares)',
      quote: 'Tageskarte EUR 15.00; Leihschuhe EUR 4.00', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    'EV-SUED-HOURS': {
      id: 'EV-SUED-HOURS', type: 'opening_hours', source: 'blockfabrik-sued.example.invalid',
      url: 'https://blockfabrik-sued.example.invalid/oeffnungszeiten',
      claim: 'Blockfabrik Sued Mon-Fri 08:00-22:30, Sat-Sun 09:00-21:00 (fictional showcase hours)',
      quote: 'Mo-Fr 08:00-22:30, Sa-So 09:00-21:00', fetchedAt: '2026-12-17T11:00:00+00:00', stale: false,
    },
    'EV-WEST-PRICE': {
      id: 'EV-WEST-PRICE', type: 'fare', source: 'kletterhalle-west.example.invalid',
      url: 'https://kletterhalle-west.example.invalid/eintritt',
      claim: 'Kletterhalle West day pass EUR 18.00 (fictional, evidence older than 12h)',
      quote: 'Full-day boulder pass EUR 18.00', fetchedAt: '2026-12-16T07:00:00+00:00', stale: true,
    },
    'EV-WEST-HOURS': {
      id: 'EV-WEST-HOURS', type: 'opening_hours', source: 'kletterhalle-west.example.invalid',
      url: 'https://kletterhalle-west.example.invalid/zeiten',
      claim: 'Kletterhalle West daily 10:00-22:00 (fictional showcase hours)',
      quote: 'Open every day 10:00-22:00', fetchedAt: '2026-12-16T07:00:00+00:00', stale: true,
    },
  },
}

export const tripMeta = {
  trip_id: 'vienna-alps-demo',
  title: bi('维也纳抱石 × 阿尔卑斯双雪场 5 日行', 'Vienna Bouldering x Dual Alpine Ski, 5 Days'),
  dates: '2027-02-08 ~ 2027-02-12',
  areas: ['Wien', 'Stuhleck', 'Semmering'],
  travelers: '2 travelers with companions Lina & Jonas (fictional demo)',
}

/** Shared assumptions: estimates without official source, clearly badged. */
const assumptions = {
  mountain_lunch: {
    label: bi('雪场山顶简餐（估算）', 'Mountain hut lunch (estimate)'),
    amountMinor: 1800,
    currency: 'EUR',
    note: bi('无官网定价，按人均每顿 €18 估算', 'Estimated at EUR 18/person; no official menu'),
  },
}

// ---------------------------------------------------------------------------
// Canvas 1: dual-resort R-18 interactive budget calculator
// ---------------------------------------------------------------------------

const dayOptions = [
  { id: 'stuhleck', label: bi('Stuhleck 滑雪', 'Stuhleck skiing'), fareId: 'stuhleck_day_pass', amountMinor: 4900, currency: 'EUR', assumption: false },
  { id: 'semmering', label: bi('Semmering 滑雪', 'Semmering skiing'), fareId: 'semmering_day_pass', amountMinor: 4500, currency: 'EUR', assumption: false },
  { id: 'vienna_boulder', label: bi('维也纳市区抱石', 'Vienna city bouldering'), fareId: 'boulderbar_nord_entry', amountMinor: 1650, currency: 'EUR', assumption: false },
]

const budgetControls = {
  defaults: {
    people: 2, rental_days: 2, nights: 4,
    day2_resort: 'stuhleck', day3_resort: 'semmering', day4_resort: 'vienna_boulder',
  },
  specs: [
    { key: 'people', label: bi('同行人数', 'Travelers'), type: 'slider', default: 2, min: 1, max: 6, step: 1, unit: bi('人', 'ppl') },
    { key: 'rental_days', label: bi('租雪具天数', 'Ski rental days'), type: 'slider', default: 2, min: 0, max: 4, step: 1, unit: bi('天', 'days') },
    { key: 'nights', label: bi('住宿晚数', 'Chalet nights'), type: 'slider', default: 4, min: 1, max: 7, step: 1, unit: bi('晚', 'nights') },
  ],
  dayOverrides: [
    { day: '2027-02-11', label: bi('第 2 天 · 雪场/市区', 'Day 2 · resort/city'), controlKey: 'day2_resort', defaultOption: 'stuhleck', options: dayOptions },
    { day: '2027-02-12', label: bi('第 3 天 · 雪场/市区', 'Day 3 · resort/city'), controlKey: 'day3_resort', defaultOption: 'semmering', options: dayOptions },
    { day: '2027-02-13', label: bi('第 4 天 · 雪场/市区', 'Day 4 · resort/city'), controlKey: 'day4_resort', defaultOption: 'vienna_boulder', options: dayOptions },
  ],
}

const budgetFormulas = {
  rental_cost: { op: 'mul', args: [{ $control: 'people' }, { $fare: 'ski_rental_day' }, { $control: 'rental_days' }] },
  stay_cost: { op: 'mul', args: [{ op: 'ceilDiv', args: [{ $control: 'people' }, { $const: 2 }] }, { $control: 'nights' }, { $fare: 'alpine_chalet_night' }] },
  lunch_est: { op: 'mul', args: [{ $control: 'people' }, { $assumption: 'mountain_lunch' }, { $const: 3 }] },
  flex_daily_total: {
    op: 'add',
    args: [
      { op: 'mul', args: [{ $control: 'people' }, { op: 'add', args: [{ $control: 'day2_resort' }, { $control: 'day3_resort' }, { $control: 'day4_resort' }] }] },
      { $formula: 'rental_cost' },
      { $formula: 'stay_cost' },
      { $formula: 'lunch_est' },
    ],
  },
  stuhleck_combo_total: {
    op: 'add',
    args: [
      { op: 'mul', args: [{ $control: 'people' }, { $fare: 'stuhleck_3day_pass' }] },
      { $formula: 'rental_cost' },
      { $formula: 'stay_cost' },
      { $formula: 'lunch_est' },
    ],
  },
}

export const budgetCanvas = {
  specVersion: '1.0',
  slug: 'vienna-alps-demo',
  kind: 'module',
  title: bi('双雪场 R-18 交互预算计算器', 'Dual-Resort R-18 Budget Calculator'),
  summary: bi(
    '按天自由切换 Stuhleck / Semmering / 维也纳市区抱石，一键恢复默认并自动保存在本机；所有票价绑定已核账本，估算项明确标注。',
    'Switch each day between Stuhleck, Semmering and Vienna city bouldering; one-click reset with local persistence. Every fare is ledger-bound; estimates are clearly badged.',
  ),
  containsAssumption: true,
  degraded: false,
  root: 'root',
  state: {
    _ledger: demoLedger,
    controls: budgetControls,
    assumptions,
    formulas: budgetFormulas,
    computedDefaults: { rental_cost: 11600, stay_cost: 46000, lunch_est: 10800, flex_daily_total: 90500, stuhleck_combo_total: 94800 },
  },
  elements: {
    budget_0: {
      type: 'TripCostWorkbench',
      props: {
        title: bi('Stuhleck × Semmering × 市区抱石 五日预算对比', 'Stuhleck x Semmering x City Bouldering, 5-Day Cost'),
        currency: 'EUR',
        winnerMode: 'lowest',
        showResetControls: true,
        dailyDefaults: budgetControls.dayOverrides,
        scenarios: [
          {
            id: 'flex_mix',
            label: bi('按天灵活混搭方案', 'Flexible Daily Mix'),
            formulaRef: 'flex_daily_total',
            currency: 'EUR',
            defaultTotalMinor: 90500,
            highlight: false,
            badge: bi('按天可调', 'Per-day flex'),
            fareIds: ['stuhleck_day_pass', 'semmering_day_pass', 'boulderbar_nord_entry', 'ski_rental_day', 'alpine_chalet_night'],
            breakdown: [
              { label: bi('雪具租赁合计', 'Ski gear rental'), formulaRef: 'rental_cost', currency: 'EUR', amountMinor: 11600, assumption: false },
              { label: bi('木屋住宿（拼双人间）', 'Chalet stay (double rooms)'), formulaRef: 'stay_cost', currency: 'EUR', amountMinor: 46000, assumption: false },
              { label: bi('山顶简餐估算', 'Mountain lunch estimate'), formulaRef: 'lunch_est', currency: 'EUR', assumption: true, note: assumptions.mountain_lunch.note },
            ],
          },
          {
            id: 'stuhleck_3d',
            label: bi('Stuhleck 三日联票方案', 'Stuhleck 3-Day Combo'),
            formulaRef: 'stuhleck_combo_total',
            currency: 'EUR',
            defaultTotalMinor: 94800,
            highlight: false,
            badge: bi('连滑省心', 'All-mountain combo'),
            fareIds: ['stuhleck_3day_pass', 'ski_rental_day', 'alpine_chalet_night'],
            breakdown: [
              { label: bi('Stuhleck 3 日联票（单人）', 'Stuhleck 3-day pass (per person)'), fareId: 'stuhleck_3day_pass', currency: 'EUR', amountMinor: 13200, assumption: false },
              { label: bi('雪具租赁合计', 'Ski gear rental'), formulaRef: 'rental_cost', currency: 'EUR', amountMinor: 11600, assumption: false },
              { label: bi('木屋住宿（拼双人间）', 'Chalet stay (double rooms)'), formulaRef: 'stay_cost', currency: 'EUR', amountMinor: 46000, assumption: false },
              { label: bi('山顶简餐估算', 'Mountain lunch estimate'), formulaRef: 'lunch_est', currency: 'EUR', assumption: true, note: assumptions.mountain_lunch.note },
            ],
          },
        ],
      },
    },
    root: { type: 'PageShell', props: { degraded: false, containsAssumption: true }, children: ['budget_0'] },
  },
}

// ---------------------------------------------------------------------------
// Canvas 2: Vienna bouldering topic page (3 fictional gyms)
// ---------------------------------------------------------------------------

export interface GymCard {
  id: string
  name: string
  area: string
  metroDirect: boolean
  hasShoeRental: boolean
  beginnerFriendly: boolean
  entryPrice: { fareId: string | null; amountMinor: number; currency: string; evidenceId: string | null; stale: boolean; assumption: boolean } | null
  rentalPrice: { fareId: string | null; amountMinor: number; currency: string; evidenceId: string | null; stale: boolean; assumption: boolean } | null
  hoursText: string
  hoursEvidenceId: string
  hoursStale: boolean
  transit: Bi
  highlights: Bi[]
  recommended: boolean
  recommendReason: Bi
  url: string
}

export interface GraphNodeData {
  id: string
  kind: 'requirement' | 'plan_item' | 'evidence' | 'pending'
  label: string
  quote?: string
  status?: string
  verified?: boolean
  subtype?: string
  url?: string
  consequence?: string
}

export interface GraphEdgeData {
  source: string
  target: string
  relation: 'satisfies' | 'backed_by' | 'unverified_gap'
  label?: string
}

export interface EvidenceGraphData {
  nodes: GraphNodeData[]
  edges: GraphEdgeData[]
  summary: {
    total_requirements: number
    satisfied_requirements: number
    verified_evidence: number
    open_gaps: number
    verified_ratio: number
    stripped_process_count?: number
  }
}

export const gymCards: GymCard[] = [
  {
    id: 'boulderbar-nord',
    name: 'Boulderbar Nord',
    area: '1090 Alsergrund · U4 Friedensbrücke',
    metroDirect: true,
    hasShoeRental: true,
    beginnerFriendly: true,
    entryPrice: { fareId: 'boulderbar_nord_entry', amountMinor: 1650, currency: 'EUR', evidenceId: 'EV-NORD-PRICE', stale: false, assumption: false },
    rentalPrice: { fareId: 'boulderbar_nord_shoes', amountMinor: 450, currency: 'EUR', evidenceId: 'EV-NORD-PRICE', stale: false, assumption: false },
    hoursText: '每日 09:00–23:00',
    hoursEvidenceId: 'EV-NORD-HOURS',
    hoursStale: false,
    transit: bi('地铁 U4 步行 4 分钟', '4 min walk from U4'),
    highlights: [
      bi('定线每周更新两次，V2–V6 过渡平滑', 'Routes reset twice weekly; smooth V2-V6 progression'),
      bi('23:00 关门，适合逛完博物馆晚间加练', 'Open until 23:00 for post-museum evening sessions'),
    ],
    recommended: true,
    recommendReason: bi('地铁直达＋晚间营业最长＋已核价格新鲜', 'Direct metro, latest hours, fresh verified prices'),
    url: 'https://boulderbar-nord.example.invalid',
  },
  {
    id: 'blockfabrik-sued',
    name: 'Blockfabrik Süd',
    area: '1100 Favoriten · U1 Keplerplatz + 步行 12 分钟',
    metroDirect: false,
    hasShoeRental: true,
    beginnerFriendly: true,
    entryPrice: { fareId: 'blockfabrik_sued_entry', amountMinor: 1500, currency: 'EUR', evidenceId: 'EV-SUED-PRICE', stale: false, assumption: false },
    rentalPrice: { fareId: 'blockfabrik_sued_shoes', amountMinor: 400, currency: 'EUR', evidenceId: 'EV-SUED-PRICE', stale: false, assumption: false },
    hoursText: '周一至五 08:00–22:30，周末 09:00–21:00',
    hoursEvidenceId: 'EV-SUED-HOURS',
    hoursStale: false,
    transit: bi('U1 + 步行 12 分钟（或 66A 公交 3 站）', 'U1 plus 12 min walk (or 66A bus, 3 stops)'),
    highlights: [
      bi('早鸟友好（08:00 开门），单次票最低', 'Early 08:00 opening and lowest single-entry price'),
      bi('大片平衡板与新手友好屋檐区', 'Large slab section and beginner-friendly overhangs'),
    ],
    recommended: false,
    recommendReason: bi('', ''),
    url: 'https://blockfabrik-sued.example.invalid',
  },
  {
    id: 'kletterhalle-west',
    name: 'Kletterhalle West',
    area: '1150 Rudolfsheim-Fünfhaus · U3 Schweglerstraße',
    metroDirect: true,
    hasShoeRental: false,
    beginnerFriendly: false,
    entryPrice: { fareId: 'kletterhalle_west_entry', amountMinor: 1800, currency: 'EUR', evidenceId: 'EV-WEST-PRICE', stale: true, assumption: false },
    rentalPrice: null,
    hoursText: '每日 10:00–22:00',
    hoursEvidenceId: 'EV-WEST-HOURS',
    hoursStale: true,
    transit: bi('地铁 U3 步行 6 分钟', '6 min walk from U3'),
    highlights: [
      bi('竞赛级大仰角与 MoonBoard / KilterBoard 齐全', 'Comp-style steep walls plus MoonBoard & KilterBoard'),
      bi('不提供租鞋；票价证据已超 12h，出发前建议复核', 'No shoe rental; fare evidence >12h old, re-check before going'),
    ],
    recommended: false,
    recommendReason: bi('', ''),
    url: 'https://kletterhalle-west.example.invalid',
  },
]

export const boulderingCanvas = {
  specVersion: '1.0',
  slug: 'vienna-bouldering',
  kind: 'topic',
  title: bi('维也纳抱石攀岩馆专题', 'Vienna Bouldering Gyms'),
  summary: bi(
    '结合规划中多次提到的抱石兴趣，汇总三家虚构示例岩馆的已核票价、租鞋费、营业时间与地铁可达性，支持一键筛选。',
    'Curated comparison of three fictional showcase gyms with verified ledger prices, hours and transit access, with one-tap filters.',
  ),
  containsAssumption: false,
  degraded: false,
  root: 'root',
  state: { _ledger: demoLedger, controls: { defaults: {}, specs: [], dayOverrides: [] }, assumptions: {}, formulas: {}, computedDefaults: {} },
  elements: {
    spots_0: {
      type: 'SpotCardGrid',
      props: {
        title: bi('三家抱石馆核心速览与推荐', 'Three Gyms at a Glance'),
        topicTag: 'bouldering',
        cards: gymCards.map((g) => ({
          id: g.id, name: g.name, area: g.area, entryPrice: g.entryPrice, rentalPrice: g.rentalPrice,
          hoursEvidenceId: g.hoursEvidenceId, hoursText: g.hoursText, hoursStale: g.hoursStale,
          transit: g.transit, highlights: g.highlights, recommended: g.recommended,
          recommendReason: g.recommendReason, url: g.url,
          metroDirect: g.metroDirect, hasShoeRental: g.hasShoeRental, beginnerFriendly: g.beginnerFriendly,
        })),
      },
    },
    root: { type: 'PageShell', props: { degraded: false, containsAssumption: false }, children: ['spots_0'] },
  },
}

// ---------------------------------------------------------------------------
// Canvas 3: requirements & evidence knowledge graph
// ---------------------------------------------------------------------------

export const evidenceGraph: EvidenceGraphData = {
  nodes: [
    { id: 'REQ-BOULDER', kind: 'requirement', label: '维也纳至少 1 场交通便利的抱石馆（可租鞋）', quote: '在维也纳想抽半天去抱石，最好地铁直达、能租鞋', status: 'satisfied', subtype: 'preference' },
    { id: 'REQ-SKI-FLEX', kind: 'requirement', label: '三天雪场可按天在 Stuhleck / Semmering 间切换，并对比联票', quote: '滑雪三天想灵活选雪场，也想看和联票差多少钱', status: 'satisfied', subtype: 'constraint' },
    { id: 'REQ-NO-EARLY', kind: 'requirement', label: '不坐 07:30 之前的早班火车', quote: '别排 7 点半之前的车', status: 'satisfied', subtype: 'constraint' },
    { id: 'REQ-COMPANIONS', kind: 'requirement', label: '与 Lina & Jonas 同行，节奏适中、不赶路', quote: '和 Lina、Jonas 一起，别把行程排太满', status: 'satisfied', subtype: 'preference' },
    { id: 'REQ-SLEDDING', kind: 'requirement', label: '若雪场有雪圈/雪橇道，安排半天玩一次', quote: '雪场有雪圈道的话想去玩一次', status: 'open', subtype: 'preference' },
    { id: 'PI-BOULDER-D1', kind: 'plan_item', label: 'Day 1 · Boulderbar Nord 抱石半日', verified: true, subtype: 'visit' },
    { id: 'PI-TRAIN-D2', kind: 'plan_item', label: 'Day 2 · 08:40 城际列车赴雪区', verified: false, subtype: 'travel' },
    { id: 'PI-SKI-D2', kind: 'plan_item', label: 'Day 2 · Stuhleck 首日滑雪', verified: true, subtype: 'visit' },
    { id: 'PI-SKI-D3', kind: 'plan_item', label: 'Day 3 · Semmering 轻松巡航日', verified: true, subtype: 'visit' },
    { id: 'PI-FLEX-D4', kind: 'plan_item', label: 'Day 4 · 灵活日（默认市区抱石）', verified: true, subtype: 'visit' },
    { id: 'PI-CHALET', kind: 'plan_item', label: 'Timberline 木屋 4 晚（虚构示例）', verified: false, subtype: 'stay' },
    { id: 'EV-BOULDERBAR-NORD', kind: 'evidence', label: 'Boulderbar Nord 票价与营业时间（已核）', verified: true, subtype: 'fare+hours', url: 'https://boulderbar-nord.example.invalid/prices' },
    { id: 'EV-STUHLECK-PASS', kind: 'evidence', label: 'Stuhleck 单日雪票 €49.00（已核）', verified: true, subtype: 'fare', url: 'https://stuhleck.example.invalid/tickets' },
    { id: 'EV-SEMMERING-PASS', kind: 'evidence', label: 'Semmering 单日雪票 €45.00（已核）', verified: true, subtype: 'fare', url: 'https://semmering.example.invalid/prices' },
    { id: 'EV-RENTAL', kind: 'evidence', label: '全套雪具租赁 €29/天（已核）', verified: true, subtype: 'fare', url: 'https://alps-gear.example.invalid/rental' },
    { id: 'EV-CHALET', kind: 'evidence', label: 'Timberline 木屋 €115/晚（超 12h 待复核）', verified: false, subtype: 'fare', url: 'https://timberline-stay.example.invalid/rates' },
    { id: 'CHK-TRAIN-0840', kind: 'pending', label: '08:40 城际列车冬季时刻表与换乘余量待复核', consequence: '若 08:40 班次取消需顺延至 09:40 班次', subtype: 'open_check' },
    { id: 'CHK-CHALET-RECHECK', kind: 'pending', label: '木屋房价证据已超 12 小时，下单前需刷新实价', consequence: '雪季周末房价可能上浮', subtype: 'open_check' },
  ],
  edges: [
    { source: 'REQ-BOULDER', target: 'PI-BOULDER-D1', relation: 'satisfies' },
    { source: 'PI-BOULDER-D1', target: 'EV-BOULDERBAR-NORD', relation: 'backed_by' },
    { source: 'REQ-SKI-FLEX', target: 'PI-SKI-D2', relation: 'satisfies' },
    { source: 'REQ-SKI-FLEX', target: 'PI-SKI-D3', relation: 'satisfies' },
    { source: 'REQ-SKI-FLEX', target: 'PI-FLEX-D4', relation: 'satisfies' },
    { source: 'PI-SKI-D2', target: 'EV-STUHLECK-PASS', relation: 'backed_by' },
    { source: 'PI-SKI-D3', target: 'EV-SEMMERING-PASS', relation: 'backed_by' },
    { source: 'PI-SKI-D2', target: 'EV-RENTAL', relation: 'backed_by' },
    { source: 'PI-FLEX-D4', target: 'EV-BOULDERBAR-NORD', relation: 'backed_by' },
    { source: 'REQ-NO-EARLY', target: 'PI-TRAIN-D2', relation: 'satisfies' },
    { source: 'PI-TRAIN-D2', target: 'CHK-TRAIN-0840', relation: 'unverified_gap' },
    { source: 'REQ-COMPANIONS', target: 'PI-CHALET', relation: 'satisfies' },
    { source: 'PI-CHALET', target: 'EV-CHALET', relation: 'backed_by', label: 'stale' },
    { source: 'PI-CHALET', target: 'CHK-CHALET-RECHECK', relation: 'unverified_gap' },
  ],
  summary: {
    total_requirements: 5,
    satisfied_requirements: 4,
    verified_evidence: 4,
    open_gaps: 2,
    verified_ratio: 0.67,
    stripped_process_count: 4,
  },
}

export const evidenceCanvas = {
  specVersion: '1.0',
  slug: 'evidence-graph',
  kind: 'graph',
  title: bi('需求与证据知识图谱', 'Requirements & Evidence Graph'),
  summary: bi(
    '直观查看每条个人要求是否已在行程中落实、每笔价格的官方出处，以及尚未核实的缺口。AI 中间比价草稿与原始提示词默认隐藏。',
    'Trace how each requirement maps to scheduled items, official evidence sources and open gaps. AI comparison drafts and raw prompts stay hidden.',
  ),
  containsAssumption: false,
  degraded: false,
  root: 'root',
  state: { _ledger: demoLedger, controls: { defaults: {}, specs: [], dayOverrides: [] }, assumptions: {}, formulas: {}, computedDefaults: {} },
  elements: {
    graph_0: {
      type: 'EvidenceGraphView',
      props: {
        title: bi('需求满足 · 证据出处 · 未核缺口', 'Requirements · Evidence · Open Gaps'),
        includeUnverifiedGaps: true,
        hideAiProcess: true,
        graph: evidenceGraph,
      },
    },
    root: { type: 'PageShell', props: { degraded: false, containsAssumption: false }, children: ['graph_0'] },
  },
}

export const demoCanvases = [
  {
    slug: 'vienna-alps-demo',
    kind: 'module',
    title: budgetCanvas.title,
    summary: budgetCanvas.summary,
  },
  {
    slug: 'vienna-bouldering',
    kind: 'topic',
    title: boulderingCanvas.title,
    summary: boulderingCanvas.summary,
  },
  {
    slug: 'evidence-graph',
    kind: 'graph',
    title: evidenceCanvas.title,
    summary: evidenceCanvas.summary,
  },
]

export const demoCanvasBySlug: Record<string, unknown> = {
  'vienna-alps-demo': budgetCanvas,
  'vienna-bouldering': boulderingCanvas,
  'evidence-graph': evidenceCanvas,
}

/** Sanitized trip context used by the CopyBridge panel (no personal data). */
export const bridgeTripContext = {
  trip_id: tripMeta.trip_id,
  title: tripMeta.title.zh,
  dates: tripMeta.dates,
  areas: tripMeta.areas,
  travelers: '2 travelers (companions: Lina & Jonas, fictional demo)',
  constraints: [
    '维也纳至少 1 场交通便利的抱石馆（可租鞋）',
    '三天雪场可按天切换 Stuhleck / Semmering，并对比联票',
    '不坐 07:30 之前的早班火车',
    '与 Lina & Jonas 同行，节奏适中、不赶路',
  ],
  days: [
    'Day 1 (2027-02-08): 抵达维也纳，Boulderbar Nord 抱石半日',
    'Day 2 (2027-02-09): 08:40 城际列车赴雪区，Stuhleck 滑雪',
    'Day 3 (2027-02-10): Semmering 轻松巡航日',
    'Day 4 (2027-02-11): 灵活日（默认维也纳市区抱石）',
    'Day 5 (2027-02-12): 返回维也纳，返程',
  ],
  open_questions: [
    '08:40 城际列车冬季时刻表与换乘余量待官网复核',
    'Timberline 木屋房价证据已超 12 小时，下单前需刷新实价',
  ],
}

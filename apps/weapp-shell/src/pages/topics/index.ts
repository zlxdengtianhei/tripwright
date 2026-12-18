import { gymCards, demoLedger } from '../../../../web-shell/src/fixtures'
import { fmtCents } from '../../utils/evaluator'

const gyms = gymCards.map(gym => {
  const entry = demoLedger.fares[gym.entryPrice.fareId!]
  const shoes = gym.rentalPrice && demoLedger.fares[gym.rentalPrice.fareId!]
  return {
    id: gym.id, name: gym.name, transit: gym.transit.zh, hours: gym.hoursText,
    price: fmtCents(entry.amountMinor), shoes: shoes ? fmtCents(shoes.amountMinor) : '需自带',
    beginner: gym.beginnerFriendly, stale: gym.entryPrice.stale || gym.hoursStale,
    evidence: gym.entryPrice.evidenceId, hoursEvidence: gym.hoursEvidenceId,
  }
})

Page({
  data: {
    gyms,
    outline: [
      { need: '地铁直达且能租鞋', result: 'Boulderbar Nord，U4 出站步行 4 分钟', ref: gyms[0].evidence },
      { need: '新手优先考虑低票价', result: 'Blockfabrik Süd，三馆中单次门票最低', ref: gyms[1].evidence },
      { need: '出发前复核营业时间', result: 'Kletterhalle West 的记录已过期', ref: gyms[2].hoursEvidence },
    ],
  },
})

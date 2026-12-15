import { describe, expect, it } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import Scanner from '../pages/Scanner'
import SystemHealth from '../pages/SystemHealth'
import { RiskControl } from '../pages/Other'
import { StateChip } from '../components/ui'
import { STATUS, envelope, marketData, mockApi, renderAt } from './helpers'

const fail = (check: string, state: string, reason: string) =>
  ({ check, state, status: state === 'UNKNOWN' ? 'unknown' : 'fail', reason, source: `source of ${check}`, as_of: '2026-11-28T00:00:00+05:30' })
const ctl = (check: string, state: string) => ({ check, state, status: 'pass', detail: `${check} detail`, source: 'manifest', as_of: '2026-11-28T00:00:00+05:30' })

const LONG = {
  symbol: 'SYN-TREND-UP', series: 'EQ', candidate: 'long', price: { change_pct: 2.69, last_price: 857.05 },
  classification: 'trending_up', classification_reasons: ['up'], momentum_reasons: ['rvol'],
  indicators: {}, data_quality: 'ok', trading_eligibility: 'eligible',
  restrictions: [ctl('mis', 'VERIFIED'), ctl('surveillance', 'RESTRICTED')], short_selling: null,
  long_eligibility: { status: 'eligible', failed: [] },
  short_eligibility: { status: 'ineligible', failed: [fail('short_selling', 'UNKNOWN', 'short permission unknown')] },
  corporate_actions: { status: 'no_event', detail: 'none', price_basis: 'unadjusted', source: 'manifest' },
}
const EXCLUDED = [
  { symbol: 'SYN-TREND-DOWN', stages: ['trading_eligibility'], reasons: ['short not eligible: short_selling UNKNOWN: x'],
    long_eligibility: { status: 'eligible', failed: [] },
    short_eligibility: { status: 'ineligible', failed: [fail('short_selling', 'UNKNOWN', 'short-selling permission unknown')] } },
  { symbol: 'SYN-SPLIT', stages: ['ranking', 'trading_eligibility'], reasons: ['not eligible: corporate_actions fail: demerger'],
    long_eligibility: { status: 'ineligible', failed: [fail('corporate_actions', 'BLOCKED', 'demerger on 2026-11-20: unsupported type')] },
    short_eligibility: { status: 'ineligible', failed: [fail('corporate_actions', 'BLOCKED', 'demerger on 2026-11-20: unsupported type')] } },
  { symbol: 'SYN-OLD', stages: ['classification'], reasons: ['sideways'] },
]
function detail(over: Record<string, unknown> = {}) {
  return { label: 'SYNTHETIC', as_of: '2026-11-27T12:00:00+05:30', source: 'replay:synthetic', data_label: 'SYNTHETIC',
           status: 'ok', entries_allowed: true, problems: [], phase: 'open', day_status: 'trading_day',
           config_version: '0.7.0', code_version: '0.10.0', summary: { stocks: 3 }, dataset: { kind: 'synthetic' },
           long_candidates: [LONG], short_candidates: [], top_gainers: [], top_losers: [], excluded: EXCLUDED,
           declaration_source: 'manifest', reference_dataset: null, ...over }
}
const LIST = { label: 'SYSTEM', note: '', scans: [{ date: '2026-11-27', file: '1200-x.json', as_of: '2026-11-27T12:00:00+05:30',
  source: 'replay', status: 'ok', data_label: null, label: 'SYNTHETIC', dataset: 'demo', summary: null }] }

describe('state labels', () => {
  it('the five per-stock states render as themselves; anything missing is UNKNOWN', () => {
    for (const s of ['VERIFIED', 'RESTRICTED', 'UNVERIFIED', 'UNKNOWN', 'BLOCKED']) {
      const { unmount } = render(<StateChip state={s} />)
      expect(screen.getByTestId('state-chip')).toHaveTextContent(s)
      unmount()
    }
    render(<StateChip state={null} />)
    expect(screen.getByTestId('state-chip')).toHaveTextContent('UNKNOWN')
  })
})

describe('Scanner: long and short eligibility', () => {
  it('candidates show both sides and each restriction state', async () => {
    mockApi({ '/api/scanner/scans/': detail(), '/api/scanner/scans': LIST })
    renderAt(<Scanner />)
    const long = await screen.findByRole('region', { name: /Long candidates/ })
    const chips = within(long).getAllByTestId('side-chip').map((c) => c.textContent)
    expect(chips).toEqual(['ELIGIBLE', 'INELIGIBLE'])
    const states = within(long).getAllByTestId('state-chip').map((c) => c.textContent)
    expect(states).toEqual(['VERIFIED', 'RESTRICTED'])
  })

  it('excluded stocks show both decisions and the failed controls; details carry source and time', async () => {
    mockApi({ '/api/scanner/scans/': detail(), '/api/scanner/scans': LIST })
    renderAt(<Scanner />)
    const excl = await screen.findByRole('region', { name: /Excluded \(3\)/ })
    const row = within(excl).getByRole('button', { name: 'SYN-TREND-DOWN' }).closest('tr')!
    expect(within(row).getAllByTestId('side-chip').map((c) => c.textContent)).toEqual(['ELIGIBLE', 'INELIGIBLE'])
    expect(row).toHaveTextContent('short_selling')
    expect(within(row).getByTestId('state-chip')).toHaveTextContent('UNKNOWN')
    const split = within(excl).getByRole('button', { name: 'SYN-SPLIT' }).closest('tr')!
    expect(within(split).getByTestId('state-chip')).toHaveTextContent('BLOCKED')
    await userEvent.click(within(excl).getByRole('button', { name: 'SYN-SPLIT' }))
    const det = screen.getByRole('region', { name: 'Eligibility detail · SYN-SPLIT' })
    const longF = within(det).getByTestId('failures-Long')
    expect(longF).toHaveTextContent('demerger on 2026-11-20: unsupported type')
    expect(longF).toHaveTextContent('source of corporate_actions')
    expect(longF).toHaveTextContent('2026-11-28 00:00')
    expect(within(det).getByTestId('failures-Short')).toHaveTextContent('BLOCKED')
  })

  it('older audits without side decisions say so instead of inventing them', async () => {
    mockApi({ '/api/scanner/scans/': detail(), '/api/scanner/scans': LIST })
    renderAt(<Scanner />)
    const excl = await screen.findByRole('region', { name: /Excluded \(3\)/ })
    const row = within(excl).getByRole('button', { name: 'SYN-OLD' }).closest('tr')!
    expect(within(row).getAllByTestId('side-chip').map((c) => c.textContent)).toEqual(['NOT RECORDED', 'NOT RECORDED'])
    expect(row).toHaveTextContent('not recorded')
    await userEvent.click(within(excl).getByRole('button', { name: 'SYN-OLD' }))
    expect(screen.getByRole('region', { name: 'Eligibility detail · SYN-OLD' })).toHaveTextContent('not recorded in this audit')
    expect(screen.getByRole('region', { name: 'Eligibility detail · SYN-OLD' })).not.toHaveTextContent('ELIGIBLE')
  })
})

const SOURCES = {
  controls: ['mis', 'surveillance', 'short_selling', 'corporate_actions'].map((c) => ({
    control: c, applies_to: c === 'short_selling' ? 'short only' : 'long and short',
    effect_when_not_verified: c === 'short_selling' ? 'blocks shorts; longs unaffected' : 'blocks long and short intraday',
    synthetic_replay: 'declared per instrument by the dataset manifest (generator v4)',
    live: { state: 'UNKNOWN', passes: false, detail: `${c} unknown live`, source: 'none: no source for live data' },
    real_replay: { state: 'UNKNOWN', passes: false, detail: `${c} unknown replay`, source: 'none' },
  })),
  surveillance_rules: [{ classification: 'GSM', restriction: 'trade-for-trade', effect: { long: 'blocked', short: 'blocked' },
                         verified: false, source: 'not verified against a current NSE circular' }],
  corporate_actions: { supported_types: ['bonus', 'split'], adjustment: 'verified factor only, in memory', unresolved: 'every other type' },
}
const SERIES = { file: 'data/instruments/NSE.json.gz', nse_eq_rows: 9945, fetch_record: false, fresh_after: '06:30', state: 'UNKNOWN',
                 effect: 'live series pass only with a fresh file',
                 freshness: { status: 'unknown', fetched_at: null, detail: 'no fetch record (NSE.meta.json)' } }
const decision = { status: 'NOT READY', critical_controls: 15, unresolved: 11, unresolved_by_status: {}, unresolved_ids: [] }
function audit(probes: Record<string, unknown>) {
  return envelope({ audit_date: '2026-12-03', scope: 's', status_labels: {}, status_counts: {}, controls: [],
                    overall: { status: 'NOT READY', live_intraday: decision, backtest: decision, rule: 'r' },
                    historical_data: { verified_on_disk: [], documented_not_verified: [], assumptions_and_unknowns: [], answers: {} },
                    probes: { coverage: { members: 0, with_intraday: 0, with_daily: 0, without_any: 0, intraday_interval_minutes: 5, per_symbol: [] },
                              calendar: { years: {} }, ...probes }, document: 'd' }, 'SYSTEM', { exit_code: 1 })
}
const HEALTH = { '/api/health': { ok: true, api_version: '0.2.0', read_only: true }, '/api/system/status': STATUS,
                 '/api/system/market-data': marketData('healthy', 'healthy'), '/api/system/history-cache': 'PENDING',
                 '/api/system/tests': 'PENDING', '/api/system/sources': 'PENDING', '/api/system/permissions': 'PENDING',
                 '/api/system/universe': 'PENDING' }

describe('System Health: current series and corporate actions', () => {
  it('shows the series file freshness and the corporate-action state from Python', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': audit({ series_master: SERIES, restriction_sources: SOURCES }) })
    renderAt(<SystemHealth />)
    const p = await screen.findByTestId('series-ca')
    expect(p).toHaveTextContent('Fetch recordnone')
    expect(p).toHaveTextContent('no fetch record (NSE.meta.json)')
    expect(p).toHaveTextContent('after 06:30 IST')
    expect(p).toHaveTextContent('corporate_actions unknown live')
    expect(p).toHaveTextContent('bonus, split: verified factor only, in memory')
    expect(within(p).getAllByTestId('state-chip').map((c) => c.textContent)).toEqual(['UNKNOWN', 'UNKNOWN', 'UNKNOWN'])
  })

  it('missing probes are reported, not guessed', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': audit({}) })
    renderAt(<SystemHealth />)
    const panel = await screen.findByRole('region', { name: 'Current series · corporate actions' })
    await waitFor(() => expect(panel).toHaveTextContent('did not report'))
    expect(within(panel).queryByTestId('state-chip')).toBeNull()
  })
})

describe('Risk Control: MIS, surveillance and short selling separately', () => {
  it('one row each with live and replay states and the effect', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/system/readiness': audit({ series_master: SERIES, restriction_sources: SOURCES }) })
    renderAt(<RiskControl />)
    const t = await screen.findByTestId('restriction-sources')
    for (const c of ['mis', 'surveillance', 'short_selling']) {
      const row = within(t).getByTestId(`restriction-${c}`)
      expect(within(row).getAllByTestId('state-chip').map((x) => x.textContent)).toEqual(['UNKNOWN', 'UNKNOWN'])
    }
    expect(within(t).queryByTestId('restriction-corporate_actions')).toBeNull()
    expect(within(t).getByTestId('restriction-short_selling')).toHaveTextContent('blocks shorts; longs unaffected')
    const rules = within(t).getByTestId('surveillance-rules')
    expect(rules).toHaveTextContent('GSM')
    expect(within(rules).getByTestId('state-chip')).toHaveTextContent('UNVERIFIED')
    expect(t).toHaveTextContent('never allows a trade')
  })

  it('API offline: no restriction state is shown', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/system/readiness': 'NETWORK' })
    renderAt(<RiskControl />)
    const panel = await screen.findByRole('region', { name: /Per-stock restrictions/ })
    await waitFor(() => expect(within(panel).getByRole('alert')).toHaveTextContent('API offline'))
    expect(within(panel).queryByTestId('state-chip')).toBeNull()
  })
})

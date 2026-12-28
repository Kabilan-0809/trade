import { describe, expect, it } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import MarketOverview from '../pages/MarketOverview'
import Scanner from '../pages/Scanner'
import SystemHealth from '../pages/SystemHealth'
import { AIControlCentre } from '../pages/Other'
import { Layout } from '../components/Layout'
import { STATUS, envelope, marketData, mockApi, renderAt, withoutDocRefs } from './helpers'

const QUOTE = {
  instrument_key: 'NSE_INDEX|Nifty 50', last_price: 25602.2, last_trade_time: '2026-12-03T10:00:00+05:30',
  net_change: -46.15, ohlc: { open: 25779.85, high: 25820, low: 25480.75, close: 25602.2 },
  freshness: { status: 'fresh', age_seconds: 1 },
}
const CLOCK = envelope({ now_ist: '2026-12-03T10:00:00+05:30', phase: 'open', day_status: 'trading_day', is_trading_day: true,
  closed_reason: null, minutes_to_open: null, minutes_to_close: 330, next_open_ist: '2026-12-04T09:15:00+05:30',
  calendar_status: 'provider' }, 'SYSTEM')

function expectNoInventedValues() {
  for (const el of screen.queryAllByTestId('unavailable')) {
    expect(withoutDocRefs(el.textContent ?? '')).not.toMatch(/\d|₹/)
  }
}

describe('unavailable panels', () => {
  it.each([
    ['AI Control Centre', <AIControlCentre />],
  ])('%s explains what is missing and shows no values', async (_name, page) => {
    mockApi({ '/api/system/status': STATUS })
    renderAt(page)
    await waitFor(() => expect(screen.getAllByTestId('unavailable').length).toBeGreaterThan(0))
    for (const el of screen.getAllByTestId('unavailable')) expect(el.textContent!.length).toBeGreaterThan(40)
    expectNoInventedValues()
    expect(document.body.textContent).not.toMatch(/₹|P&L:\s*\d|equity curve:\s*\d/i)
  })

  it('Market Overview: breadth and gainers are unavailable with reasons', async () => {
    mockApi({ '/api/market/indices': envelope({ phase: 'open', quotes: [QUOTE] }), '/api/system/clock': CLOCK,
              '/api/system/universe': 'PENDING', '/api/system/calendar': 'PENDING' })
    renderAt(<MarketOverview />)
    const breadth = screen.getByRole('region', { name: 'Market Breadth' })
    expect(within(breadth).getByTestId('unavailable')).toHaveTextContent('no breadth capability')
    const movers = screen.getByRole('region', { name: 'Top Gainers / Losers' })
    expect(within(movers).getByTestId('unavailable')).toHaveTextContent('live scanning is blocked')
    expectNoInventedValues()
  })
})

describe('Market Overview data states', () => {
  it('shows live index values with the LIVE label', async () => {
    mockApi({ '/api/market/indices': envelope({ phase: 'open', quotes: [QUOTE] }), '/api/system/clock': CLOCK,
              '/api/system/universe': 'PENDING', '/api/system/calendar': 'PENDING' })
    renderAt(<MarketOverview />)
    const panel = screen.getByRole('region', { name: 'Indices' })
    await waitFor(() => expect(within(panel).getByText('NIFTY 50')).toBeInTheDocument())
    expect(within(panel).getByTestId('data-badge')).toHaveAttribute('data-label', 'LIVE')
    expect(panel).toHaveTextContent('25,602.20')
  })

  it('API failure: an error with retry, no index values, no badge', async () => {
    mockApi({ '/api/market/indices': 'NETWORK', '/api/system/clock': CLOCK,
              '/api/system/universe': 'PENDING', '/api/system/calendar': 'PENDING' })
    renderAt(<MarketOverview />)
    const panel = screen.getByRole('region', { name: 'Indices' })
    await waitFor(() => expect(within(panel).getByRole('alert')).toHaveTextContent('API offline'))
    expect(within(panel).getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(within(panel).queryByTestId('data-badge')).toBeNull()
    expect(panel.textContent).not.toMatch(/\d{2},\d{3}/)
  })

  it('loading state is shown while waiting', () => {
    mockApi({ '/api/': 'PENDING' })
    renderAt(<MarketOverview />)
    expect(within(screen.getByRole('region', { name: 'Indices' })).getByRole('status')).toHaveTextContent('Loading')
  })
})

// ------------------------------------------------------------------ scanner
const CANDIDATE = {
  symbol: 'SYN-TREND-UP', series: 'EQ', candidate: 'long', price: { change_pct: 2.69, last_price: 857.05 },
  classification: 'trending_up', classification_reasons: ['trending up: EMA 9 854.08 > EMA 21 850.20'],
  momentum_reasons: ['relative volume 2.08 >= 1.5'],
  indicators: { ema_9: { value: 854.08, status: 'valid' } }, data_quality: 'ok', trading_eligibility: 'eligible',
  short_selling: null,
}
function scanDetail(over: Record<string, unknown> = {}) {
  return {
    label: 'SYNTHETIC', as_of: '2026-11-27T12:00:00+05:30', source: 'replay:synthetic',
    data_label: 'SYNTHETIC DATA - not NSE market data', status: 'ok', entries_allowed: true, problems: [],
    phase: 'open', day_status: 'trading_day', config_version: '0.6.0', code_version: '0.10.0',
    summary: { stocks: 16, long_candidates: 1 }, dataset: { kind: 'synthetic', name: 'demo' },
    long_candidates: [CANDIDATE], short_candidates: [], top_gainers: [], top_losers: [], excluded: [],
    declaration_source: 'manifest', reference_dataset: null, ...over,
  }
}
function scanList(label = 'SYNTHETIC') {
  return { label: 'SYSTEM', note: '', scans: [{ date: '2026-11-27', file: '1200-x.json', as_of: '2026-11-27T12:00:00+05:30',
    source: 'replay', status: 'ok', data_label: null, label, dataset: 'demo', summary: null }] }
}

describe('Scanner', () => {
  it('synthetic results cannot be mistaken for live NSE candidates', async () => {
    mockApi({ '/api/scanner/scans/': scanDetail(), '/api/scanner/scans': scanList() })
    renderAt(<Scanner />)
    const banner = await screen.findByTestId('not-live-banner')
    expect(banner).toHaveTextContent('SYNTHETIC TEST DATA — NOT NSE MARKET DATA')
    expect(banner).toHaveTextContent('must never be traded')
    const long = screen.getByRole('region', { name: /Long candidates \(1\) · synthetic test data/ })
    expect(within(long).getByTestId('data-badge')).toHaveAttribute('data-label', 'SYNTHETIC')
    expect(within(long).getByText('SYN-TREND-UP')).toBeInTheDocument()
    const labels = screen.getAllByTestId('data-badge').map((b) => b.getAttribute('data-label'))
    expect(labels.length).toBeGreaterThanOrEqual(7)
    expect(new Set(labels)).toEqual(new Set(['SYNTHETIC']))
    expect(screen.queryByText(/^LIVE$/)).toBeNull()
  })

  it('a replay of real cached data is labelled HISTORICAL REPLAY and not live', async () => {
    mockApi({ '/api/scanner/scans/': scanDetail({ label: 'HISTORICAL REPLAY', data_label: null,
                                                  dataset: { kind: 'real', name: 'history' } }),
              '/api/scanner/scans': scanList('HISTORICAL REPLAY') })
    renderAt(<Scanner />)
    expect(await screen.findByTestId('not-live-banner')).toHaveTextContent('HISTORICAL REPLAY — NOT LIVE')
    const labels = screen.getAllByTestId('data-badge').map((b) => b.getAttribute('data-label'))
    expect(new Set(labels)).toEqual(new Set(['HISTORICAL REPLAY']))
  })

  it('no saved scans: an explanation, not an empty table', async () => {
    mockApi({ '/api/scanner/scans': { label: 'SYSTEM', note: '', scans: [] } })
    renderAt(<Scanner />)
    expect(await screen.findByTestId('unavailable')).toHaveTextContent('No saved scans')
  })

  it('an empty scan (zero candidates) is a valid result', async () => {
    mockApi({ '/api/scanner/scans/': scanDetail({ long_candidates: [], summary: { stocks: 3 } }),
              '/api/scanner/scans': scanList() })
    renderAt(<Scanner />)
    expect(await screen.findByText('No long candidates in this scan (a valid result).')).toBeInTheDocument()
    expect(screen.getByText('No short candidates in this scan (a valid result).')).toBeInTheDocument()
  })

  it('an older audit without newer fields renders with "not recorded"', async () => {
    mockApi({ '/api/scanner/scans/': scanDetail({ data_label: null, declaration_source: null, top_gainers: null,
                                                  top_losers: null, excluded: null, summary: null, problems: null,
                                                  day_status: null }),
              '/api/scanner/scans': scanList() })
    renderAt(<Scanner />)
    expect(await screen.findByTestId('not-live-banner')).toHaveTextContent('Synthetic test dataset')
    expect(screen.getByText('— (not recorded in this audit)')).toBeInTheDocument()
    expect(screen.getAllByText('This older audit has no ranking lists.')).toHaveLength(2)
    expect(screen.getByText('This audit has no summary.')).toBeInTheDocument()
  })

  it('list failure shows an error, never a table', async () => {
    mockApi({ '/api/scanner/scans': { __status: 500, detail: 'internal error' } })
    renderAt(<Scanner />)
    expect(await screen.findByRole('alert')).toHaveTextContent('API error')
    expect(screen.queryByRole('table')).toBeNull()
  })
})

// ------------------------------------------------------------------ health
describe('System Health: verification vs current health', () => {
  const base = { '/api/health': { ok: true, api_version: '0.2.0', read_only: true }, '/api/system/status': STATUS,
                 '/api/system/history-cache': 'PENDING', '/api/system/tests': 'PENDING',
                 '/api/system/sources': 'PENDING', '/api/system/permissions': 'PENDING', '/api/system/universe': 'PENDING' }

  it('healthy now and the historical record shown separately', async () => {
    mockApi({ ...base, '/api/system/market-data': marketData('healthy', 'healthy') })
    renderAt(<SystemHealth />)
    expect(await screen.findByTestId('md-current')).toHaveTextContent('HEALTHY')
    const hist = screen.getByRole('region', { name: 'Live verification · historical record' })
    expect(hist).toHaveTextContent('passed')
    expect(hist).toHaveTextContent('2026-12-03 11:38 – 11:46 IST')
    expect(hist).toHaveTextContent('does not mean the provider is healthy now')
  })

  it('a failed current check is DEGRADED even though the past verification passed', async () => {
    mockApi({ ...base, '/api/system/market-data': marketData('degraded', 'check_failed') })
    renderAt(<SystemHealth />)
    const current = await screen.findByTestId('md-current')
    expect(current).toHaveTextContent('DEGRADED')
    expect(current).not.toHaveTextContent('HEALTHY')
    expect(screen.getByRole('region', { name: 'Live verification · historical record' })).toHaveTextContent('passed')
  })

  it('an Analytics Token without a declared date shows expiry UNKNOWN', async () => {
    const m = marketData('healthy', 'healthy')
    Object.assign(m.current_check, { token_type: 'ANALYTICS', token_expiry: 'UNKNOWN' })
    mockApi({ ...base, '/api/system/market-data': m })
    renderAt(<SystemHealth />)
    expect(await screen.findByText(/ANALYTICS · expires UNKNOWN/)).toBeInTheDocument()
  })

  it('a stale check is not shown as healthy', async () => {
    mockApi({ ...base, '/api/system/market-data': marketData('stale', 'stale') })
    renderAt(<SystemHealth />)
    expect(await screen.findByTestId('md-current')).toHaveTextContent('CHECK STALE')
  })

  it('no recorded verification: UNVERIFIED', async () => {
    mockApi({ ...base, '/api/system/market-data': marketData('unverified', 'healthy', null) })
    renderAt(<SystemHealth />)
    expect(await screen.findByTestId('md-current')).toHaveTextContent('UNVERIFIED')
    const hist = screen.getByRole('region', { name: 'Live verification · historical record' })
    expect(within(hist).getByTestId('unavailable')).toHaveTextContent('No live verification is recorded')
  })

  it('top bar shows UNKNOWN when the API cannot be reached', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/system/market-data': 'NETWORK' })
    renderAt(<Layout><div /></Layout>)
    await waitFor(() => expect(screen.getByTestId('md-state')).toHaveTextContent('UNKNOWN'))
    expect(screen.getByTestId('md-state')).not.toHaveTextContent('HEALTHY')
  })
})

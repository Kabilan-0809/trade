import { describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { HistoricalCoveragePanel, type Coverage } from '../components/HistoricalCoverage'
import { ApiFailure, type ApiState, type Envelope } from '../lib/api'
import SystemHealth from '../pages/SystemHealth'
import { envelope, mockApi, renderAt } from './helpers'

const iv = (pct: number | null, received: number, expected: number) => ({
  earliest: '2022-01-03T09:15:00+05:30', latest: '2026-11-30T15:29:00+05:30', periods_with_data: ['2022-01', '2026-11'],
  expected, received, missing: expected - received, completeness_pct: pct, zero_volume: 3, duplicates: 0, invalid_ohlc: 0,
})
const REPORT: Coverage = {
  label: 'PILOT - not Nifty 500 readiness', started_at: '2026-12-03T19:45:00+05:30', finished_at: '2026-12-03T19:50:00+05:30',
  report_file: 'runtime/qualification/upstox-v3-pilot-20261203-1945.json',
  requests: { candle_requests: 435, ok: 430, errors: 5, seconds: 300.2, error_codes: { UDAPI1148: 3, UDAPI100011: 2 } },
  adjustment_summary: { by_event_type: { bonus: { unadjusted: 2 }, demerger: { 'not classifiable by gap (no price factor)': 2 } },
                        raw_values_equal: 5, raw_values_compared: 5 },
  session_reference: { source: 'Upstox daily bars of NIFTY 50', daily_sessions: 6600, first: '2000-01-03', last: '2026-12-03' },
  stocks: [
    { symbol: 'RELIANCE', category: 'liquid; bonus', series: 'EQ', has_derivatives: true, first_daily_bar: '2000-01-03',
      daily: { earliest: '2000-01-03T00:00:00+05:30', latest: '2026-12-03T00:00:00+05:30', sessions: 6600, missing: 0, unexplained_gaps: 0 },
      intraday: { '1': iv(100, 9000, 9000), '5': iv(99.5, 1990, 2000), '15': iv(98.12, 589, 600) },
      corporate_actions: [{ type: 'bonus', ex_date: '2024-10-28', verdict: 'unadjusted' }],
      validation_failures: [], api_errors: 0, last_successful_request: '2026-12-03T19:46:10+05:30' },
    { symbol: 'HEGRAPHITE', category: 'series BE', series: 'BE', has_derivatives: false, first_daily_bar: '2000-01-03',
      daily: { earliest: '2000-01-03T00:00:00+05:30', latest: '2026-12-03T00:00:00+05:30', sessions: 6500, missing: 4, unexplained_gaps: 1 },
      intraday: { '1': iv(null, 0, 0) }, corporate_actions: [],
      validation_failures: ['daily missing sessions after first bar: 4'], api_errors: 1, last_successful_request: null },
  ],
}
const q = (data: Envelope<Coverage> | null, error: ApiFailure | null = null): ApiState<Envelope<Coverage>> =>
  ({ data, error, loading: false, fetchedAt: null, reload: vi.fn() })

describe('Historical data coverage (pilot)', () => {
  it('labels the pilot and shows Python values unchanged', () => {
    render(<HistoricalCoveragePanel q={q(envelope(REPORT, 'SYSTEM') as Envelope<Coverage>)} />)
    expect(screen.getByTestId('pilot-badge')).toHaveTextContent('PILOT · NOT NIFTY 500 READINESS')
    expect(screen.getByTestId('historical-coverage')).toHaveTextContent('PILOT - not Nifty 500 readiness')
    const rel = within(screen.getByTestId('coverage-RELIANCE'))
    expect(rel.getByText('100.00%')).toBeInTheDocument()
    expect(rel.getByText('98.12%')).toBeInTheDocument()
    expect(rel.getByText('unadjusted')).toBeInTheDocument()
    expect(rel.getByText('none')).toBeInTheDocument()
    expect(screen.getByTestId('adjustment-summary')).toHaveTextContent('raw NSE values equal 5 of 5')
    expect(screen.getByText(/430 ok · 5 failed of 435/)).toBeInTheDocument()
    expect(screen.getByText(/UDAPI1148×3/)).toBeInTheDocument()
  })

  it('shows failures, untested intervals and missing values without inventing any', () => {
    render(<HistoricalCoveragePanel q={q(envelope(REPORT, 'SYSTEM') as Envelope<Coverage>)} />)
    const be = within(screen.getByTestId('coverage-HEGRAPHITE'))
    expect(be.getByText('BE')).toBeInTheDocument()
    expect(be.getByText('n/a')).toBeInTheDocument()
    expect(be.getAllByText('not tested')).toHaveLength(2)
    expect(be.getByText('none tested')).toBeInTheDocument()
    expect(be.getByText('1 API error(s)')).toBeInTheDocument()
    expect(be.getByText('daily missing sessions after first bar: 4')).toBeInTheDocument()
    expect(be.getByText('—')).toBeInTheDocument()
  })

  it('without a report shows an unavailable state, no table', () => {
    render(<HistoricalCoveragePanel q={q(envelope({ report: null, note: 'no qualification report yet' }, 'SYSTEM') as Envelope<Coverage>)} />)
    expect(screen.getByText('No pilot report')).toBeInTheDocument()
    expect(screen.queryByTestId('coverage-table')).toBeNull()
  })

  it('API failure shows the error with Retry and no values', () => {
    render(<HistoricalCoveragePanel q={q(null, new ApiFailure('Failed to fetch', null))} />)
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument()
    expect(screen.queryByTestId('coverage-table')).toBeNull()
  })

  it('System Health requests the saved pilot report', async () => {
    const { calls } = mockApi({ '/api/system/historical-coverage': envelope(REPORT, 'SYSTEM') })
    renderAt(<SystemHealth />)
    expect(await screen.findByTestId('coverage-RELIANCE')).toBeInTheDocument()
    expect(calls.some((c) => c.startsWith('/api/system/historical-coverage'))).toBe(true)
  })
})

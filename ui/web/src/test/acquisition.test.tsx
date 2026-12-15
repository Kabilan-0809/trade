import { describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { AcquisitionPanel, MisFilePanel, type Acquisition, type MisShow } from '../components/Acquisition'
import { ApiFailure, type ApiState, type Envelope } from '../lib/api'
import SystemHealth from '../pages/SystemHealth'
import { envelope, mockApi, renderAt } from './helpers'

const ACQ: Acquisition = {
  dataset_version: 'upstox-v3-1m-v001', created_at: '2026-12-03T20:22:35+05:30', dataset_root: 'data/history/versions/upstox-v3-1m-v001',
  versions: ['upstox-v3-1m-v001'], price_basis: 'UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD', volume_basis: 'UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD',
  volume_basis_file: 'runtime/acquisition/volume-basis-20261203-2018.json',
  requested_range: { from: '2022-01-01', to: '2026-12-02', note: 'per stock from its first available date' },
  universe_basis: 'CURRENT_CONSTITUENTS_AS_OF_2026-12-03', survivorship: 'Not point-in-time; survivorship bias.',
  corporate_action_status: 'UNRESOLVED for dividends, demergers',
  totals: { instruments: 504, state_complete: 4, state_in_progress: 1, state_pending: 499, units_downloaded: 260, units_validated: 259,
            units_validation_failed: 1, sessions_downloaded: 5000, sessions_backtest_eligible: 4700, sessions_closing_window: 33,
            candles_received: 1800000, candles_expected: 1810000, missing_minutes: 900 },
  requests: 265, run_count: 2, download_hours: 0.12, storage_gb: 0.16, failed_request_count: 1,
  failed_requests: [{ symbol: 'ABB', month: '2023-02', at: '2026-12-03T20:40:00+05:30', code: 'UDAPI10005', error: 'ProviderError: rate limited' }],
  exceptions: [{ symbol: 'DRREDDY', type: 'quarantine', detail: '1m/5m/15m/1d 2024-10-17..2024-10-17' }], exception_count: 1,
  definitions: { downloaded: 'request ok and data stored', validated: 'checksums re-read', backtest_eligible_session: 'not quarantined' },
  instruments: [
    { symbol: 'RELIANCE', kind: 'equity', instrument_key: 'NSE_EQ|INE002A01018', isin: 'INE002A01018', state: 'complete', first_daily_bar: '2022-01-03',
      listed_before_start: true, identity_valid_from: null, first_session: '2022-01-03', last_session: '2026-12-02', months_planned: 60,
      months_validated: 60, months_failed: 0, months_validation_failed: 0, completed_ranges: [['2022-01', '2026-12']], pending_ranges: [],
      sessions: 1220, candles_received: 457000, candles_expected: 457100, missing_minutes: 100, missing_sessions: 0,
      closing_window_sessions: 33, basis_dates: ['2026-12-03'], eligibility: {}, backtest_eligible_sessions: 1215 },
    { symbol: 'HEGRAPHITE', kind: 'equity', instrument_key: 'NSE_EQ|INE0Y9J01020', isin: 'INE0Y9J01020', state: 'pending', first_daily_bar: null,
      listed_before_start: null, identity_valid_from: '2026-11-27', first_session: null, last_session: null, months_planned: null,
      months_validated: 0, months_failed: 0, months_validation_failed: 0, completed_ranges: [], pending_ranges: [],
      sessions: 0, candles_received: 0, candles_expected: 0, missing_minutes: 0, missing_sessions: 0,
      closing_window_sessions: 0, basis_dates: [], eligibility: {}, backtest_eligible_sessions: 0 },
  ],
}
const MIS: MisShow = {
  mis_file: { available: true, fresh: false, freshness: 'published 2026-12-03T08:30+05:30, not for the session of 2026-12-04', session_date: '2026-12-04',
              fetched_at: '2026-12-03T20:24:42+05:30', last_modified_ist: '2026-12-03T08:30:03+05:30', rows: 1373 },
  states: { UNVERIFIED: 501 }, members: 501, not_in_file: [], interpretation: 'presence = MIS available today only',
  suspended: { members_suspended_by_exchange_token: [], problem: null, file: { fetched_at: '2026-12-03T20:24:42+05:30' } },
}
const q = <T,>(data: Envelope<T> | null, error: ApiFailure | null = null): ApiState<Envelope<T>> =>
  ({ data, error, loading: false, fetchedAt: null, reload: vi.fn() })

describe('Historical acquisition panel', () => {
  it('shows version, price basis and progress from Python unchanged', () => {
    render(<AcquisitionPanel q={q(envelope(ACQ, 'SYSTEM') as Envelope<Acquisition>)} />)
    expect(screen.getByTestId('dataset-version')).toHaveTextContent('upstox-v3-1m-v001')
    expect(screen.getByTestId('price-basis')).toHaveTextContent('UPSTOX_SPLIT_BONUS_ADJUSTED_AS_OF_DOWNLOAD')
    expect(screen.getByTestId('survivorship-badge')).toHaveTextContent('SURVIVORSHIP BIAS')
    expect(screen.getByTestId('acq-progress')).toHaveTextContent('4 complete · 1 in progress · 499 pending')
    expect(screen.getByTestId('acq-storage')).toHaveTextContent('0.16 GB')
    expect(screen.getByTestId('acq-failed')).toHaveTextContent('ABB 2023-02')
    const rel = within(screen.getByTestId('acq-RELIANCE'))
    expect(rel.getByText('2022-01…2026-12')).toBeInTheDocument()
    expect(rel.getByText('complete')).toBeInTheDocument()
  })

  it('distinguishes downloaded, validated and backtest-eligible data', () => {
    render(<AcquisitionPanel q={q(envelope(ACQ, 'SYSTEM') as Envelope<Acquisition>)} />)
    expect(screen.getByTestId('acq-validation')).toHaveTextContent('units downloaded 260 · validated 259 · validation failed 1')
    expect(screen.getByTestId('acq-eligible')).toHaveTextContent('downloaded 5,000 · backtest-eligible 4,700')
    const heg = within(screen.getByTestId('acq-HEGRAPHITE'))
    expect(heg.getByText('pending')).toBeInTheDocument()
    expect(heg.getByText('id≥2026-11-27')).toBeInTheDocument()
  })

  it('without a dataset shows unavailable and no table; API failure shows retry', () => {
    const { unmount } = render(<AcquisitionPanel q={q(envelope({ dataset: null, note: 'no dataset version yet' }, 'SYSTEM') as Envelope<Acquisition>)} />)
    expect(screen.getByText('No dataset version')).toBeInTheDocument()
    expect(screen.queryByTestId('acq-table')).toBeNull()
    unmount()
    render(<AcquisitionPanel q={q<Acquisition>(null, new ApiFailure('Failed to fetch', null))} />)
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument()
  })

  it('MIS file staleness is shown as STALE', () => {
    render(<MisFilePanel q={q(envelope(MIS, 'SYSTEM') as Envelope<MisShow>)} />)
    expect(screen.getByTestId('mis-fresh')).toHaveTextContent('STALE')
    expect(screen.getByTestId('mis-file')).toHaveTextContent('UNVERIFIED 501')
  })

  it('System Health requests acquisition status and MIS freshness', async () => {
    const { calls } = mockApi({ '/api/system/acquisition': envelope(ACQ, 'SYSTEM'), '/api/system/mis': envelope(MIS, 'SYSTEM') })
    renderAt(<SystemHealth />)
    expect(await screen.findByTestId('acq-RELIANCE')).toBeInTheDocument()
    expect(await screen.findByTestId('mis-fresh')).toBeInTheDocument()
    expect(calls.some((c) => c.startsWith('/api/system/acquisition'))).toBe(true)
  })
})

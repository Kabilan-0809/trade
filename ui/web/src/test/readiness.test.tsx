import { describe, expect, it } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import SystemHealth from '../pages/SystemHealth'
import { RiskControl } from '../pages/Other'
import { decisionText, type Control, type Readiness } from '../components/Readiness'
import { STATUS, envelope, marketData, mockApi, renderAt } from './helpers'

const LABELS = {
  implemented_verified: 'IMPLEMENTED AND VERIFIED', implemented_unverified: 'IMPLEMENTED BUT UNVERIFIED',
  missing: 'MISSING', blocked_by_permission: 'BLOCKED BY PERMISSION', not_applicable: 'NOT APPLICABLE',
} as const

function ctl(id: string, area: string, status: keyof typeof LABELS, over: Partial<Control> = {}): Control {
  return {
    id, area, name: `Control ${id}`, status, status_label: LABELS[status], critical: status !== 'not_applicable',
    critical_for: status === 'not_applicable' ? [] : ['live_intraday', 'backtest'],
    implementation: `impl of ${id}`, data_source: `source of ${id}`, source_status: null, data_timeliness: 'current',
    tested_with_real_data: 'no', fails_closed: { value: 'no', detail: `does not block ${id}` },
    remaining: `build ${id}`, evidence: `evidence ${id}`, verified_facts: [], assumptions: [], ...over,
  }
}

const CONTROLS: Control[] = [
  ctl('series_current', 'eligibility', 'implemented_unverified', { fails_closed: { value: 'partial', detail: 'snapshot age not checked' } }),
  ctl('circuit_live_fixed_band', 'eligibility', 'implemented_verified', { fails_closed: { value: 'yes', detail: 'unknown band fails' } }),
  ctl('circuit_historical', 'eligibility', 'blocked_by_permission', { source_status: 'BLOCKED BY PERMISSION' }),
  ctl('mis_availability', 'eligibility', 'missing', { verified_facts: ['no MIS field in the master'] }),
  ctl('short_selling', 'eligibility', 'missing', { assumptions: ['BE cannot be shorted intraday (unverified)'] }),
  ctl('fo_widening', 'eligibility', 'not_applicable', { fails_closed: { value: 'n/a', detail: 'out of scope' } }),
  ctl('pit_universe', 'backtest', 'missing'),
  ctl('risk_limits', 'risk', 'missing', { fails_closed: { value: 'n/a', detail: 'nothing trades' } }),
]
const decision = (unresolved: number, status = unresolved ? 'NOT READY' : 'READY') => ({
  status, critical_controls: 7, unresolved,
  unresolved_by_status: { 'IMPLEMENTED BUT UNVERIFIED': 1, MISSING: unresolved ? 4 : 0, 'BLOCKED BY PERMISSION': 1 },
  unresolved_ids: [],
})
const AUDIT: Readiness = {
  audit_date: '2026-12-03', scope: 'NSE cash equities; F&O out of scope',
  overall: { status: 'NOT READY', live_intraday: decision(5), backtest: decision(6),
             rule: 'READY only when every critical control is IMPLEMENTED AND VERIFIED or NOT APPLICABLE' },
  status_labels: LABELS,
  status_counts: { 'IMPLEMENTED AND VERIFIED': 1, 'IMPLEMENTED BUT UNVERIFIED': 1, MISSING: 4, 'BLOCKED BY PERMISSION': 1, 'NOT APPLICABLE': 1 },
  controls: CONTROLS,
  historical_data: {
    verified_on_disk: ['1 of 501 universe members have cached 5-minute bars'],
    documented_not_verified: ['Upstox minute candles from January 2022'],
    assumptions_and_unknowns: ['whether Upstox candles are adjusted: unknown'],
    answers: {},
  },
  probes: {
    coverage: { members: 501, with_intraday: 1, with_daily: 1, without_any: 500, intraday_interval_minutes: 5,
                per_symbol: [{ symbol: 'RELIANCE', intraday: { date_range: ['2026-11-18', '2026-12-02'], sessions: 10, missing_sessions: [], by_status: { complete: 10 } } }] },
    calendar: { years: { '2024': 'missing', '2025': 'missing', '2026': 'provider' } },
  },
  document: 'docs/CASH_EQUITY_READINESS_AUDIT.md',
}
const audit = (a: Readiness = AUDIT) => envelope(a, 'SYSTEM', { exit_code: 1, command: 'readiness' })

const HEALTH = { '/api/health': { ok: true, api_version: '0.2.0', read_only: true }, '/api/system/status': STATUS,
                 '/api/system/market-data': marketData('healthy', 'healthy'), '/api/system/history-cache': 'PENDING',
                 '/api/system/tests': 'PENDING', '/api/system/sources': 'PENDING', '/api/system/permissions': 'PENDING',
                 '/api/system/universe': 'PENDING' }

/** "READY" on its own, i.e. not part of "NOT READY". */
const bareReady = (text: string) => /(^|[^T] )READY|^READY/.test(text.replace(/NOT READY/g, ''))

describe('decision text never says READY while controls are unresolved', () => {
  it('READY only when Python says READY and nothing critical is unresolved', () => {
    expect(decisionText(decision(0))).toBe('READY')
    expect(decisionText(decision(3, 'READY'))).toBe('NOT READY')          // inconsistent answer: fail closed
    expect(decisionText(decision(0, 'NOT READY'))).toBe('NOT READY')
    expect(decisionText(undefined)).toBe('NOT READY')
  })
})

describe('System Health: readiness audit', () => {
  it('shows NOT READY for live and backtesting, with the five status labels', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': audit() })
    renderAt(<SystemHealth />)
    const summary = await screen.findByTestId('readiness-summary')
    expect(within(summary).getByTestId('decision-Live intraday')).toHaveTextContent('NOT READY')
    expect(within(summary).getByTestId('decision-Backtesting')).toHaveTextContent('NOT READY')
    expect(summary).toHaveTextContent('5 of 7 critical controls unresolved')
    const shown = within(summary).getAllByTestId('readiness-status').map((e) => e.textContent)
    expect(shown).toEqual(Object.values(LABELS))
    expect(bareReady(document.body.textContent ?? '')).toBe(false)
  })

  it('eligibility table: one row per control with its status and fail-closed answer', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': audit() })
    renderAt(<SystemHealth />)
    const panel = await screen.findByRole('region', { name: 'Cash-equity eligibility controls' })
    await waitFor(() => expect(within(panel).getByTestId('control-mis_availability')).toBeInTheDocument())
    expect(within(panel).queryByTestId('control-pit_universe')).toBeNull()             // backtest area elsewhere
    const mis = within(panel).getByTestId('control-mis_availability')
    expect(mis).toHaveTextContent('MISSING')
    expect(mis).toHaveTextContent('no')
    expect(within(panel).getByTestId('control-circuit_historical')).toHaveTextContent('BLOCKED BY PERMISSION')
    expect(within(panel).getByTestId('control-fo_widening')).toHaveTextContent('NOT APPLICABLE')
    const back = screen.getByRole('region', { name: 'Backtesting prerequisites' })
    expect(within(back).getByTestId('control-pit_universe')).toHaveTextContent('MISSING')
  })

  it('a row expands to show source, facts and assumptions separately', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': audit() })
    renderAt(<SystemHealth />)
    const panel = await screen.findByRole('region', { name: 'Cash-equity eligibility controls' })
    const btn = await within(panel).findByRole('button', { name: /Control short_selling/ })
    expect(btn).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    expect(panel).toHaveTextContent('source of short_selling')
    expect(panel).toHaveTextContent('no: does not block short_selling')
    expect(panel).toHaveTextContent('? BE cannot be shorted intraday (unverified)')
    expect(panel).toHaveTextContent('build short_selling')
  })

  it('historical data panel shows Python coverage numbers and separates facts from assumptions', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': audit() })
    renderAt(<SystemHealth />)
    const h = await screen.findByTestId('historical-readiness')
    expect(h).toHaveTextContent('Universe members501')
    expect(h).toHaveTextContent('With nothing cached500')
    expect(h).toHaveTextContent('RELIANCE: intraday 2026-11-18…2026-12-02 (10 sessions, 0 missing) · daily none')
    expect(h).toHaveTextContent('2024 missing')
    expect(h).toHaveTextContent('✔ 1 of 501 universe members')
    expect(h).toHaveTextContent('? whether Upstox candles are adjusted: unknown')
  })

  it('API offline: error with retry, no readiness verdict at all', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': 'NETWORK' })
    renderAt(<SystemHealth />)
    const panel = await screen.findByRole('region', { name: 'Cash-equity readiness audit' })
    await waitFor(() => expect(within(panel).getByRole('alert')).toHaveTextContent('API offline'))
    expect(within(panel).getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(bareReady(document.body.textContent ?? '')).toBe(false)
  })

  it('engine error: audit unavailable and treated as NOT READY', async () => {
    mockApi({ ...HEALTH, '/api/system/readiness': { ...envelope({}, 'SYSTEM'), ok: false, exit_code: 2, errors: ['ConfigError: bad'] } })
    renderAt(<SystemHealth />)
    const panel = await screen.findByRole('region', { name: 'Cash-equity readiness audit' })
    await waitFor(() => expect(panel).toHaveTextContent('ConfigError: bad'))
    expect(panel).toHaveTextContent('treated as NOT READY')
  })

  it('an inconsistent READY from the engine is still shown as NOT READY', async () => {
    const odd = { ...AUDIT, overall: { ...AUDIT.overall, status: 'READY', live_intraday: decision(2, 'READY') } }
    mockApi({ ...HEALTH, '/api/system/readiness': audit(odd) })
    renderAt(<SystemHealth />)
    expect(await screen.findByTestId('decision-Live intraday')).toHaveTextContent('NOT READY')
  })
})

describe('Risk Control: restrictions and risk controls', () => {
  it('shows per-stock restriction controls and risk controls with their audit status', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/system/readiness': audit() })
    renderAt(<RiskControl />)
    const restr = await screen.findByRole('region', { name: 'Trading restrictions (per stock)' })
    await waitFor(() => expect(within(restr).getByTestId('control-short_selling')).toHaveTextContent('MISSING'))
    expect(within(restr).getByTestId('control-circuit_live_fixed_band')).toHaveTextContent('IMPLEMENTED AND VERIFIED')
    expect(within(restr).queryByTestId('control-pit_universe')).toBeNull()
    const risk = screen.getByRole('region', { name: 'Risk controls' })
    expect(within(risk).getByTestId('control-risk_limits')).toHaveTextContent('MISSING')
    expect(screen.getByTestId('decision-Live intraday')).toHaveTextContent('NOT READY')
    expect(bareReady(document.body.textContent ?? '')).toBe(false)
    // still read only: no control can change anything
    expect(screen.queryByRole('button', { name: /enable|disable|set|change|kill/i })).toBeNull()
  })
})

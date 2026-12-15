import { screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Portfolio, RiskControl } from '../pages/Other'
import { STATUS, envelope, mockApi, renderAt, withoutDocRefs } from './helpers'

const BOOKS = envelope({ portfolio_spec: 'portfolio@2', live_trading: false, books: [], refused: [], capital_label: 'X' }, 'SYSTEM', { exit_code: 1 })

function run(over: Record<string, unknown> = {}) {
  return {
    run_id: 'demo-session', mode: 'synthetic', data_label: 'SYNTHETIC', day: '2026-11-30', dataset_id: 'synthetic-demo-session-v1',
    status: 'completed', clock: '2026-11-30T15:29+05:30', started_at: '2026-11-30T09:15+05:30', ended_at: '2026-11-30T15:30+05:30',
    kill_switch: false, blocked_instruments: { 'SYNTHETIC|SYNG': 'invalid_ohlc at 10:12' }, halts: [],
    pending_entries: [{ intent_id: 'i1', strategy: 'momentum_continuation', key: 'SYNTHETIC|SYNP', symbol: 'SYNP', side: 'long',
      decision_time: '2026-11-30T10:30+05:30', window_end: '2026-11-30T10:35+05:30', signal_price: 100, requested_qty: 900,
      filled_qty: 0, remaining_qty: 900, unfilled_qty: 0, state: 'pending', reasons: [] }],
    partial_fills: [{ intent_id: 'i2', strategy: 'momentum_continuation', key: 'SYNTHETIC|SYNC', symbol: 'SYNC', side: 'long',
      decision_time: '2026-11-30T10:30+05:30', window_end: '2026-11-30T10:35+05:30', signal_price: 150, requested_qty: 1388,
      filled_qty: 1355, remaining_qty: 0, unfilled_qty: 33, state: 'partial_cancelled', reasons: ['open_risk_limit: leaves 0 shares'] }],
    rejected_orders: [{ intent_id: 'i3', strategy: 'momentum_continuation', key: 'SYNTHETIC|SYNF', symbol: 'SYNF', side: 'short',
      decision_time: '2026-11-30T10:35+05:30', window_end: '2026-11-30T10:40+05:30', signal_price: 80, requested_qty: 0,
      filled_qty: 0, remaining_qty: 0, unfilled_qty: 0, state: 'rejected', reasons: ['missing_short_eligibility: short_selling UNKNOWN'] }],
    open_positions: [{ key: 'SYNTHETIC|SYNH', symbol: 'SYNH', side: 'long', strategy: 'momentum_continuation', qty: 2083,
      entry_price: 90.045, stop: 88.845, target: 92.445, entry_time: '2026-11-30T14:25:00+05:30' }],
    pending_exits: [{ key: 'SYNTHETIC|SYNC', intent_id: 'i2', strategy: 'momentum_continuation', reason: 'stop',
      scheduled_at: '2026-11-30T10:55+05:30', requested_qty: 1355, filled_qty: 800, remaining_qty: 555, state: 'partial', retries: 0 }],
    unresolved: [{ key: 'SYNTHETIC|SYNH', symbol: 'SYNH', strategy: 'momentum_continuation', side: 'long', qty: 2083,
      reason: 'session ended without an executable exit fill; position remains OPEN (no square-off fill fabricated)',
      pending_exit: { key: 'SYNTHETIC|SYNH', intent_id: 'i4', strategy: 'momentum_continuation', reason: 'square_off',
        scheduled_at: '2026-11-30T15:10+05:30', requested_qty: 2083, filled_qty: 0, remaining_qty: 2083, state: 'unresolved', retries: 20 } }],
    executed_fills: [{ seq: 5, at: '2026-11-30T10:55+05:30', step: 'intrabar_stop_target', type: 'exit_fill', key: 'SYNTHETIC|SYNC',
      symbol: 'SYNC', strategy: 'momentum_continuation', signal_ref: 'i2', requested_qty: 1355, executed_qty: 400,
      price: 148.1259, raw_price: 148.2, slippage_bps: 5, costs: 21.37, remaining_qty: 955, position_state: 'exit_pending',
      risk_decision: null, reason: 'stop (stop-market at the stop price)' }],
    totals: { fills: 1, costs: 21.37, entries: 7, rejected: 1, closed_trades: 7, realised_net: 814.27, equity: null },
    metadata: { simulator: { ref: 'simulator@1', version: '1.0.0' }, execution_model: { ref: 'execution@2', sha256: 'abc' },
                slippage_scenario: 'conservative', labels: ['SYNTHETIC: invented data; not market data, not results', 'transaction costs UNVERIFIED'] },
    events: 80, ...over,
  }
}

function correctedRun() {
  const base = run() as Record<string, any>
  const fallbackFill = { ...base.executed_fills[0], seq: 9, at: '2026-11-30T09:16+05:30', executed_qty: 5000,
    liquidity_basis: 'fallback_reduced_lookback', liquidity_label: 'LIQUIDITY ASSUMED (exploratory fallback): not verified' }
  const capFill = { ...base.executed_fills[0], seq: 10, liquidity_basis: 'participation_cap', liquidity_label: null }
  return run({
    executed_fills: [fallbackFill, capFill],
    unresolved: [{ ...base.unresolved[0], remaining_qty: 2083, entry_price: 90.045,
      valuation: { last_known_price: 90.0, price_time: '2026-11-30T15:10+05:30', notional: 187470, unrealised_gross: -93.74,
                   label: 'VALUATION ONLY at the last known price: not an exit, not realised, no square-off assumed' } }],
    contains_unresolved_exposure: true,
    unresolved_exposure: { positions: 1, remaining_qty: 2083, notional_at_last_price: 187470, unrealised_at_last_price: -93.74,
      unpriced: [], label: 'UNRESOLVED EXPOSURE: 1 position(s), 2083 shares open at session end; valuation at the last known price only, not realised' },
    liquidity: { scenario: 'exploratory', exit_qty_total: 30000, exit_qty_participation_cap: 10000, exit_qty_fallback_assumed: 20000,
      fallback_pct_of_exit_qty: 66.6667, fallback_fills: 4, exit_bars_held_for_volume_evidence: 1,
      label: 'participation cap = volume proxy from prior completed bars (not verified liquidity); fallback = LIQUIDITY ASSUMED (exploratory), not verified' },
    risk_breaches: [{ ...base.executed_fills[0], seq: 11, type: 'risk_limit_breach', symbol: 'SYNR', executed_qty: null,
      reason: 'max_open_risk_pct: 10737.49 > 9997.63 after the fill. New entries halted for the day' }],
    halts: [{ reason: 'risk_limit_breach', detail: 'max_open_risk_pct' }],
    totals: { ...base.totals, equity_basis: 'includes UNRESOLVED positions valued at the last known price (not realised)' },
    metadata: { ...base.metadata, liquidity_scenario: { name: 'exploratory' } },
  })
}
const runs = (rs: unknown[], extra = {}) => envelope({ runs: rs, refused: [], live_trading: false }, 'SYSTEM', extra)

function noWriteControls() {
  expect(screen.queryAllByRole('button').filter((b) => !/retry/i.test(b.textContent ?? ''))).toHaveLength(0)
  expect(document.querySelectorAll('form, input, select, textarea')).toHaveLength(0)
}

describe('Simulator runs on the Portfolio page', () => {
  it('synthetic run: labelled, every working state and fill shown as given', async () => {
    mockApi({ '/api/portfolio/books': BOOKS, '/api/simulator/runs': runs([run()]) })
    renderAt(<Portfolio />)
    const card = await screen.findByTestId('run-synthetic-demo-session')
    expect(within(card).getAllByTestId('data-badge').map((b) => b.dataset.label)).toContain('SYNTHETIC')
    expect(card).toHaveTextContent('not evidence that any strategy works')
    for (const title of ['Pending entries (1)', 'Pending exits (1)', 'Open positions (1)', 'Partial fills (1)',
                         'Executed fills (1) · slippage and costs', 'Rejected orders (1)', 'Unresolved exits (1)']) {
      expect(within(card).getByRole('region', { name: title })).toBeInTheDocument()
    }
    expect(within(card).getByTestId('unresolved')).toHaveTextContent('no square-off fill fabricated')
    const fillsPanel = within(card).getByRole('region', { name: 'Executed fills (1) · slippage and costs' })
    expect(fillsPanel).toHaveTextContent('148.1259')
    expect(fillsPanel).toHaveTextContent('148.2000')
    expect(fillsPanel).toHaveTextContent('21.37')
    expect(within(card).getByRole('region', { name: 'Rejected orders (1)' })).toHaveTextContent('missing_short_eligibility')
    expect(within(card).getByRole('region', { name: 'Partial fills (1)' })).toHaveTextContent('partial_cancelled')
    expect(card).toHaveTextContent('invalid_ohlc at 10:12')
    expect(card).not.toHaveTextContent(/profitable|LIVE/)
    noWriteControls()
  })

  it('historical replay and paper runs carry their own labels', async () => {
    mockApi({ '/api/portfolio/books': BOOKS, '/api/simulator/runs': runs([run({ run_id: 'h1', mode: 'historical', data_label: 'HISTORICAL REPLAY' }),
                                                                            run({ run_id: 'p1', mode: 'paper', data_label: 'PAPER (simulated)' })]) })
    renderAt(<Portfolio />)
    const h = await screen.findByTestId('run-historical-h1')
    expect(within(h).getAllByTestId('data-badge').map((b) => b.dataset.label)).toContain('HISTORICAL REPLAY')
    expect(within(h).queryByText(/SYNTHETIC run:/)).toBeNull()
    expect(within(screen.getByTestId('run-paper-p1')).getAllByTestId('book-badge')[0]).toHaveTextContent('PAPER · SIMULATED')
  })

  it('no runs: unavailable, no values', async () => {
    mockApi({ '/api/portfolio/books': BOOKS, '/api/simulator/runs': runs([], { exit_code: 1 }) })
    renderAt(<Portfolio />)
    await waitFor(() => expect(screen.getAllByTestId('unavailable').length).toBe(2))
    for (const u of screen.getAllByTestId('unavailable')) expect(withoutDocRefs(u.textContent ?? '')).not.toMatch(/\d|₹/)
  })

  it('API offline: no simulator values', async () => {
    mockApi({ '/api/portfolio/books': BOOKS })
    renderAt(<Portfolio />)
    const region = screen.getByRole('region', { name: 'Simulator runs' })
    await waitFor(() => expect(region.textContent).toMatch(/API offline.*No values are shown/i))
    expect(region.textContent).not.toMatch(/₹/)
  })
})

describe('Phase 5 corrections on the Portfolio page', () => {
  it('fallback liquidity, unresolved valuation and post-fill breaches are shown separately and labelled', async () => {
    mockApi({ '/api/portfolio/books': BOOKS, '/api/simulator/runs': runs([correctedRun()]) })
    renderAt(<Portfolio />)
    const card = await screen.findByTestId('run-synthetic-demo-session')
    expect(within(card).getByTestId('unresolved-exposure')).toHaveTextContent('UNRESOLVED EXPOSURE: 1 position(s), 2083 shares')
    const un = within(card).getByRole('region', { name: 'Unresolved exits (1)' })
    expect(un).toHaveTextContent('90.0000')                         // last known price, as given
    expect(un).toHaveTextContent('1,87,470.00')                    // valuation, as given
    expect(un).toHaveTextContent('-93.74')
    expect(un).toHaveTextContent('not realised, no square-off at the last close is assumed')
    const liq = within(card).getByRole('region', { name: 'Exit liquidity basis' })
    expect(liq).toHaveTextContent('exploratory')
    expect(liq).toHaveTextContent('20,000 sh · 66.7 % · 4 fills')
    const fillsPanel = within(card).getByRole('region', { name: 'Executed fills (2) · slippage and costs' })
    expect(within(fillsPanel).getAllByText('ASSUMED (fallback)')).toHaveLength(1)
    expect(within(fillsPanel).getAllByText('participation cap')).toHaveLength(1)
    expect(card.textContent!.replace(/not verified liquidity|not verified/g, '')).not.toMatch(/verified liquidity|liquidity verified/i)
    expect(within(card).getByTestId('risk-breaches')).toHaveTextContent('max_open_risk_pct')
    noWriteControls()
  })

  it('a clean run says so', async () => {
    mockApi({ '/api/portfolio/books': BOOKS, '/api/simulator/runs': runs([run({ unresolved: [], contains_unresolved_exposure: false,
      unresolved_exposure: null, risk_breaches: [] })]) })
    renderAt(<Portfolio />)
    const card = await screen.findByTestId('run-synthetic-demo-session')
    expect(within(card).queryByTestId('unresolved-exposure')).toBeNull()
    expect(within(card).getByRole('region', { name: 'Post-fill risk breaches (0)' })).toHaveTextContent('No limit breached')
  })
})

describe('Simulator state on the Risk Control page', () => {
  it('shows run state, kill switch, halts and unresolved count', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/risk/limits': 'PENDING', '/api/system/readiness': 'PENDING',
              '/api/simulator/runs': runs([run({ kill_switch: true, halts: [{ reason: 'daily_loss_limit', detail: 'x' }] })]) })
    renderAt(<RiskControl />)
    const s = await screen.findByTestId('sim-state-demo-session')
    expect(s).toHaveTextContent('COMPLETED')
    expect(s).toHaveTextContent('UNRESOLVED 1')
    expect(s).toHaveTextContent('ACTIVE during run: no new entries')
    expect(s).toHaveTextContent('daily_loss_limit')
    expect(s).toHaveTextContent('simulator@1 v1.0.0')
    noWriteControls()
  })

  it('shows liquidity scenario, post-fill breaches and unresolved exposure', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/risk/limits': 'PENDING', '/api/system/readiness': 'PENDING',
              '/api/simulator/runs': runs([correctedRun()]) })
    renderAt(<RiskControl />)
    const s = await screen.findByTestId('sim-state-demo-session')
    expect(s).toHaveTextContent('Liquidity scenarioexploratory')
    expect(s).toHaveTextContent('Post-fill breaches1')
    expect(s).toHaveTextContent('Unresolved exposure1 position(s), 2,083 sh')
    expect(s).toHaveTextContent('risk_limit_breach')
  })
})

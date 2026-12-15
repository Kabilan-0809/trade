import { screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Portfolio, RiskControl } from '../pages/Other'
import { STATUS, envelope, mockApi, renderAt, withoutDocRefs } from './helpers'

const USAGE = {
  open_positions: { used: 1, limit: 5 }, long_positions: { used: 1, limit: 3 }, short_positions: { used: 0, limit: 3 },
  open_risk: { used: 2500, limit: 10031.5, pct_of_equity: 0.25 }, gross_exposure: { used: 50000, limit: 1003150, pct_of_equity: 5 },
  daily_loss: { used: 0, limit: 10000 },
}
const POSITION = {
  key: 'SYNTHETIC|SYNA', symbol: 'SYNA', side: 'long', strategy: 'momentum_continuation', qty: 416, entry_price: 500.1,
  entry_time: '2026-11-30T10:30:00+05:30', stop: 494, target: 512, mark: 505.25, mark_time: '2026-11-30T11:15+05:30',
  unrealised: 2142.4, open_risk: 2537.6, notional: 210184, tradability: 'ASSUMED', labels: [],
}
function book(over: Record<string, unknown> = {}) {
  return {
    book_id: 'demo', mode: 'synthetic', data_label: 'SYNTHETIC', strategies: ['momentum_continuation', 'vwap_reversal'],
    trading_day: '2026-11-30', initial_capital: 1000000, equity: 1003150.25, realised_net: 1000, costs_paid: 340.21,
    unrealised: 2142.4, day_start_equity: 1000000, day_pnl: 3150.25, usage: USAGE, unmarked: [], halts: [],
    positions: [POSITION],
    closed_trades: 1, recent_closed: [{ symbol: 'SYNB', side: 'long', strategy: 'momentum_continuation', qty: 208,
      entry_price: 1200.24, exit_price: 1187.76, exit_reason: 'stop', exit_time: '2026-11-30T10:48:00+05:30',
      gross_pnl: -2595.8, costs: 135.1, net_pnl: -2730.9 }],
    metadata: { labels: ['SYNTHETIC DEMO: invented prices', 'transaction costs UNVERIFIED'],
      cost_model: { ref: 'execution@2', sha256: 'abcdef0123456789' }, slippage_scenario: 'base', circuit_scenario: null,
      demo_allocation: { decided_at: '2026-11-30T10:30+05:30', order: [],
        accepted: [{ symbol: 'SYNA', side: 'long', strategy: 'momentum_continuation', qty: 416, binding: 'risk_budget' }],
        rejected: [{ symbol: 'SYND', side: 'short', binding: null, reasons: ['missing_short_eligibility: short_selling UNKNOWN'] }] } },
    updated_at: '2026-11-30T11:15:00+05:30', ...over,
  }
}
const books = (bs: unknown[], extra = {}) =>
  envelope({ portfolio_spec: 'portfolio@2', live_trading: false, books: bs, refused: [], capital_label: 'PLACEHOLDER' }, 'SYSTEM', extra)

const RISK = envelope({
  portfolio_spec: 'portfolio@2',
  limits: { risk_per_trade_pct: 0.25, max_open_risk_pct: 1, max_daily_loss_pct: 1, max_gross_exposure_pct: 100,
            max_open_positions: 5, max_long_positions: 3, max_short_positions: 3, max_positions_per_symbol: 1, pyramiding: false },
  sizing: { max_participation_pct_of_bar_volume: 10, participation_lookback_bars: 5 },
  initial_capital: 1000000, capital_label: 'PROVISIONAL RESEARCH PLACEHOLDER',
  kill_switch: { active: false, file: 'runtime/KILL', managed_by: 'human only' },
  safety_rules: ['no caller override: evaluate_entry has no bypass parameter'], overridable: false, live_trading: false,
  books: [],
}, 'SYSTEM')

function expectNoWriteControls() {
  expect(screen.queryAllByRole('button').filter((b) => !/retry/i.test(b.textContent ?? ''))).toHaveLength(0)
  expect(document.querySelectorAll('form, input, select, textarea')).toHaveLength(0)
}

describe('Portfolio page', () => {
  it('no books: explains, shows no values', async () => {
    mockApi({ '/api/portfolio/books': books([], { exit_code: 1, warnings: ['no portfolio books exist yet'] }) })
    renderAt(<Portfolio />)
    const u = await screen.findByTestId('unavailable')
    expect(u).toHaveTextContent('No books yet')
    expect(withoutDocRefs(u.textContent ?? '')).not.toMatch(/\d|₹/)
    expect(document.body.textContent).not.toMatch(/₹/)
    expectNoWriteControls()
  })

  it('synthetic book: labelled SYNTHETIC, numbers shown as given by Python', async () => {
    mockApi({ '/api/portfolio/books': books([book()]) })
    renderAt(<Portfolio />)
    const card = await screen.findByTestId('book-synthetic-demo')
    expect(within(card).getAllByTestId('data-badge').map((b) => b.dataset.label)).toContain('SYNTHETIC')
    expect(card).toHaveTextContent('not evidence that any strategy works')
    expect(card).toHaveTextContent('₹10,03,150.25')
    expect(card).toHaveTextContent('transaction costs UNVERIFIED')
    expect(card).toHaveTextContent('SYNA')
    expect(card).toHaveTextContent('missing_short_eligibility')
    expect(card).toHaveTextContent('stop')
    expect(card).not.toHaveTextContent(/LIVE|profitable/i)
    expectNoWriteControls()
  })

  it('historical and paper books carry their own label', async () => {
    mockApi({ '/api/portfolio/books': books([book({ book_id: 'h1', mode: 'historical' }), book({ book_id: 'p1', mode: 'paper' })]) })
    renderAt(<Portfolio />)
    expect(within(await screen.findByTestId('book-historical-h1')).getByTestId('book-badge')).toHaveTextContent('HISTORICAL')
    expect(within(screen.getByTestId('book-paper-p1')).getByTestId('book-badge')).toHaveTextContent('PAPER · SIMULATED')
  })

  it('unmarked positions: equity UNAVAILABLE, never a guessed number', async () => {
    mockApi({ '/api/portfolio/books': books([book({ equity: null, day_pnl: null, unrealised: null, unmarked: ['SYNTHETIC|SYNA'],
      usage: { ...USAGE, gross_exposure: { used: null, limit: null }, open_risk: { used: 2500, limit: null } },
      halts: [{ reason: 'reconciliation_mismatch', detail: '1 difference(s)', at: 'x', active: true }] })]) })
    renderAt(<Portfolio />)
    const card = await screen.findByTestId('book-synthetic-demo')
    expect(card).toHaveTextContent('UNAVAILABLE')
    expect(card).toHaveTextContent('equity unknown, new entries fail closed')
    expect(card).toHaveTextContent('HALTED · reconciliation_mismatch')
    expect(within(card).getByTestId('usage-gross exposure ₹')).toHaveTextContent('UNAVAILABLE')
  })

  it('API offline: error, no values', async () => {
    mockApi({})
    renderAt(<Portfolio />)
    await waitFor(() => expect(document.body.textContent).toMatch(/API offline.*No values are shown/i))
    expect(document.body.textContent).not.toMatch(/₹/)
  })
})

describe('Risk Control page', () => {
  it('shows the deterministic limits read-only, not overridable', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/risk/limits': RISK, '/api/system/readiness': 'PENDING' })
    renderAt(<RiskControl />)
    const panel = await screen.findByRole('region', { name: 'Risk limits & gate' })
    await waitFor(() => expect(panel).toHaveTextContent('Daily loss limit'))
    expect(panel).toHaveTextContent('Claude and the UI cannot change or bypass a limit')
    expect(panel).toHaveTextContent('0.25 % of equity')
    expect(panel).toHaveTextContent('off · runtime/KILL absent')
    expect(panel).toHaveTextContent('No books yet')
    expectNoWriteControls()
  })

  it('kill switch active is shown in red text', async () => {
    const r = structuredClone(RISK)
    r.data.kill_switch.active = true
    mockApi({ '/api/system/status': STATUS, '/api/risk/limits': r, '/api/system/readiness': 'PENDING' })
    renderAt(<RiskControl />)
    const panel = await screen.findByRole('region', { name: 'Risk limits & gate' })
    await waitFor(() => expect(panel).toHaveTextContent('ACTIVE · runtime/KILL: no new entries'))
  })

  it('limits API failing: no limit values are shown', async () => {
    mockApi({ '/api/system/status': STATUS, '/api/system/readiness': 'PENDING' })
    renderAt(<RiskControl />)
    const panel = screen.getByRole('region', { name: 'Risk limits & gate' })
    await waitFor(() => expect(panel.textContent).toMatch(/API offline.*No values are shown/i))
    expect(panel.textContent).not.toMatch(/%|₹/)
  })
})

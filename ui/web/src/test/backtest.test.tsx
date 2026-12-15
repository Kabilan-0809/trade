import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { BacktestingLab } from '../pages/Other'
import { envelope, mockApi, renderAt, withoutDocRefs } from './helpers'

const stats = (trades: number, net: number) => ({ trades, gross_pnl: net + 10, costs: 10, net_pnl: net, win_rate_pct: 50,
  profit_factor: 1.5, expectancy: net / Math.max(trades, 1), avg_win: 100, avg_loss: -50, max_consecutive_losses: 1,
  avg_mae: -20, avg_mfe: 40, insufficient_sample: true })

const summary = {
  initial_equity: 1000000, final_equity_realised_basis: 1001234.5, available_capital_end: 1001234.5,
  locked_capital_unresolved_at_cost: 0, gross_pnl: 1300, net_pnl: 1234.5, transaction_costs: 65.5, return_pct: 0.12345,
  trades: 3, win_rate_pct: 66.7, profit_factor: 2.1, expectancy: 411.5, avg_win: 700, avg_loss: -165.5,
  max_consecutive_losses: 1, avg_mae: -120, avg_mfe: 300, positions_opened: 3, unresolved_positions: 0, trades_per_day: 1.5,
  sessions: 2, max_drawdown: -321.25, max_drawdown_pct: -0.032, sharpe: null, sortino: null, note: 'needs >= 2 sessions',
  exposure_avg_pct: 10, exposure_max_pct: 30, time_in_market_pct: 20,
}
const scenario = { strategies: ['momentum_continuation', 'vwap_reversal'], experiments: [], slippage: 'conservative',
  circuit: 'exploratory', liquidity: 'strict', capital: null, session_policy: 'FLAT_AT_SESSION_END', universe: null,
  initial_capital: 1000000 }
const runSummary = (id: string, over: Record<string, unknown> = {}) => ({
  run_id: id, mode: 'synthetic', data_label: 'SYNTHETIC', status: 'completed', config_hash: 'abc123',
  labels: ['SYNTHETIC: invented data; not market data, not results'], summary,
  date_range: { first: '2026-02-02', last: '2026-02-03', sessions: 2 }, scenario, ...over,
})
const pos = (symbol: string, side: string, strategy: string, window: string, net: number) => ({
  day: '2026-02-02', chain: strategy, strategy, symbol, side, entry_time: '2026-02-02T10:30:00+05:30', entry_price: 100,
  window, tradability: side === 'long' ? 'ASSUMED' : 'VERIFIED', circuit_assumed: true, qty: 100, gross_pnl: net + 5, costs: 5,
  net_pnl: net, closed: true, exit_time: '2026-02-02T11:00:00+05:30', exit_reasons: ['target'], liquidity_fallback: false,
  mae: -10, mfe: 20 })

function report(over: Record<string, unknown> = {}) {
  return {
    run_id: 'demo-both', mode: 'synthetic', data_label: 'SYNTHETIC', status: 'completed',
    labels: ['INSUFFICIENT SAMPLE: 3 closed trade(s) < 30; these metrics are not meaningful and are no evidence about any strategy',
             'SYNTHETIC: invented data; not market data, not results',
             'EXPLORATORY CIRCUIT SCENARIO: UNVERIFIED CIRCUIT-LIMIT ASSUMPTION'],
    sample_note: 'INSUFFICIENT SAMPLE: 3 closed trade(s) < 30; these metrics are not meaningful and are no evidence about any strategy',
    summary,
    by_side: { long: stats(2, 1500), short: stats(1, -265.5) },
    by_strategy: { momentum_continuation: stats(2, 1000), vwap_reversal: stats(1, 234.5) },
    by_symbol: { AAA: stats(3, 1234.5) }, by_window: { mid_morning: stats(3, 1234.5) }, by_chain: {},
    signals: { by_side: { long: 10, short: 4 }, rules_passed_but_ineligible_by_side: { long: 0, short: 7 } },
    circuit: { verified_circuit: 4, excluded_unverified_circuit: 0, assumption_dependent_circuit: 10, insufficient_circuit_room: 0,
               trades_dependent_on_circuit_assumption: 2 },
    tradability_assumed_trades: 2, liquidity: {}, liquidity_fallback_trades: 0,
    rejections: { orders_and_gates: { entry_rejected: 5 }, strategy_rules: { ineligible: 7 } },
    risk: { post_fill_breaches: 0, halts: 0 },
    unresolved: { positions: [], count: 0, locked_capital_at_cost: 0, last_valuation_notional: 0, last_valuation_unrealised: 0,
                  label: 'valuation at the last known price only: NOT realised, NOT in P&L or return' },
    monthly: [{ month: '2026-02', net_pnl: 1234.5, return_pct: 0.12345, sessions: 2 }],
    equity_curve: [['2026-02-02T09:15', 1000000], ['2026-02-02T12:00', 1000500], ['2026-02-03T15:29', 1001234.5]],
    drawdown_curve: [['2026-02-02T09:15', 0, 0], ['2026-02-02T12:00', -321.25, -0.03], ['2026-02-03T15:29', 0, 0]],
    positions: [pos('AAA', 'long', 'momentum_continuation', 'mid_morning', 1000), pos('BBB', 'short', 'momentum_continuation', 'mid_morning', -265.5),
                pos('CCC', 'long', 'vwap_reversal', 'afternoon', 500)],
    rejected_list: [{ day: '2026-02-02', at: '2026-02-02T10:35+05:30', type: 'entry_rejected', symbol: 'BBB', strategy: 'momentum_continuation',
                      reason: 'missing_short_eligibility' }],
    data_quality: [{ day: '2026-02-02', key: 'SYN|CCC', reason: 'average daily traded value needs 20 complete sessions' }],
    metadata: { config_hash: 'abcdef0123456789', dataset_id: 'preset-demo', dataset_version: 'synthetic', data_fingerprint: 'ff00ff00ff00ff00aa',
                strategy_versions: { momentum_continuation: 'momentum_continuation@2' }, experiments: [],
                simulator: { ref: 'simulator@2', version: '2.0.0' }, execution_model: { ref: 'execution@2' }, cost_model: { verified: false },
                slippage_scenario: 'conservative', slippage_bps: 5, circuit_scenario: 'exploratory', liquidity_scenario: 'strict',
                capital: { initial: 1000000, books: 'separate' }, date_range: { first: '2026-02-02', last: '2026-02-03', sessions: 2 },
                universe: { size: 3 }, session_policy: 'FLAT_AT_SESSION_END',
                software: { package: '0.10.0', backtest: '1.0.0', code_fingerprint: '1234567890abcdef' } },
    conventions: 'x', ...over,
  }
}
const studies = [
  { study_id: 'demo-compare', kind: 'comparison', mode: 'synthetic', data_label: 'SYNTHETIC', dataset_id: 'preset-demo',
    labels: ['Comparisons describe this data only; they are no evidence that any strategy is profitable.'],
    rows: [{ variant: 'mom-ls-aw-s5-ce-qs', trades: 20, net_pnl: 100, transaction_costs: 5, profit_factor: 2, max_drawdown: -10,
             sample_note: 'INSUFFICIENT SAMPLE', by_side: { long: { trades: 20, net_pnl: 100 } }, start: '2026-02-02', end: '2026-02-17' },
           { variant: 'mom-lo-op-s5-ce-qs', refused: 'side and window would both change one strategy spec (one parameter per experiment)' }] },
  { study_id: 'demo-validate', kind: 'validation', mode: 'synthetic', data_label: 'SYNTHETIC', dataset_id: 'preset-demo', labels: [],
    split: { in_sample: ['2026-02-02', '2026-02-12'], validation: ['2026-02-13', '2026-02-16'], out_of_sample: ['2026-02-17', '2026-02-18'],
             sessions: { in_sample: 8, validation: 2, out_of_sample: 2 }, shuffled: false },
    selection: { metric: 'net_pnl', selected: 'rev-ls-aw-s5-ce-qs', selected_on: 'validation only', identity: '0123456789abcdef0123' },
    in_sample: [{ variant: 'mom-ls-aw-s5-ce-qs', trades: 5 }], validation: [{ variant: 'rev-ls-aw-s5-ce-qs', trades: 1 }],
    out_of_sample: { variant: 'rev-ls-aw-s5-ce-qs', trades: 1, net_pnl: 50 } },
  { study_id: 'demo-wf', kind: 'walk_forward', mode: 'synthetic', data_label: 'SYNTHETIC', dataset_id: 'preset-demo', labels: [],
    params: { train: 6, test: 3, step: 3, anchored: false, metric: 'net_pnl' },
    folds: [{ fold: 1, train: ['2026-02-02', '2026-02-09'], test: ['2026-02-10', '2026-02-12'], selected: 'mom-ls-aw-s5-ce-qs',
              test_result: { variant: 'mom-ls-aw-s5-ce-qs', trades: 2, net_pnl: 30, start: '2026-02-10', end: '2026-02-12' } }],
    aggregate_test_only: { folds: 1, test_trades: 2, test_net_pnl: 30, test_costs: 1, selection_changes: 0,
                           sample_note: 'INSUFFICIENT SAMPLE: 2 out-of-sample trade(s) across folds < 30' } },
]
const EXPS = envelope({ dimensions: { strategy: ['both_separate'], side: ['all', 'long_only', 'short_only'],
  window: ['all', 'opening', 'mid_morning', 'afternoon', 'late'], slippage: ['conservative', 'base', 'severe'],
  circuit: ['strict', 'exploratory'], liquidity: ['strict', 'exploratory'] }, presets: ['demo'] }, 'SYSTEM')
const LIST = envelope({ runs: [runSummary('demo-both'), runSummary('demo-strict', { scenario: { ...scenario, circuit: 'strict' } })],
                        studies: studies.map(({ study_id, kind, mode, data_label, dataset_id, labels }) => ({ study_id, kind, mode, data_label, dataset_id, labels })),
                        refused: [] }, 'SYNTHETIC')

function routes(extra: Record<string, unknown> = {}) {
  return {
    '/api/backtest/runs': LIST, '/api/backtest/experiments': EXPS,
    '/api/backtest/runs/demo-both': envelope({ runs: [report()], studies: [] }, 'SYNTHETIC'),
    '/api/backtest/runs/demo-strict': envelope({ runs: [report({ run_id: 'demo-strict', positions: [] })], studies: [] }, 'SYNTHETIC'),
    '/api/backtest/runs/demo-compare': envelope({ runs: [], studies: [studies[0]] }, 'SYNTHETIC'),
    '/api/backtest/runs/demo-validate': envelope({ runs: [], studies: [studies[1]] }, 'SYNTHETIC'),
    '/api/backtest/runs/demo-wf': envelope({ runs: [], studies: [studies[2]] }, 'SYNTHETIC'),
    ...extra,
  }
}

function readOnly() {
  expect(document.querySelectorAll('form, input, select, textarea')).toHaveLength(0)
  for (const b of screen.queryAllByRole('button')) {
    if (/retry/i.test(b.textContent ?? '')) continue
    expect(b).toHaveAttribute('aria-pressed')          // display filters only
    expect(b.textContent).not.toMatch(/run|start|launch|trade|order|buy|sell/i)
  }
}

describe('Backtesting Lab', () => {
  it('shows no values when no run exists, and says historical replay is refused', async () => {
    mockApi({ '/api/backtest/runs': envelope({ runs: [], studies: [], refused: [] }, 'SYSTEM', { exit_code: 1 }),
              '/api/backtest/experiments': EXPS })
    renderAt(<BacktestingLab />)
    const u = await screen.findByTestId('unavailable')
    expect(withoutDocRefs(u.textContent ?? '')).not.toMatch(/\d|₹/)
    expect(document.body.textContent).toMatch(/Historical replay is refused until the acquisition is complete/)
    readOnly()
  })

  it('shows a synthetic run with its labels, metrics, curves, breakdowns and metadata', async () => {
    mockApi(routes())
    renderAt(<BacktestingLab />)
    const run = await screen.findByTestId('bt-run-demo-both')
    expect(within(run).getAllByTestId('data-badge')[0]).toHaveAttribute('data-label', 'SYNTHETIC')
    expect(within(run).getByTestId('sample-note')).toHaveTextContent('INSUFFICIENT SAMPLE: 3 closed trade(s) < 30')
    expect(run).toHaveTextContent('SYNTHETIC backtest: invented instruments')
    expect(within(run).getByTestId('run-labels')).toHaveTextContent('EXPLORATORY CIRCUIT SCENARIO')
    const metrics = within(run).getByRole('region', { name: /metrics/ })
    expect(metrics).toHaveTextContent('₹1,234.50')
    expect(metrics).toHaveTextContent('₹-321.25')
    expect(within(run).getByTestId('equity-curve').querySelector('polyline')).not.toBeNull()
    expect(within(run).getByTestId('drawdown-curve').querySelector('polyline')).not.toBeNull()
    expect(within(run).getByRole('region', { name: 'Long / short' })).toHaveTextContent('short')
    expect(within(run).getByRole('region', { name: 'Momentum / reversal' })).toHaveTextContent('vwap_reversal')
    expect(within(run).getByRole('region', { name: 'Monthly returns' })).toHaveTextContent('2026-02')
    const meta = within(run).getByRole('region', { name: 'Configuration and dataset' })
    expect(meta).toHaveTextContent('simulator@2 2.0.0')
    expect(meta).toHaveTextContent('costs UNVERIFIED schedule')
    expect(meta).toHaveTextContent('circuit exploratory')
    expect(within(run).getByRole('region', { name: /Data quality/ })).toHaveTextContent('needs 20 complete sessions')
    expect(within(run).getByRole('region', { name: /Rejected signals/ })).toHaveTextContent('missing_short_eligibility')
    readOnly()
  })

  it('filters the trade list and the saved runs without starting anything', async () => {
    const { calls } = mockApi(routes())
    renderAt(<BacktestingLab />)
    const run = await screen.findByTestId('bt-run-demo-both')
    const trades = within(run).getByRole('region', { name: /Trade list/ })
    expect(trades).toHaveTextContent('Trade list (3 of 3)')
    await userEvent.click(within(within(trades).getByRole('group', { name: 'Side' })).getByRole('button', { name: 'short' }))
    expect(trades).toHaveTextContent('Trade list (1 of 3)')
    expect(trades).toHaveTextContent('BBB')
    const controls = screen.getByTestId('bt-controls')
    expect(within(controls).getByRole('group', { name: 'Run' })).toHaveTextContent('demo-strict')
    await userEvent.click(within(within(controls).getByRole('group', { name: 'Circuit' })).getByRole('button', { name: 'strict' }))
    expect(within(controls).getByRole('group', { name: 'Run' })).not.toHaveTextContent('demo-both')
    expect(screen.getByTestId('cli-preview')).toHaveTextContent('--circuit strict')
    await userEvent.click(within(within(controls).getByRole('group', { name: 'Long / short' })).getByRole('button', { name: 'long' }))
    expect(screen.getByTestId('cli-preview')).toHaveTextContent('--experiments mom_long_only,rev_long_only')
    expect(calls.every((u) => u.startsWith('/api/backtest/'))).toBe(true)
    readOnly()
  })

  it('shows unresolved exposure prominently and never as realised', async () => {
    const unresolved = { positions: [{ key: 'SYN|AAA', symbol: 'AAA', side: 'long', strategy: 'momentum_continuation', day: '2026-02-02',
      remaining_qty: 100, entry_price: 100, locked_capital_at_entry_cost: 10000,
      valuation: { last_known_price: 99, notional: 9900, unrealised_gross: -100 } }], count: 1, locked_capital_at_cost: 10000,
      last_valuation_notional: 9900, last_valuation_unrealised: -100,
      label: 'valuation at the last known price only: NOT realised, NOT in P&L or return' }
    mockApi(routes({ '/api/backtest/runs/demo-both': envelope({ runs: [report({ unresolved })], studies: [] }, 'SYNTHETIC') }))
    renderAt(<BacktestingLab />)
    const banner = await screen.findByTestId('bt-unresolved')
    expect(banner).toHaveTextContent('UNRESOLVED EXPOSURE: 1 position(s)')
    expect(banner).toHaveTextContent('NOT realised')
    expect(screen.getByRole('region', { name: 'Unresolved positions (1)' })).toHaveTextContent('10,000.00')
  })

  it('shows comparison, chronological validation and walk-forward studies with their sample warnings', async () => {
    mockApi(routes())
    renderAt(<BacktestingLab />)
    const cmp = await screen.findByTestId('study-demo-compare')
    expect(cmp).toHaveTextContent('no evidence that any strategy is profitable')
    expect(cmp).toHaveTextContent('side and window would both change one strategy spec')
    const val = await screen.findByTestId('study-demo-validate')
    expect(val).toHaveTextContent('chronological, never shuffled')
    expect(val).toHaveTextContent('rev-ls-aw-s5-ce-qs on net_pnl (validation only)')
    expect(val).toHaveTextContent('Out-of-sample (selected variant only, evaluated once)')
    const wf = await screen.findByTestId('study-demo-wf')
    expect(wf).toHaveTextContent('INSUFFICIENT SAMPLE: 2 out-of-sample trade(s)')
    expect(wf).toHaveTextContent('fold 1: mom-ls-aw-s5-ce-qs')
    readOnly()
  })

  it('shows an API failure with retry instead of values', async () => {
    mockApi({ '/api/backtest/runs': 'NETWORK', '/api/backtest/experiments': EXPS })
    renderAt(<BacktestingLab />)
    await waitFor(() => expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument())
    expect(document.body.textContent).not.toMatch(/₹/)
  })
})

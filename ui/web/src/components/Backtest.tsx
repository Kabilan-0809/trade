import { useMemo, useState, type ReactNode } from 'react'
import type { ColumnDef } from '@tanstack/react-table'
import { fmt, fmtTime, useApi, type ApiState, type Envelope } from '../lib/api'
import { DataTable } from './DataTable'
import { ApiError, DataBadge, EnvelopeNotes, KeyValues, Loading, Panel, Stat, Unavailable } from './ui'

/** Backtesting Lab: saved runs and studies from `python -m nse_trader backtest show` (read-only).
 *  Every number is computed by the Python engine; the browser only filters, formats and plots it.
 *  The selectors below filter saved results and compose a CLI command to copy; nothing here starts a run. */

export interface Stats {
  trades: number; gross_pnl?: number; costs?: number; net_pnl: number; win_rate_pct: number | null
  profit_factor: number | null; expectancy: number | null; avg_win: number | null; avg_loss: number | null
  max_consecutive_losses: number; avg_mae: number | null; avg_mfe: number | null; insufficient_sample?: boolean
}
export interface Summary extends Partial<Stats> {
  initial_equity: number; final_equity_realised_basis: number; available_capital_end: number
  locked_capital_unresolved_at_cost: number; gross_pnl: number; net_pnl: number; transaction_costs: number
  return_pct: number | null; trades: number; positions_opened: number; unresolved_positions: number
  trades_per_day: number | null; sessions: number; max_drawdown: number; max_drawdown_pct: number
  sharpe: number | null; sortino: number | null; note?: string; exposure_avg_pct: number | null
  exposure_max_pct: number | null; time_in_market_pct: number | null
}
export interface Scenario {
  strategies: string[]; experiments: string[]; slippage: string; circuit: string | null; liquidity: string
  capital: number | null; session_policy: string; universe: string[] | null; initial_capital: number
}
export interface RunSummary {
  run_id: string; mode: 'synthetic' | 'historical' | 'paper'; data_label: string; status: string; labels: string[]
  summary: Summary; config_hash: string; date_range: { first: string; last: string; sessions: number }; scenario: Scenario
}
export interface Position {
  day: string; chain: string; strategy: string; symbol: string; side: string; entry_time: string; entry_price: number
  window: string | null; tradability: string; circuit_assumed: boolean; qty: number; gross_pnl: number; costs: number
  net_pnl: number; closed: boolean; exit_time: string | null; exit_reasons: string[]; liquidity_fallback: boolean
  mae: number | null; mfe: number | null
}
export interface Report {
  run_id: string; mode: RunSummary['mode']; data_label: string; status: string; labels: string[]; sample_note: string | null
  summary: Summary; by_side: Record<string, Stats>; by_strategy: Record<string, Stats>; by_symbol: Record<string, Stats>
  by_window: Record<string, Stats>; by_chain: Record<string, Stats & { capital_end: number; stopped: string | null; not_run: string[] }>
  signals: { by_side: Record<string, number>; rules_passed_but_ineligible_by_side: Record<string, number> }
  circuit: Record<string, number>; tradability_assumed_trades: number
  liquidity: Record<string, number>; liquidity_fallback_trades: number
  rejections: { orders_and_gates: Record<string, number>; strategy_rules: Record<string, number> }
  risk: { post_fill_breaches: number; halts: number }
  unresolved: { positions: { key: string; symbol: string; side: string; strategy: string; day: string; remaining_qty: number
                             entry_price: number; locked_capital_at_entry_cost: number
                             valuation?: { last_known_price: number; notional: number; unrealised_gross: number } | null }[]
                count: number; locked_capital_at_cost: number; last_valuation_notional: number
                last_valuation_unrealised: number; label: string }
  monthly: { month: string; net_pnl: number; return_pct: number | null; sessions: number }[]
  equity_curve: [string, number][]; drawdown_curve: [string, number, number][]
  positions: Position[]
  rejected_list: { day: string; at: string; type: string; symbol: string | null; strategy: string | null; reason: string | null }[]
  data_quality: { day: string; key: string; reason: string; at?: string }[]
  metadata: Record<string, any>; conventions: string
}
interface StudyRow {
  variant: string; refused?: string | null; trades?: number; net_pnl?: number; transaction_costs?: number
  profit_factor?: number | null; max_drawdown?: number; return_pct?: number | null; sample_note?: string | null
  config_hash?: string; start?: string; end?: string; unresolved_positions?: number
  by_side?: Record<string, { trades: number; net_pnl: number }>
}
export interface Study {
  study_id: string; kind: 'comparison' | 'validation' | 'walk_forward'; mode: string; data_label: string; dataset_id: string
  labels: string[]; rows?: StudyRow[]
  split?: { in_sample: string[]; validation: string[]; out_of_sample: string[]; sessions: Record<string, number>; shuffled: boolean }
  selection?: { metric: string; selected: string; selected_on: string; identity: string }
  in_sample?: StudyRow[]; validation?: StudyRow[]; out_of_sample?: StudyRow
  params?: { train: number; test: number; step: number; anchored: boolean; metric: string }
  folds?: { fold: number; train: string[]; test: string[]; selected: string; test_result: StudyRow }[]
  aggregate_test_only?: { folds: number; test_trades: number; test_net_pnl: number; test_costs: number
                          selection_changes: number; sample_note: string | null }
}
export interface BacktestDoc { runs: RunSummary[]; studies: Study[]; refused: { mode: string; file: string; error: string }[] }
export interface ExperimentsDoc { dimensions: Record<string, string[]>; presets: string[] }

const num = (v: unknown, d = 2) => <span className="num">{fmt(v, d)}</span>
const rupees = (v: unknown) => <span className="num">{typeof v === 'number' ? `₹${fmt(v)}` : '—'}</span>

/** One labelled group of toggle chips. Filters what is displayed; it never changes or starts anything. */
function Chips({ label, value, options, onChange }: {
  label: string; value: string; options: string[]; onChange: (v: string) => void
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-center gap-1">
      <span className="w-24 text-[10px] uppercase tracking-wider text-term-dim">{label}</span>
      {options.map((o) => (
        <button key={o} type="button" aria-pressed={value === o} onClick={() => onChange(o)}
                className={`rounded-sm border px-1.5 py-0.5 text-[11px] ${value === o
                  ? 'border-term-amber text-term-amber' : 'border-term-line text-term-dim hover:text-term-text'}`}>
          {o}
        </button>
      ))}
    </div>
  )
}

/** Display-only line plot of points computed by the engine (no value is derived here). */
export function LinePlot({ points, label, testId, tone = 'var(--color-term-green, #4ade80)' }: {
  points: [string, number][]; label: string; testId: string; tone?: string
}) {
  if (points.length < 2) return <p className="text-xs text-term-dim">Not enough points to plot.</p>
  const ys = points.map((p) => p[1])
  const lo = Math.min(...ys), hi = Math.max(...ys)
  const W = 600, H = 140, span = hi - lo || 1
  const d = points.map((p, i) => `${(i / (points.length - 1)) * W},${H - ((p[1] - lo) / span) * H}`).join(' ')
  return (
    <figure data-testid={testId} aria-label={label}>
      <svg viewBox={`0 0 ${W} ${H}`} className="h-36 w-full" preserveAspectRatio="none" role="img" aria-label={label}>
        <polyline points={d} fill="none" stroke={tone} strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
      </svg>
      <figcaption className="num flex justify-between text-[10px] text-term-dim">
        <span>{points[0][0].slice(0, 16)}</span><span>range {fmt(lo)} … {fmt(hi)}</span>
        <span>{points[points.length - 1][0].slice(0, 16)}</span>
      </figcaption>
    </figure>
  )
}

const POS_COLS: ColumnDef<Position, any>[] = [
  { header: 'Day', accessorKey: 'day' },
  { header: 'Entry', accessorKey: 'entry_time', cell: (c) => <span className="num">{fmtTime(c.getValue())}</span> },
  { header: 'Symbol', accessorKey: 'symbol' },
  { header: 'Side', accessorKey: 'side' },
  { header: 'Strategy', accessorKey: 'strategy' },
  { header: 'Window', accessorKey: 'window' },
  { header: 'Qty', accessorKey: 'qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Entry px', accessorKey: 'entry_price', cell: (c) => num(c.getValue(), 4) },
  { header: 'Exit', accessorKey: 'exit_reasons', cell: (c) => (c.getValue() as string[]).join(', ') },
  { header: 'Net', accessorKey: 'net_pnl', cell: (c) => num(c.getValue()) },
  { header: 'Costs', accessorKey: 'costs', cell: (c) => num(c.getValue()) },
  { header: 'MAE', accessorKey: 'mae', cell: (c) => num(c.getValue()) },
  { header: 'MFE', accessorKey: 'mfe', cell: (c) => num(c.getValue()) },
  { header: 'Assumptions', id: 'asm', accessorFn: (p) => [p.tradability === 'ASSUMED' ? 'tradability' : '',
    p.circuit_assumed ? 'circuit' : '', p.liquidity_fallback ? 'liquidity' : ''].filter(Boolean).join(' · ') || '—',
    cell: (c) => <span className={c.getValue() === '—' ? 'text-term-dim' : 'text-term-amber'}>{c.getValue()}</span> },
  { header: 'Closed', accessorKey: 'closed', cell: (c) => (c.getValue() ? 'yes' : <span className="text-term-red">no</span>) },
]

function Breakdown({ title, rows }: { title: string; rows: Record<string, Stats> }) {
  const data = Object.entries(rows).map(([k, s]) => ({ k, ...s }))
  const cols: ColumnDef<(typeof data)[number], any>[] = [
    { header: title, accessorKey: 'k' },
    { header: 'Trades', accessorKey: 'trades', cell: (c) => num(c.getValue(), 0) },
    { header: 'Net', accessorKey: 'net_pnl', cell: (c) => num(c.getValue()) },
    { header: 'Win %', accessorKey: 'win_rate_pct', cell: (c) => num(c.getValue(), 1) },
    { header: 'PF', accessorKey: 'profit_factor', cell: (c) => num(c.getValue()) },
    { header: 'Expectancy', accessorKey: 'expectancy', cell: (c) => num(c.getValue()) },
    { header: 'Sample', accessorKey: 'insufficient_sample',
      cell: (c) => (c.getValue() ? <span className="text-term-amber">insufficient</span> : 'ok') },
  ]
  return <DataTable data={data} columns={cols} empty={`No closed trades by ${title.toLowerCase()}.`} />
}

const STUDY_COLS: ColumnDef<StudyRow, any>[] = [
  { header: 'Variant', accessorKey: 'variant' },
  { header: 'Range', id: 'rg', accessorFn: (r) => (r.start ? `${r.start} … ${r.end}` : '—') },
  { header: 'Trades', accessorKey: 'trades', cell: (c) => num(c.getValue(), 0) },
  { header: 'Net', accessorKey: 'net_pnl', cell: (c) => num(c.getValue()) },
  { header: 'Costs', accessorKey: 'transaction_costs', cell: (c) => num(c.getValue()) },
  { header: 'PF', accessorKey: 'profit_factor', cell: (c) => num(c.getValue()) },
  { header: 'Max DD', accessorKey: 'max_drawdown', cell: (c) => num(c.getValue()) },
  { header: 'Long / short trades', id: 'ls', accessorFn: (r) => `${r.by_side?.long?.trades ?? 0} / ${r.by_side?.short?.trades ?? 0}` },
  { header: 'Note', id: 'nt', accessorFn: (r) => r.refused ?? (r.sample_note ? 'insufficient sample' : ''),
    cell: (c) => <span className="text-term-amber">{c.getValue()}</span> },
]

function Labels({ labels, testId }: { labels: string[]; testId: string }) {
  return (
    <ul className="space-y-0.5 text-[11px] text-term-amber" data-testid={testId}>
      {labels.map((l) => <li key={l}>▸ {l}</li>)}
    </ul>
  )
}

function StudyView({ s }: { s: Study }) {
  return (
    <Panel title={`Study ${s.study_id} · ${s.kind.replace('_', '-')}`} className="col-span-12" right={<DataBadge label={s.data_label} />}>
      <div data-testid={`study-${s.study_id}`} className="space-y-2">
        <Labels labels={s.labels} testId="study-labels" />
        {s.kind === 'comparison' && <DataTable data={s.rows ?? []} columns={STUDY_COLS} empty="No variants." />}
        {s.kind === 'validation' && s.split && (
          <>
            <KeyValues rows={[
              ['In-sample', `${s.split.in_sample.join(' … ')} (${s.split.sessions.in_sample} sessions)`],
              ['Validation', `${s.split.validation.join(' … ')} (${s.split.sessions.validation} sessions)`],
              ['Out-of-sample', `${s.split.out_of_sample.join(' … ')} (${s.split.sessions.out_of_sample} sessions)`],
              ['Order', s.split.shuffled ? 'SHUFFLED' : 'chronological, never shuffled'],
              ['Selected', `${s.selection?.selected} on ${s.selection?.metric} (${s.selection?.selected_on})`],
              ['OOS lock', <span key="l" className="num">{s.selection?.identity.slice(0, 16)} · one configuration per out-of-sample range</span>],
            ]} />
            <h3 className="text-[11px] uppercase text-term-dim">Validation (selection basis)</h3>
            <DataTable data={s.validation ?? []} columns={STUDY_COLS} />
            <h3 className="text-[11px] uppercase text-term-dim">Out-of-sample (selected variant only, evaluated once)</h3>
            <DataTable data={s.out_of_sample ? [s.out_of_sample] : []} columns={STUDY_COLS} />
            <h3 className="text-[11px] uppercase text-term-dim">In-sample (reported, not used to select)</h3>
            <DataTable data={s.in_sample ?? []} columns={STUDY_COLS} />
          </>
        )}
        {s.kind === 'walk_forward' && (
          <>
            <KeyValues rows={[
              ['Folds', `${s.aggregate_test_only?.folds} · train ${s.params?.train} / test ${s.params?.test} sessions${s.params?.anchored ? ' (anchored)' : ''}`],
              ['Test-only trades', num(s.aggregate_test_only?.test_trades, 0)],
              ['Test-only net', num(s.aggregate_test_only?.test_net_pnl)],
              ['Selection changes', num(s.aggregate_test_only?.selection_changes, 0)],
            ]} />
            {s.aggregate_test_only?.sample_note && <p className="text-[11px] text-term-amber">{s.aggregate_test_only.sample_note}</p>}
            <DataTable data={(s.folds ?? []).map((f) => ({ ...f.test_result, variant: `fold ${f.fold}: ${f.selected}` }))}
                       columns={STUDY_COLS} empty="No folds." />
          </>
        )}
      </div>
    </Panel>
  )
}

function cliPreview(r: RunSummary | undefined, f: Record<string, string>): string {
  const parts = ['python -m nse_trader backtest run', r?.mode === 'historical' ? '--mode historical --dataset <VERSION>' : '--preset demo',
                 '--run-id <new-id>']
  const strat = f.strategy === 'all' ? r?.scenario.strategies ?? [] : [f.strategy]
  if (strat.length) parts.push(`--strategies ${strat.join(',')}`)
  const exps: string[] = []
  const pre: Record<string, string> = { momentum_continuation: 'mom', vwap_reversal: 'rev' }
  if (f.side !== 'all') strat.forEach((s) => exps.push(`${pre[s]}_${f.side}_only`))
  if (f.window !== 'all') strat.forEach((s) => exps.push(`${pre[s]}_window_${f.window}`))
  if (exps.length) parts.push(`--experiments ${exps.join(',')}`)
  if (r) parts.push(`--start ${r.date_range.first} --end ${r.date_range.last}`)
  if (r?.scenario.capital) parts.push(`--capital ${r.scenario.capital}`)
  parts.push(`--slippage ${f.slippage === 'any' ? r?.scenario.slippage ?? 'conservative' : f.slippage}`)
  parts.push(`--circuit ${f.circuit === 'any' ? r?.scenario.circuit ?? 'strict' : f.circuit}`)
  parts.push(`--liquidity ${f.liquidity === 'any' ? r?.scenario.liquidity ?? 'strict' : f.liquidity}`)
  return parts.join(' ')
}

function RunDetail({ id }: { id: string }) {
  const q = useApi<Envelope<{ runs: Report[] }>>(`/api/backtest/runs/${encodeURIComponent(id)}`)
  const [f, setF] = useState({ strategy: 'all', side: 'all', window: 'all' })
  const rep = q.data?.data.runs?.[0]
  const shown = useMemo(() => (rep?.positions ?? []).filter((p) => (f.strategy === 'all' || p.strategy === f.strategy)
    && (f.side === 'all' || p.side === f.side) && (f.window === 'all' || p.window === f.window)), [rep, f])
  if (q.error) return <ApiError error={q.error} onRetry={q.reload} />
  if (!rep) return <Loading what="run" />
  const s = rep.summary, m = rep.metadata
  return (
    <div className="col-span-12 grid grid-cols-12 gap-3" data-testid={`bt-run-${rep.run_id}`}>
      <Panel title={`Run ${rep.run_id} · metrics`} className="col-span-12" right={<DataBadge label={rep.data_label} />}>
        {rep.mode === 'synthetic' && (
          <div role="note" className="mb-2 rounded-sm border border-term-purple/60 bg-term-purple/10 px-2 py-1 text-[11px] text-term-purple">
            SYNTHETIC backtest: invented instruments and prices through the real strategy, risk, simulator and cost code.
            Not market data, not results, no evidence that any strategy is profitable.
          </div>
        )}
        {rep.sample_note && <div role="alert" data-testid="sample-note" className="mb-2 text-[11px] text-term-amber">{rep.sample_note}</div>}
        {rep.unresolved.count > 0 && (
          <div role="alert" data-testid="bt-unresolved" className="mb-2 rounded-sm border border-term-red/60 bg-term-red/10 px-2 py-1 text-[11px] text-term-red">
            UNRESOLVED EXPOSURE: {rep.unresolved.count} position(s); {rep.unresolved.label}
          </div>
        )}
        <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
          <Stat label="Initial equity" value={rupees(s.initial_equity)} />
          <Stat label="Final equity (realised)" value={rupees(s.final_equity_realised_basis)} />
          <Stat label="Net P&L (realised)" value={rupees(s.net_pnl)} sub={`gross ${fmt(s.gross_pnl)} · costs ${fmt(s.transaction_costs)}`} />
          <Stat label="Return %" value={num(s.return_pct)} />
          <Stat label="Max drawdown" value={rupees(s.max_drawdown)} sub={`${fmt(s.max_drawdown_pct)} %`} />
          <Stat label="Trades" value={num(s.trades, 0)} sub={`${fmt(s.trades_per_day)} / day · ${s.sessions} sessions`} />
          <Stat label="Win rate" value={num(s.win_rate_pct, 1)} />
          <Stat label="Profit factor" value={num(s.profit_factor)} />
          <Stat label="Expectancy" value={num(s.expectancy)} sub={`avg win ${fmt(s.avg_win)} · loss ${fmt(s.avg_loss)}`} />
          <Stat label="Max consec. losses" value={num(s.max_consecutive_losses, 0)} />
          <Stat label="Sharpe / Sortino" value={<span className="num">{fmt(s.sharpe)} / {fmt(s.sortino)}</span>} sub={s.note} />
          <Stat label="Exposure avg / max %" value={<span className="num">{fmt(s.exposure_avg_pct, 1)} / {fmt(s.exposure_max_pct, 1)}</span>}
                sub={`MAE ${fmt(s.avg_mae)} · MFE ${fmt(s.avg_mfe)}`} />
        </div>
        <div className="mt-2"><Labels labels={rep.labels} testId="run-labels" /></div>
      </Panel>
      <Panel title="Equity curve (realised + open at mark; locked capital at cost)" className="col-span-12 xl:col-span-6">
        <LinePlot points={rep.equity_curve} label="equity curve" testId="equity-curve" />
      </Panel>
      <Panel title="Drawdown" className="col-span-12 xl:col-span-6">
        <LinePlot points={rep.drawdown_curve.map((p) => [p[0], p[1]] as [string, number])} label="drawdown curve"
                  testId="drawdown-curve" tone="var(--color-term-red, #f87171)" />
      </Panel>
      <Panel title="Monthly returns" className="col-span-12 lg:col-span-4">
        <DataTable data={rep.monthly} columns={[
          { header: 'Month', accessorKey: 'month' },
          { header: 'Net', accessorKey: 'net_pnl', cell: (c) => num(c.getValue()) },
          { header: 'Return %', accessorKey: 'return_pct', cell: (c) => num(c.getValue()) },
          { header: 'Sessions', accessorKey: 'sessions', cell: (c) => num(c.getValue(), 0) },
        ]} empty="No sessions." />
      </Panel>
      <Panel title="Long / short" className="col-span-12 lg:col-span-4"><Breakdown title="Side" rows={rep.by_side} /></Panel>
      <Panel title="Momentum / reversal" className="col-span-12 lg:col-span-4"><Breakdown title="Strategy" rows={rep.by_strategy} /></Panel>
      <Panel title="Time windows" className="col-span-12 lg:col-span-6"><Breakdown title="Window" rows={rep.by_window} /></Panel>
      <Panel title="Stocks" className="col-span-12 lg:col-span-6"><Breakdown title="Symbol" rows={rep.by_symbol} /></Panel>
      <Panel title={`Trade list (${shown.length} of ${rep.positions.length})`} className="col-span-12">
        <div className="mb-2 space-y-1">
          <Chips label="Strategy" value={f.strategy} options={['all', 'momentum_continuation', 'vwap_reversal']} onChange={(v) => setF({ ...f, strategy: v })} />
          <Chips label="Side" value={f.side} options={['all', 'long', 'short']} onChange={(v) => setF({ ...f, side: v })} />
          <Chips label="Window" value={f.window} options={['all', 'opening', 'mid_morning', 'afternoon', 'late']} onChange={(v) => setF({ ...f, window: v })} />
        </div>
        <DataTable data={shown} columns={POS_COLS} empty="No trades match." maxHeight={360} />
      </Panel>
      <Panel title="Signals, eligibility and assumptions" className="col-span-12 lg:col-span-6">
        <KeyValues rows={[
          ['Signals long / short', `${rep.signals.by_side.long ?? 0} / ${rep.signals.by_side.short ?? 0}`],
          ['Rules passed, ineligible (long / short)', `${rep.signals.rules_passed_but_ineligible_by_side.long ?? 0} / ${rep.signals.rules_passed_but_ineligible_by_side.short ?? 0}`],
          ['Circuit: verified / excluded / assumed', `${rep.circuit.verified_circuit} / ${rep.circuit.excluded_unverified_circuit} / ${rep.circuit.assumption_dependent_circuit}`],
          ['Trades dependent on circuit assumption', num(rep.circuit.trades_dependent_on_circuit_assumption, 0)],
          ['Trades under tradability assumption', num(rep.tradability_assumed_trades, 0)],
          ['Liquidity fallback trades', num(rep.liquidity_fallback_trades, 0)],
          ['Post-fill risk breaches / halts', `${rep.risk.post_fill_breaches} / ${rep.risk.halts}`],
        ]} />
      </Panel>
      <Panel title="Rejected signals and orders" className="col-span-12 lg:col-span-6">
        <KeyValues rows={[...Object.entries(rep.rejections.orders_and_gates).map(([k, v]) => [k, num(v, 0)] as [string, ReactNode]),
                          ...Object.entries(rep.rejections.strategy_rules).map(([k, v]) => [`rule: ${k}`, num(v, 0)] as [string, ReactNode])]} />
        <DataTable data={rep.rejected_list} maxHeight={200} empty="No rejected orders." columns={[
          { header: 'Day', accessorKey: 'day' }, { header: 'At', accessorKey: 'at', cell: (c) => fmtTime(c.getValue()) },
          { header: 'Type', accessorKey: 'type' }, { header: 'Symbol', accessorKey: 'symbol' },
          { header: 'Reason', accessorKey: 'reason', cell: (c) => <span className="text-term-dim">{c.getValue()}</span> },
        ]} />
      </Panel>
      <Panel title={`Unresolved positions (${rep.unresolved.count})`} className="col-span-12 lg:col-span-6">
        <DataTable data={rep.unresolved.positions} empty="None: every position was exited inside its session." columns={[
          { header: 'Day', accessorKey: 'day' }, { header: 'Symbol', accessorKey: 'symbol' }, { header: 'Side', accessorKey: 'side' },
          { header: 'Remaining', accessorKey: 'remaining_qty', cell: (c) => num(c.getValue(), 0) },
          { header: 'Locked at cost', accessorKey: 'locked_capital_at_entry_cost', cell: (c) => num(c.getValue()) },
          { header: 'Unrealised at last price', id: 'u', accessorFn: (u) => u.valuation?.unrealised_gross ?? null, cell: (c) => num(c.getValue()) },
        ]} />
        <p className="mt-1 text-[11px] text-term-dim">{rep.unresolved.label}</p>
      </Panel>
      <Panel title={`Data quality (${rep.data_quality.length})`} className="col-span-12 lg:col-span-6">
        <DataTable data={rep.data_quality} maxHeight={200} empty="No data faults or input notes." columns={[
          { header: 'Day', accessorKey: 'day' }, { header: 'Key', accessorKey: 'key' },
          { header: 'Reason', accessorKey: 'reason', cell: (c) => <span className="text-term-dim">{c.getValue()}</span> },
        ]} />
      </Panel>
      <Panel title="Configuration and dataset" className="col-span-12">
        <KeyValues rows={[
          ['Run / config hash', <span key="h" className="num">{rep.run_id} · {String(m.config_hash).slice(0, 16)}</span>],
          ['Dataset', `${m.dataset_id} (${m.dataset_version}) · fingerprint ${String(m.data_fingerprint).slice(0, 16)}`],
          ['Strategies', Object.entries(m.strategy_versions ?? {}).map(([k, v]) => `${k}: ${v}`).join(' · ')],
          ['Experiments', (m.experiments ?? []).map((e: any) => e.experiment).join(', ') || 'none (baselines)'],
          ['Simulator / execution / costs', `${m.simulator?.ref} ${m.simulator?.version} · ${m.execution_model?.ref} · costs ${m.cost_model?.verified ? 'verified' : 'UNVERIFIED schedule'}`],
          ['Scenarios', `slippage ${m.slippage_scenario} (${m.slippage_bps} bps) · circuit ${m.circuit_scenario} · liquidity ${m.liquidity_scenario}`],
          ['Capital', `${fmt(m.capital?.initial)} · books ${m.capital?.books}`],
          ['Date range', `${m.date_range?.first} … ${m.date_range?.last} (${m.date_range?.sessions} sessions)`],
          ['Universe', `${m.universe?.size} instruments`],
          ['Session policy', m.session_policy],
          ['Software', `package ${m.software?.package} · backtest ${m.software?.backtest} · code ${String(m.software?.code_fingerprint).slice(0, 12)}`],
        ]} />
      </Panel>
    </div>
  )
}

export function BacktestLabView({ q, x }: { q: ApiState<Envelope<BacktestDoc>>; x: ApiState<Envelope<ExperimentsDoc>> }) {
  const [sel, setSel] = useState<string | null>(null)
  const [f, setF] = useState({ strategy: 'all', side: 'all', window: 'all', slippage: 'any', circuit: 'any', liquidity: 'any' })
  if (q.error) return <ApiError error={q.error} onRetry={q.reload} />
  if (!q.data) return <Loading what="backtests" />
  const d = q.data.data
  const runs = (d.runs ?? []).filter((r) => (f.slippage === 'any' || r.scenario.slippage === f.slippage)
    && (f.circuit === 'any' || r.scenario.circuit === f.circuit) && (f.liquidity === 'any' || r.scenario.liquidity === f.liquidity)
    && (f.strategy === 'all' || r.scenario.strategies.includes(f.strategy)))
  const current = runs.find((r) => r.run_id === sel) ?? runs[0]
  const dims = x.data?.data.dimensions
  if (!d.runs?.length && !d.studies?.length) {
    return (
      <Unavailable title="No backtest runs">
        No saved backtest exists yet, so nothing is shown. Synthetic runs are written by tools/backtest_demo.py; historical
        runs stay refused until the dataset passes the readiness gate.
      </Unavailable>
    )
  }
  return (
    <div className="grid grid-cols-12 gap-3">
      <Panel title="Controls (filters over saved results)" className="col-span-12" right={<DataBadge label="SYSTEM" />}>
        <div className="space-y-1" data-testid="bt-controls">
          <Chips label="Strategy" value={f.strategy} options={['all', 'momentum_continuation', 'vwap_reversal']} onChange={(v) => setF({ ...f, strategy: v })} />
          <Chips label="Long / short" value={f.side} options={['all', 'long', 'short']} onChange={(v) => setF({ ...f, side: v })} />
          <Chips label="Time window" value={f.window} options={['all', ...((dims?.window ?? []).filter((w) => w !== 'all'))]} onChange={(v) => setF({ ...f, window: v })} />
          <Chips label="Slippage" value={f.slippage} options={['any', ...(dims?.slippage ?? [])]} onChange={(v) => setF({ ...f, slippage: v })} />
          <Chips label="Circuit" value={f.circuit} options={['any', ...(dims?.circuit ?? [])]} onChange={(v) => setF({ ...f, circuit: v })} />
          <Chips label="Liquidity" value={f.liquidity} options={['any', ...(dims?.liquidity ?? [])]} onChange={(v) => setF({ ...f, liquidity: v })} />
          <Chips label="Run" value={current?.run_id ?? ''} options={runs.map((r) => r.run_id)} onChange={setSel} />
        </div>
        <p className="mt-2 text-[11px] text-term-dim">
          Read-only: these selectors filter saved runs; date range, universe, capital and cost assumptions are shown per run.
          To run a new configuration, copy the command (it runs in a terminal, never from this page):
        </p>
        <pre data-testid="cli-preview" className="num mt-1 whitespace-pre-wrap rounded-sm border border-term-line bg-term-panel2 px-2 py-1 text-[11px]">
          {cliPreview(current, f)}
        </pre>
        <EnvelopeNotes env={q.data} />
      </Panel>
      <Panel title={`Saved runs (${runs.length} of ${d.runs.length})`} className="col-span-12">
        <DataTable data={runs} empty="No saved run matches the filters." columns={[
          { header: 'Run', accessorKey: 'run_id' }, { header: 'Data', accessorKey: 'data_label' },
          { header: 'Range', id: 'r', accessorFn: (r) => `${r.date_range.first} … ${r.date_range.last}` },
          { header: 'Strategies', id: 's', accessorFn: (r) => r.scenario.strategies.join(', ') },
          { header: 'Slip / circuit / liquidity', id: 'sc', accessorFn: (r) => `${r.scenario.slippage} / ${r.scenario.circuit} / ${r.scenario.liquidity}` },
          { header: 'Trades', id: 't', accessorFn: (r) => r.summary.trades, cell: (c) => num(c.getValue(), 0) },
          { header: 'Net (realised)', id: 'n', accessorFn: (r) => r.summary.net_pnl, cell: (c) => num(c.getValue()) },
          { header: 'Max DD', id: 'dd', accessorFn: (r) => r.summary.max_drawdown, cell: (c) => num(c.getValue()) },
          { header: 'Unresolved', id: 'u', accessorFn: (r) => r.summary.unresolved_positions, cell: (c) => num(c.getValue(), 0) },
        ]} />
      </Panel>
      {current && <RunDetail key={current.run_id} id={current.run_id} />}
      {(d.studies ?? []).map((s) => <StudyDetail key={s.study_id} id={s.study_id} />)}
    </div>
  )
}

function StudyDetail({ id }: { id: string }) {
  const q = useApi<Envelope<{ studies: Study[] }>>(`/api/backtest/runs/${encodeURIComponent(id)}`)
  const s = q.data?.data.studies?.find((x) => x.study_id === id)
  if (q.error) return <div className="col-span-12"><ApiError error={q.error} onRetry={q.reload} /></div>
  if (!s) return <div className="col-span-12"><Loading what={`study ${id}`} /></div>
  return <StudyView s={s} />
}

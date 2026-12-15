import type { ColumnDef } from '@tanstack/react-table'
import { fmt, fmtTime, type ApiState, type Envelope } from '../lib/api'
import { DataTable } from './DataTable'
import { BookBadge } from './PortfolioRisk'
import { ApiError, DataBadge, EnvelopeNotes, KeyValues, Loading, Panel, Stat, Unavailable } from './ui'

/** Saved simulator runs from `python -m nse_trader simulator show`. Display only; nothing is computed here. */

export interface SimEvent {
  seq: number; at: string; step: string; type: string; key: string | null; symbol: string | null
  strategy: string | null; signal_ref: string | null; requested_qty: number | null; executed_qty: number | null
  price: number | null; raw_price: number | null; slippage_bps: number | null; costs: number | null
  remaining_qty: number | null; position_state: string | null; risk_decision: string | null; reason: string | null
  liquidity_basis?: string | null; liquidity_label?: string | null
  breaches?: { limit: string; value?: number; limit_value?: number; detail: string }[]
}
export interface Valuation {
  last_known_price: number; price_time: string; notional: number; unrealised_gross: number; label: string
}
export interface Unresolved {
  key: string; symbol: string; strategy: string; side: string; qty: number; remaining_qty?: number
  entry_price?: number; reason: string; pending_exit: ExitOrder | null; valuation?: Valuation | null
}
export interface LiquidityReport {
  scenario: string | null; exit_qty_total: number; exit_qty_participation_cap: number
  exit_qty_fallback_assumed: number; fallback_pct_of_exit_qty: number; fallback_fills: number
  exit_bars_held_for_volume_evidence: number; label: string
}
export interface EntryOrder {
  intent_id: string; strategy: string; key: string; symbol: string; side: string; decision_time: string
  window_end: string; signal_price: number; requested_qty: number; filled_qty: number; remaining_qty: number
  unfilled_qty: number; state: string; reasons: string[]
}
export interface ExitOrder {
  key: string; intent_id: string; strategy: string; reason: string; scheduled_at: string; requested_qty: number
  filled_qty: number; remaining_qty: number; state: string; retries: number
}
export interface SimPosition {
  key: string; symbol: string; side: string; strategy: string; qty: number; entry_price: number; stop: number
  target: number | null; entry_time: string
}
export interface SimRun {
  run_id: string; mode: 'synthetic' | 'historical' | 'paper'; data_label: string; day: string; dataset_id: string
  status: string; clock: string | null; started_at: string | null; ended_at: string | null; kill_switch: boolean
  blocked_instruments: Record<string, string>; halts: { reason: string; detail: string }[]
  pending_entries: EntryOrder[]; partial_fills: EntryOrder[]; rejected_orders: EntryOrder[]
  open_positions: SimPosition[]; pending_exits: ExitOrder[]
  unresolved: Unresolved[]
  contains_unresolved_exposure?: boolean
  unresolved_exposure?: { positions: number; remaining_qty: number; notional_at_last_price: number
                          unrealised_at_last_price: number; unpriced: string[]; label: string } | null
  liquidity?: LiquidityReport
  risk_breaches?: SimEvent[]
  executed_fills: SimEvent[]
  totals: { fills: number; costs: number; entries: number; rejected: number; closed_trades: number
            realised_net: number; equity: number | null; equity_basis?: string }
  metadata: { simulator?: { ref: string; version: string }; execution_model?: { ref: string; sha256: string }
              cost_model?: { ref: string; sha256: string }; slippage_scenario?: string; labels?: string[]
              liquidity_scenario?: { name: string } }
  events: number
}
export interface SimDoc { runs: SimRun[]; refused: { mode: string; file: string; error: string }[]; live_trading: false }

/** SYNTHETIC / HISTORICAL REPLAY / PAPER, from the run's own mode. */
export function RunBadge({ mode }: { mode: SimRun['mode'] }) {
  if (mode === 'synthetic') return <DataBadge label="SYNTHETIC" />
  if (mode === 'historical') return <DataBadge label="HISTORICAL REPLAY" />
  return <BookBadge mode="paper" />
}

const num = (v: unknown, d = 2) => <span className="num">{fmt(v, d)}</span>

const FILL_COLS: ColumnDef<SimEvent, any>[] = [
  { header: 'Time', accessorKey: 'at', cell: (c) => <span className="num">{fmtTime(c.getValue())}</span> },
  { header: 'Symbol', accessorKey: 'symbol' },
  { header: 'Event', accessorKey: 'type' },
  { header: 'Req', accessorKey: 'requested_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Exec', accessorKey: 'executed_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Left', accessorKey: 'remaining_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Raw', accessorKey: 'raw_price', cell: (c) => num(c.getValue(), 4) },
  { header: 'Fill', accessorKey: 'price', cell: (c) => num(c.getValue(), 4) },
  { header: 'Slip bps', accessorKey: 'slippage_bps', cell: (c) => num(c.getValue(), 1) },
  { header: 'Costs', accessorKey: 'costs', cell: (c) => num(c.getValue()) },
  { header: 'Liquidity', accessorKey: 'liquidity_basis', cell: (c) => {
    const v = c.getValue() as string | null | undefined
    if (!v) return <span className="text-term-dim">—</span>
    return v === 'fallback_reduced_lookback'
      ? <span className="text-term-amber" title="exploratory fallback: not measured, not verified">ASSUMED (fallback)</span>
      : <span className="text-term-dim">participation cap</span>
  } },
  { header: 'Reason', accessorKey: 'reason', cell: (c) => <span className="text-term-dim">{c.getValue()}</span> },
]

const UNRESOLVED_COLS: ColumnDef<Unresolved, any>[] = [
  { header: 'Symbol', accessorKey: 'symbol' },
  { header: 'Side', accessorKey: 'side' },
  { header: 'Strategy', accessorKey: 'strategy' },
  { header: 'Remaining qty', id: 'rq', accessorFn: (u) => u.remaining_qty ?? u.qty, cell: (c) => num(c.getValue(), 0) },
  { header: 'Entry', accessorKey: 'entry_price', cell: (c) => num(c.getValue(), 4) },
  { header: 'Last known price', id: 'lp', accessorFn: (u) => u.valuation?.last_known_price ?? null, cell: (c) => num(c.getValue(), 4) },
  { header: 'Price time', id: 'pt', accessorFn: (u) => u.valuation?.price_time ?? null,
    cell: (c) => <span className="num">{fmtTime(c.getValue())}</span> },
  { header: 'Valuation (notional)', id: 'vn', accessorFn: (u) => u.valuation?.notional ?? null, cell: (c) => num(c.getValue()) },
  { header: 'Unrealised at last price', id: 'vu', accessorFn: (u) => u.valuation?.unrealised_gross ?? null, cell: (c) => num(c.getValue()) },
  { header: 'Pending exit', id: 'pe', accessorFn: (u) => u.pending_exit ? `${u.pending_exit.reason} · ${u.pending_exit.retries} retries` : '—' },
]

function LiquidityRows({ l }: { l: LiquidityReport }) {
  return (
    <KeyValues rows={[
      ['Scenario', l.scenario ?? '—'],
      ['Exit shares filled', num(l.exit_qty_total, 0)],
      ['· participation cap', num(l.exit_qty_participation_cap, 0)],
      ['· fallback (ASSUMED)', <span key="f" className={l.exit_qty_fallback_assumed ? 'text-term-amber' : undefined}>
        {fmt(l.exit_qty_fallback_assumed, 0)} sh · {fmt(l.fallback_pct_of_exit_qty, 1)} % · {l.fallback_fills} fills</span>],
      ['Bars held for evidence', num(l.exit_bars_held_for_volume_evidence, 0)],
      ['Basis', <span key="b" className="text-term-dim">{l.label}</span>],
    ]} />
  )
}

const ENTRY_COLS: ColumnDef<EntryOrder, any>[] = [
  { header: 'Decided', accessorKey: 'decision_time', cell: (c) => <span className="num">{fmtTime(c.getValue())}</span> },
  { header: 'Symbol', accessorKey: 'symbol' },
  { header: 'Side', accessorKey: 'side' },
  { header: 'Strategy', accessorKey: 'strategy' },
  { header: 'State', accessorKey: 'state' },
  { header: 'Requested', accessorKey: 'requested_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Filled', accessorKey: 'filled_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Remaining', accessorKey: 'remaining_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Unfilled', accessorKey: 'unfilled_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Reason', accessorKey: 'reasons', cell: (c) => <span className="text-term-dim">{(c.getValue() as string[]).slice(-1)[0] ?? '—'}</span> },
]

const EXIT_COLS: ColumnDef<ExitOrder, any>[] = [
  { header: 'Symbol', accessorKey: 'key' },
  { header: 'Reason', accessorKey: 'reason' },
  { header: 'Scheduled', accessorKey: 'scheduled_at', cell: (c) => <span className="num">{fmtTime(c.getValue())}</span> },
  { header: 'State', accessorKey: 'state' },
  { header: 'Requested', accessorKey: 'requested_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Filled', accessorKey: 'filled_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Remaining', accessorKey: 'remaining_qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Retries', accessorKey: 'retries', cell: (c) => num(c.getValue(), 0) },
]

const POS_COLS: ColumnDef<SimPosition, any>[] = [
  { header: 'Symbol', accessorKey: 'symbol' },
  { header: 'Side', accessorKey: 'side' },
  { header: 'Strategy', accessorKey: 'strategy' },
  { header: 'Qty', accessorKey: 'qty', cell: (c) => num(c.getValue(), 0) },
  { header: 'Entry', accessorKey: 'entry_price', cell: (c) => num(c.getValue(), 4) },
  { header: 'Stop', accessorKey: 'stop', cell: (c) => num(c.getValue(), 4) },
  { header: 'Target', accessorKey: 'target', cell: (c) => num(c.getValue(), 4) },
  { header: 'Since', accessorKey: 'entry_time', cell: (c) => <span className="num">{fmtTime(c.getValue())}</span> },
]

function RunCard({ r }: { r: SimRun }) {
  return (
    <div className="col-span-12 grid grid-cols-12 gap-3" data-testid={`run-${r.mode}-${r.run_id}`}>
      <Panel title={`Simulator run ${r.run_id} · ${r.day}`} className="col-span-12 lg:col-span-7" right={<RunBadge mode={r.mode} />}>
        {r.mode === 'synthetic' && (
          <div role="note" className="mb-2 rounded-sm border border-term-purple/60 bg-term-purple/10 px-2 py-1 text-[11px] text-term-purple">
            SYNTHETIC run: invented instruments, prices and scripted decisions. Exercises the simulator only; not market data,
            not backtest results, not evidence that any strategy works.
          </div>
        )}
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <Stat label="Status" value={r.status.toUpperCase()} tone={r.status === 'completed' ? undefined : 'warn'}
                sub={`clock ${fmtTime(r.clock)}`} />
          <Stat label="Fills" value={r.totals.fills} sub={`costs ₹${fmt(r.totals.costs)}`} />
          <Stat label="Realised net" value={`₹${fmt(r.totals.realised_net)}`} sub={`${r.totals.closed_trades} exit fills`} />
          <Stat label="Unresolved" value={r.unresolved.length} tone={r.unresolved.length ? 'down' : 'dim'} sub="at session end" />
        </div>
        {r.contains_unresolved_exposure && (
          <div role="alert" data-testid="unresolved-exposure"
               className="mt-2 rounded-sm border border-term-red/60 bg-term-red/10 px-2 py-1 text-[11px] text-term-red">
            {r.unresolved_exposure?.label ?? 'UNRESOLVED EXPOSURE at session end'}
            {r.totals.equity_basis ? ` · equity ${r.totals.equity_basis}` : ''}
          </div>
        )}
        <ul className="mt-2 space-y-0.5 text-[11px] text-term-amber" aria-label="run labels">
          {(r.metadata.labels ?? []).map((l) => <li key={l}>▸ {l}</li>)}
        </ul>
      </Panel>
      <Panel title="Simulator state" className="col-span-12 lg:col-span-5">
        <SimStateRows r={r} />
      </Panel>
      {r.unresolved.length > 0 && (
        <Panel title={`Unresolved exits (${r.unresolved.length})`} className="col-span-12">
          <ul className="mb-2 space-y-0.5 text-xs text-term-red" data-testid="unresolved">
            {r.unresolved.map((u) => (
              <li key={u.key}>UNRESOLVED · {u.symbol} {u.side} {u.remaining_qty ?? u.qty} sh ({u.strategy}): {u.reason}</li>
            ))}
          </ul>
          <DataTable data={r.unresolved} columns={UNRESOLVED_COLS} empty="None." />
          <p className="mt-1 text-[11px] text-term-dim">
            Last known price and valuation are shown separately for information only: not an exit, not realised, no
            square-off at the last close is assumed.
          </p>
        </Panel>
      )}
      {r.liquidity && (
        <Panel title="Exit liquidity basis" className="col-span-12 xl:col-span-6">
          <LiquidityRows l={r.liquidity} />
        </Panel>
      )}
      {r.risk_breaches && (
        <Panel title={`Post-fill risk breaches (${r.risk_breaches.length})`} className="col-span-12 xl:col-span-6">
          {r.risk_breaches.length === 0 ? <p className="text-xs text-term-dim">No limit breached after any fill.</p> : (
            <ul className="space-y-0.5 text-xs text-term-red" data-testid="risk-breaches">
              {r.risk_breaches.map((b) => <li key={b.seq}>{fmtTime(b.at)} · {b.symbol}: {b.reason}</li>)}
            </ul>
          )}
        </Panel>
      )}
      <Panel title={`Pending entries (${r.pending_entries.length})`} className="col-span-12 xl:col-span-6">
        <DataTable data={r.pending_entries} columns={ENTRY_COLS} empty="No pending entries." />
      </Panel>
      <Panel title={`Pending exits (${r.pending_exits.length})`} className="col-span-12 xl:col-span-6">
        <DataTable data={r.pending_exits} columns={EXIT_COLS} empty="No pending exits." />
      </Panel>
      <Panel title={`Open positions (${r.open_positions.length})`} className="col-span-12 xl:col-span-6">
        <DataTable data={r.open_positions} columns={POS_COLS} empty="No open positions." />
      </Panel>
      <Panel title={`Partial fills (${r.partial_fills.length})`} className="col-span-12 xl:col-span-6">
        <DataTable data={r.partial_fills} columns={ENTRY_COLS} empty="No partial fills." />
      </Panel>
      <Panel title={`Executed fills (${r.executed_fills.length}) · slippage and costs`} className="col-span-12">
        <DataTable data={r.executed_fills} columns={FILL_COLS} empty="No fills." maxHeight={360} />
      </Panel>
      <Panel title={`Rejected orders (${r.rejected_orders.length})`} className="col-span-12">
        <DataTable data={r.rejected_orders} columns={ENTRY_COLS} empty="No rejected orders." />
      </Panel>
    </div>
  )
}

export function SimStateRows({ r }: { r: SimRun }) {
  const blocked = Object.entries(r.blocked_instruments)
  return (
    <KeyValues rows={[
      ['Mode', <span key="m" className="flex items-center gap-2"><RunBadge mode={r.mode} /> {r.data_label}</span>],
      ['Dataset', r.dataset_id],
      ['Window', `${fmtTime(r.started_at)} – ${r.ended_at ? fmtTime(r.ended_at) : 'running'}`],
      ['Kill switch', r.kill_switch ? <span key="k" className="text-term-red">ACTIVE during run: no new entries</span> : 'off'],
      ['Halts', r.halts.length ? <span key="h" className="text-term-red">{r.halts.map((h) => h.reason).join(', ')}</span> : 'none'],
      ['Data faults', blocked.length ? blocked.map(([k, v]) => `${k}: ${v}`).join('; ') : 'none'],
      ['Working orders', `${r.pending_entries.length} entries · ${r.pending_exits.length} exits`],
      ['Simulator', `${r.metadata.simulator?.ref ?? '—'} v${r.metadata.simulator?.version ?? '?'}`],
      ['Execution / costs', `${r.metadata.execution_model?.ref ?? '—'} · slippage ${r.metadata.slippage_scenario ?? '—'}`],
      ['Liquidity scenario', r.metadata.liquidity_scenario?.name ?? '—'],
      ['Post-fill breaches', r.risk_breaches?.length ? <span key="pb" className="text-term-red">{r.risk_breaches.length}</span> : 'none'],
      ['Unresolved exposure', r.contains_unresolved_exposure
        ? <span key="ue" className="text-term-red">{r.unresolved_exposure?.positions ?? r.unresolved.length} position(s), {fmt(r.unresolved_exposure?.remaining_qty, 0)} sh</span>
        : 'none'],
    ]} />
  )
}

export function SimulatorRunsView({ q }: { q: ApiState<Envelope<SimDoc>> }) {
  if (q.error) return <ApiError error={q.error} onRetry={q.reload} />
  if (!q.data) return <Loading what="simulator runs" />
  const d = q.data.data
  return (
    <div className="grid grid-cols-12 gap-3">
      <div className="col-span-12"><EnvelopeNotes env={q.data} /></div>
      {d.runs.length === 0 ? (
        <Panel title="Simulator runs" className="col-span-12" right={<DataBadge label={q.data.label} />}>
          <Unavailable title="No simulator runs">
            No synthetic, historical-replay or paper simulator run has been saved under runtime/simulator. No fills,
            positions or P&amp;L are shown.
          </Unavailable>
        </Panel>
      ) : d.runs.map((r) => <RunCard key={`${r.mode}/${r.run_id}`} r={r} />)}
    </div>
  )
}

/** Compact per-run state for the Risk Control page. */
export function SimulatorStatePanel({ q }: { q: ApiState<Envelope<SimDoc>> }) {
  if (q.error) return <ApiError error={q.error} onRetry={q.reload} />
  if (!q.data) return <Loading what="simulator state" />
  const runs = q.data.data.runs
  if (runs.length === 0) return <Unavailable title="No simulator runs">No simulator run has been saved; no simulator state to show.</Unavailable>
  return (
    <div className="space-y-3">
      {runs.map((r) => (
        <div key={`${r.mode}/${r.run_id}`} className="rounded-sm border border-term-line p-2" data-testid={`sim-state-${r.run_id}`}>
          <div className="mb-1 flex items-center gap-2 text-xs"><RunBadge mode={r.mode} /> {r.run_id} · {r.status.toUpperCase()}
            {r.unresolved.length > 0 && <span className="text-term-red">UNRESOLVED {r.unresolved.length}</span>}</div>
          <SimStateRows r={r} />
        </div>
      ))}
    </div>
  )
}

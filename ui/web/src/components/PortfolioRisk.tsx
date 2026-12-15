import type { ReactNode } from 'react'
import type { ColumnDef } from '@tanstack/react-table'
import { fmt, fmtTime, type ApiState, type Envelope } from '../lib/api'
import { DataTable } from './DataTable'
import { ApiError, DataBadge, EnvelopeNotes, KeyValues, Loading, Panel, Stat, Unavailable } from './ui'

/** Every number below is computed by `python -m nse_trader portfolio|risk show`; the browser only formats. */

export interface Usage { used: number | null; limit: number | null; pct_of_equity?: number | null }
export interface BookPosition {
  key: string; symbol: string; side: string; strategy: string; qty: number; entry_price: number; entry_time: string
  stop: number; target: number | null; mark: number | null; mark_time: string | null; unrealised: number | null
  open_risk: number; notional: number | null; tradability: string; labels: string[]
}
export interface ClosedTrade {
  symbol: string; side: string; strategy: string; qty: number; entry_price: number; exit_price: number
  exit_reason: string; exit_time: string; gross_pnl: number; costs: number; net_pnl: number
}
export interface Halt { reason: string; detail: string; at: string; active: boolean }
export interface BookSummary {
  book_id: string; mode: 'historical' | 'paper' | 'synthetic'; data_label: string; strategies: string[]
  trading_day: string | null; initial_capital: number; equity: number | null; realised_net: number; costs_paid: number
  unrealised: number | null; day_start_equity: number | null; day_pnl: number | null
  usage: Record<'open_positions' | 'long_positions' | 'short_positions' | 'open_risk' | 'gross_exposure' | 'daily_loss', Usage>
  unmarked: string[]; halts: Halt[]; positions: BookPosition[]; closed_trades: number; recent_closed: ClosedTrade[]
  metadata: { labels?: string[]; demo_allocation?: DemoAllocation; cost_model?: { ref: string; sha256: string }
              slippage_scenario?: string | null; circuit_scenario?: string | null; software_version?: string }
  updated_at: string
}
interface DemoAllocation {
  decided_at: string; order: string[]
  accepted: { symbol: string; side: string; strategy: string; qty: number; binding: string }[]
  rejected: { symbol: string; side: string; reasons: string[]; binding: string | null }[]
}
export interface PortfolioDoc {
  portfolio_spec: string; live_trading: false; books: BookSummary[]
  refused: { mode: string; file: string; error: string }[]; capital_label: string
}
export interface RiskDoc {
  portfolio_spec: string; limits: Record<string, number | boolean>; sizing: Record<string, unknown>
  initial_capital: number; capital_label: string
  kill_switch: { active: boolean; file: string; managed_by: string }
  safety_rules: string[]; overridable: false; live_trading: false
  books: Pick<BookSummary, 'book_id' | 'mode' | 'data_label' | 'equity' | 'usage' | 'halts' | 'unmarked'>[]
}

/** The book's own data class (SYNTHETIC / HISTORICAL / PAPER), separate from the API transport label. */
export function BookBadge({ mode }: { mode: BookSummary['mode'] }) {
  if (mode === 'synthetic') return <DataBadge label="SYNTHETIC" />
  const style = mode === 'historical' ? 'border-term-blue/60 text-term-blue bg-term-blue/10'
    : 'border-term-amber/60 text-term-amber bg-term-amber/10'
  return (
    <span data-testid="book-badge" data-label={mode}
          className={`num inline-flex items-center rounded-sm border px-1.5 py-0.5 text-[10px] font-semibold tracking-wider ${style}`}>
      {mode === 'historical' ? 'HISTORICAL' : 'PAPER · SIMULATED'}
    </span>
  )
}

const tone = (v: number | null | undefined) => (v == null ? 'dim' : v > 0 ? 'up' : v < 0 ? 'down' : undefined)
const money = (v: number | null | undefined) => (v == null ? 'UNAVAILABLE' : `₹${fmt(v)}`)

function UsageRow({ name, u, isCount = false }: { name: string; u: Usage; isCount?: boolean }) {
  const ratio = u.used != null && u.limit ? Math.min(1, u.used / u.limit) : null
  const color = ratio == null ? 'bg-term-dim' : ratio >= 1 ? 'bg-term-red' : ratio >= 0.75 ? 'bg-term-amber' : 'bg-term-green'
  return (
    <div className="grid grid-cols-12 items-center gap-2 py-0.5 text-xs" data-testid={`usage-${name}`}>
      <div className="col-span-4 text-term-dim">{name}</div>
      <div className="col-span-4 h-1.5 rounded-sm bg-term-panel2">
        {ratio != null && <div className={`h-1.5 rounded-sm ${color}`} style={{ width: `${ratio * 100}%` }} />}
      </div>
      <div className="num col-span-4 text-right">
        {u.used == null || u.limit == null ? <span className="text-term-dim">UNAVAILABLE</span>
          : isCount ? `${u.used} / ${u.limit}` : `${fmt(u.used, 0)} / ${fmt(u.limit, 0)}`}
      </div>
    </div>
  )
}

export function UsagePanel({ usage }: { usage: BookSummary['usage'] }) {
  return (
    <div>
      <UsageRow name="open positions" u={usage.open_positions} isCount />
      <UsageRow name="long positions" u={usage.long_positions} isCount />
      <UsageRow name="short positions" u={usage.short_positions} isCount />
      <UsageRow name="open risk ₹" u={usage.open_risk} />
      <UsageRow name="gross exposure ₹" u={usage.gross_exposure} />
      <UsageRow name="daily loss ₹" u={usage.daily_loss} />
    </div>
  )
}

const POSITION_COLS: ColumnDef<BookPosition, any>[] = [
  { header: 'Symbol', accessorKey: 'symbol' },
  { header: 'Side', accessorKey: 'side' },
  { header: 'Strategy', accessorKey: 'strategy' },
  { header: 'Qty', accessorKey: 'qty', cell: (c) => <span className="num">{c.getValue()}</span> },
  { header: 'Entry', accessorKey: 'entry_price', cell: (c) => <span className="num">{fmt(c.getValue())} @ {fmtTime(c.row.original.entry_time)}</span> },
  { header: 'Stop', accessorKey: 'stop', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'Target', accessorKey: 'target', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'Mark', accessorKey: 'mark', cell: (c) => <span className="num">{c.getValue() == null ? 'UNMARKED' : `${fmt(c.getValue())} @ ${fmtTime(c.row.original.mark_time)}`}</span> },
  { header: 'Unrealised', accessorKey: 'unrealised', cell: (c) => <span className={`num ${c.getValue() > 0 ? 'text-term-green' : c.getValue() < 0 ? 'text-term-red' : ''}`}>{fmt(c.getValue())}</span> },
  { header: 'Open risk', accessorKey: 'open_risk', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'Tradability', accessorKey: 'tradability', cell: (c) => <span className={c.getValue() === 'VERIFIED' ? 'text-term-green' : 'text-term-amber'}>{c.getValue()}</span> },
]

const CLOSED_COLS: ColumnDef<ClosedTrade, any>[] = [
  { header: 'Symbol', accessorKey: 'symbol' },
  { header: 'Side', accessorKey: 'side' },
  { header: 'Qty', accessorKey: 'qty', cell: (c) => <span className="num">{c.getValue()}</span> },
  { header: 'Entry', accessorKey: 'entry_price', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'Exit', accessorKey: 'exit_price', cell: (c) => <span className="num">{fmt(c.getValue())} @ {fmtTime(c.row.original.exit_time)}</span> },
  { header: 'Reason', accessorKey: 'exit_reason' },
  { header: 'Gross', accessorKey: 'gross_pnl', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'Costs', accessorKey: 'costs', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'Net', accessorKey: 'net_pnl', cell: (c) => <span className={`num ${c.getValue() > 0 ? 'text-term-green' : c.getValue() < 0 ? 'text-term-red' : ''}`}>{fmt(c.getValue())}</span> },
]

function BookCard({ b, transport }: { b: BookSummary; transport: string }) {
  const labels = b.metadata.labels ?? []
  const alloc = b.metadata.demo_allocation
  return (
    <div className="col-span-12 grid grid-cols-12 gap-3" data-testid={`book-${b.mode}-${b.book_id}`}>
      <Panel title={`Book ${b.book_id} · ${b.strategies.join(' + ')}`} className="col-span-12 lg:col-span-7"
             right={<><BookBadge mode={b.mode} /><DataBadge label={transport} /></>}>
        {b.mode === 'synthetic' && (
          <div role="note" className="mb-2 rounded-sm border border-term-purple/60 bg-term-purple/10 px-2 py-1 text-[11px] text-term-purple">
            SYNTHETIC demonstration book: invented instruments, prices, volumes and signals. Not market data, not backtest
            results, not evidence that any strategy works.
          </div>
        )}
        <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
          <Stat label="Equity" value={money(b.equity)} tone={b.equity == null ? 'warn' : undefined}
                sub={`start ₹${fmt(b.initial_capital, 0)}`} />
          <Stat label="Day P&L" value={money(b.day_pnl)} tone={tone(b.day_pnl)} sub={`day ${b.trading_day ?? '—'}`} />
          <Stat label="Realised net" value={money(b.realised_net)} tone={tone(b.realised_net)} sub="after costs" />
          <Stat label="Unrealised" value={money(b.unrealised)} tone={tone(b.unrealised)} sub="at marks" />
          <Stat label="Costs paid" value={money(b.costs_paid)} tone="dim" sub="UNVERIFIED rates" />
        </div>
        {b.unmarked.length > 0 && (
          <div className="mt-2 text-xs text-term-red">Unmarked: {b.unmarked.join(', ')}: equity unknown, new entries fail closed.</div>
        )}
        {labels.length > 0 && (
          <ul className="mt-2 space-y-0.5 text-[11px] text-term-amber" aria-label="assumption labels">
            {labels.map((l) => <li key={l}>▸ {l}</li>)}
          </ul>
        )}
      </Panel>
      <Panel title="Limit usage" className="col-span-12 lg:col-span-5">
        <UsagePanel usage={b.usage} />
        <div className="mt-2 text-[11px]">
          {b.halts.length === 0 ? <span className="text-term-dim">No active halts.</span>
            : b.halts.map((h) => <div key={h.reason} className="text-term-red">HALTED · {h.reason}: {h.detail}</div>)}
        </div>
      </Panel>
      <Panel title={`Open positions (${b.positions.length})`} className="col-span-12">
        <DataTable data={b.positions} columns={POSITION_COLS} empty="No open positions." />
      </Panel>
      <Panel title={`Closed trades (${b.closed_trades}, last 10)`} className="col-span-12 lg:col-span-7">
        <DataTable data={b.recent_closed} columns={CLOSED_COLS} empty="No closed trades." />
      </Panel>
      <Panel title="Run metadata" className="col-span-12 lg:col-span-5">
        <KeyValues rows={[
          ['Cost model', b.metadata.cost_model ? `${b.metadata.cost_model.ref} · ${b.metadata.cost_model.sha256.slice(0, 12)}` : '—'],
          ['Slippage scenario', b.metadata.slippage_scenario ?? '—'],
          ['Circuit scenario', b.metadata.circuit_scenario ?? '—'],
          ['Software', b.metadata.software_version ?? '—'],
          ['Updated', b.updated_at],
        ]} />
      </Panel>
      {alloc && (
        <Panel title={`Allocation decisions · ${fmtTime(alloc.decided_at)}`} className="col-span-12">
          <ul className="space-y-0.5 text-xs">
            {alloc.accepted.map((a) => (
              <li key={a.symbol} className="text-term-green">✓ {a.symbol} {a.side} {a.strategy}: {a.qty} sh (binding: {a.binding})</li>
            ))}
            {alloc.rejected.map((r) => (
              <li key={r.symbol} className="text-term-red">✗ {r.symbol} {r.side}: {r.reasons.join('; ')}</li>
            ))}
          </ul>
        </Panel>
      )}
    </div>
  )
}

export function PortfolioView({ q }: { q: ApiState<Envelope<PortfolioDoc>> }) {
  if (q.error) return <ApiError error={q.error} onRetry={q.reload} />
  if (!q.data) return <Loading what="portfolio books" />
  const d = q.data.data
  return (
    <div className="grid grid-cols-12 gap-3">
      <div className="col-span-12"><EnvelopeNotes env={q.data} /></div>
      {d.books.length === 0 ? (
        <Panel title="Books" className="col-span-12" right={<DataBadge label={q.data.label} />}>
          <Unavailable title="No books yet">
            No historical, paper or synthetic book exists under runtime/portfolio. No balances, positions or P&amp;L are
            shown. Broker account data is never read by the engine and no order can be placed.
          </Unavailable>
        </Panel>
      ) : d.books.map((b) => <BookCard key={`${b.mode}/${b.book_id}`} b={b} transport={q.data!.label} />)}
      {d.refused.length > 0 && (
        <Panel title="Refused book files" className="col-span-12">
          <ul className="text-xs text-term-red">{d.refused.map((r) => <li key={r.file}>{r.mode}/{r.file}: {r.error}</li>)}</ul>
        </Panel>
      )}
    </div>
  )
}

const LIMIT_TEXT: [string, string, string][] = [
  ['risk_per_trade_pct', 'Risk per trade', '% of equity'],
  ['max_open_risk_pct', 'Combined open risk', '% of equity'],
  ['max_daily_loss_pct', 'Daily loss limit', '% of day-start equity'],
  ['max_gross_exposure_pct', 'Gross exposure', '% of equity'],
  ['max_open_positions', 'Max open positions', ''],
  ['max_long_positions', 'Max long positions', ''],
  ['max_short_positions', 'Max short positions', ''],
  ['max_positions_per_symbol', 'Positions per stock', '(no pyramiding)'],
]

export function RiskLimitsView({ q }: { q: ApiState<Envelope<RiskDoc>> }) {
  if (q.error) return <ApiError error={q.error} onRetry={q.reload} />
  if (!q.data) return <Loading what="risk limits" />
  const d = q.data.data
  return (
    <div className="space-y-3">
      <KeyValues rows={[
        ['Specification', `${d.portfolio_spec} (research defaults, not approved real-money settings)`],
        ['Kill switch', d.kill_switch.active ? <span className="text-term-red">ACTIVE · {d.kill_switch.file}: no new entries</span>
          : `off · ${d.kill_switch.file} absent (managed by a human only)`],
        ['Overridable', d.overridable ? 'yes' : <span className="text-term-green">no: Claude and the UI cannot change or bypass a limit</span>],
        ['Capital', `₹${fmt(d.initial_capital, 0)} · ${d.capital_label}`],
        ...LIMIT_TEXT.map(([k, name, unit]) => [name, <span key={k} className="num">{String(d.limits[k])} {unit}</span>] as [string, ReactNode]),
        ['Liquidity cap', <span key="liq" className="num">{String(d.sizing.max_participation_pct_of_bar_volume)} % of mean volume, {String(d.sizing.participation_lookback_bars)} prior 1-minute bars</span>],
      ]} />
      <div>
        <div className="mb-1 text-[10px] uppercase tracking-wider text-term-dim">Deterministic safety rules</div>
        <ul className="space-y-0.5 text-[11px] text-term-dim">{d.safety_rules.map((r) => <li key={r}>▸ {r}</li>)}</ul>
      </div>
      <div>
        <div className="mb-1 text-[10px] uppercase tracking-wider text-term-dim">Usage per book</div>
        {d.books.length === 0 ? <div className="text-xs text-term-dim">No books yet: no usage to show.</div>
          : d.books.map((b) => (
            <div key={`${b.mode}/${b.book_id}`} className="mb-2 rounded-sm border border-term-line p-2">
              <div className="mb-1 flex items-center gap-2 text-xs"><BookBadge mode={b.mode} /> {b.book_id}
                {b.halts.map((h) => <span key={h.reason} className="text-term-red">HALTED · {h.reason}</span>)}</div>
              <UsagePanel usage={b.usage} />
            </div>
          ))}
      </div>
    </div>
  )
}

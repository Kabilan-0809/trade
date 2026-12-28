import { useMemo, useState } from 'react'
import type { ColumnDef } from '@tanstack/react-table'
import { useApi, fmt, fmtTime, type Envelope } from '../lib/api'
import { DataTable } from '../components/DataTable'
import { ApiError, DataBadge, EnvelopeNotes, KeyValues, Loading, PageHeader, Panel, Stat, Unavailable } from '../components/ui'

interface LastCandle { minute: string; open: number; high: number; low: number; close: number; volume: number; validation: string | null }
interface Row {
  key: string; symbol: string; kind: string; available: boolean; ltp: number | null; cp: number | null
  change_pct: number | null; bid: number | null; ask: number | null; vtt: number | null; ltt: string | null
  recv_age_seconds: number | null; trade_age_seconds: number | null; last_candle: LastCandle | null
}
interface Feed {
  running: boolean; up?: boolean; reason?: string | null; age_seconds?: number; status?: string; status_since?: string
  updated_at?: string; outcome?: string | null; reconnects?: number; frames?: number; decode_errors?: number; subscribed?: number
  with_data?: number; last_frame_at?: string | null; market_info?: { segment_status: Record<string, string> } | null
  candles?: Record<string, number>; universe?: { fetched_at: string; count: number }; rows?: Row[]
}

const HIDE = [/holiday calendar for 2026/, /settings\.json not found/]
const tone = (v: number | null) => (v == null ? '' : v > 0 ? 'text-term-green' : v < 0 ? 'text-term-red' : '')

const columns: ColumnDef<Row, any>[] = [
  { accessorKey: 'symbol', header: 'Symbol', cell: (c) => <span className={c.row.original.kind === 'index' ? 'text-term-amber' : ''}>{c.getValue()}</span> },
  { accessorKey: 'ltp', header: 'LTP', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { accessorKey: 'change_pct', header: 'Chg %', cell: (c) => <span className={`num ${tone(c.getValue())}`}>{fmt(c.getValue())}</span> },
  { accessorKey: 'bid', header: 'Bid', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { accessorKey: 'ask', header: 'Ask', cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { accessorKey: 'vtt', header: 'Volume', cell: (c) => <span className="num">{c.getValue() == null ? '—' : Number(c.getValue()).toLocaleString('en-IN')}</span> },
  { accessorKey: 'ltt', header: 'Last trade', cell: (c) => <span className="num">{fmtTime(c.getValue())}</span> },
  { accessorKey: 'recv_age_seconds', header: 'Msg age s', cell: (c) => <span className="num">{fmt(c.getValue(), 1)}</span> },
  { accessorKey: 'trade_age_seconds', header: 'Trade age s', cell: (c) => <span className="num">{fmt(c.getValue(), 1)}</span> },
  {
    id: 'candle', header: 'Last 1m candle', accessorFn: (r) => r.last_candle?.minute ?? '',
    cell: (c) => {
      const k = c.row.original.last_candle
      return k ? <span className="num">{fmtTime(k.minute)} O {fmt(k.open)} H {fmt(k.high)} L {fmt(k.low)} C {fmt(k.close)} V {k.volume} · {k.validation ?? '—'}</span> : <span className="text-term-dim">—</span>
    },
  },
]

export default function LiveFeed() {
  const feed = useApi<Envelope<Feed>>('/api/live/feed', 3_000)
  const [q, setQ] = useState('')
  const d = feed.data?.data
  const rows = useMemo(() => (d?.rows ?? []).filter((r) => !q || r.symbol.toLowerCase().includes(q.toLowerCase())), [d, q])
  const state = !d ? '—' : !d.running ? 'NOT RUNNING' : d.status ?? '—'
  return (
    <div>
      <PageHeader title="Live Feed" subtitle="Upstox V3 WebSocket, Full mode, observation only (no orders). Values come from the Python engine; nothing is computed here." />
      {feed.error ? <ApiError error={feed.error} onRetry={feed.reload} /> : !feed.data ? <Loading /> : (
        <div className="grid grid-cols-12 gap-3">
          <Panel title="Feed status" className="col-span-12 xl:col-span-4"
                 right={<>{feed.data && <DataBadge label={feed.data.label} />}<span className="text-[10px] text-term-dim">polled 3 s</span></>}>
            <Stat label="State" value={state} tone={d?.up ? 'up' : 'down'} sub={d?.reason ?? (d?.running ? `since ${fmtTime(d?.status_since)} IST` : 'start it with: python -m nse_trader feed run')} />
            {d?.updated_at && (
              <KeyValues rows={[
                ['Snapshot', `${fmtTime(d.updated_at)} IST (${fmt(d.age_seconds, 1)} s ago)`],
                ['Subscribed / with data', `${d.subscribed ?? '—'} / ${d.with_data ?? '—'}`],
                ['Frames / decode errors', `${d.frames ?? '—'} / ${d.decode_errors ?? '—'}`],
                ['Last frame', `${fmtTime(d.last_frame_at)} IST`],
                ['Reconnects', String(d.reconnects ?? '—')],
                ['Run outcome', d.outcome ?? (d.running ? 'running' : '—')],
                ['NSE_EQ segment', d.market_info?.segment_status?.NSE_EQ ?? '—'],
                ['Candles', Object.entries(d.candles ?? {}).map(([k, v]) => `${k} ${v}`).join(' · ') || '—'],
                ['Universe snapshot', d.universe ? `${d.universe.count} members, fetched ${d.universe.fetched_at.slice(0, 10)}` : '—'],
              ]} />
            )}
            <EnvelopeNotes env={feed.data} hide={HIDE} />
          </Panel>
          <Panel title="Live screener" className="col-span-12 xl:col-span-8"
                 right={<input aria-label="Filter symbols" value={q} onChange={(e) => setQ(e.target.value)} placeholder="filter symbol"
                               className="rounded-sm border border-term-line bg-term-bg px-2 py-0.5 text-xs" />}>
            {d?.rows?.length ? <DataTable data={rows} columns={columns} maxHeight={640} empty="No symbol matches." />
              : <Unavailable title="No live data">The feed has not written a snapshot yet.</Unavailable>}
          </Panel>
        </div>
      )}
    </div>
  )
}

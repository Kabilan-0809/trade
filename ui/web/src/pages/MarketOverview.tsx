import { useApi, fmt, fmtTime, type Envelope } from '../lib/api'
import { ApiError, DataBadge, EnvelopeNotes, KeyValues, Loading, PageHeader, Panel, Stat, Unavailable } from '../components/ui'

interface Quote {
  instrument_key: string; last_price: number; last_trade_time: string | null; net_change: number | null
  ohlc: { open?: number; high?: number; low?: number; close?: number }
  freshness: { status: string; age_seconds: number | null }
}
interface Clock {
  now_ist: string; phase: string; day_status: string; is_trading_day: boolean; closed_reason: string | null
  minutes_to_open: number | null; minutes_to_close: number | null; next_open_ist: string; calendar_status: string
}
interface Universe { index: string; count: number; mapped: number; age: { age_days: number; status: string }; fetched_at: string; source: string }
interface CalDay { date: string; weekday: string; day_status: string; holiday: string | null; special_session: string | null; calendar_status: string }

const NAMES: Record<string, string> = {
  'NSE_INDEX|Nifty 50': 'NIFTY 50', 'NSE_INDEX|Nifty Bank': 'NIFTY BANK', 'NSE_INDEX|Nifty 500': 'NIFTY 500',
}
const HIDE = [/holiday calendar for 2026/, /settings\.json not found/, /scanner\.json not found/]

function IndexCard({ q }: { q: Quote }) {
  const tone = q.net_change == null ? undefined : q.net_change >= 0 ? 'up' : 'down'
  return (
    <div className="rounded-sm border border-term-line bg-term-bg/50 p-3">
      <div className="flex flex-wrap items-center justify-between gap-x-2">
        <span className="text-xs font-semibold tracking-wider text-term-amber">{NAMES[q.instrument_key] ?? q.instrument_key}</span>
        <span className={`num text-[10px] uppercase ${q.freshness?.status === 'fresh' ? 'text-term-green' : 'text-term-amber'}`}>
          {q.freshness?.status?.replace(/_/g, ' ') ?? '—'}
        </span>
      </div>
      <Stat label="Last" value={fmt(q.last_price)} tone={tone}
            sub={<>chg <span className={tone === 'up' ? 'text-term-green' : tone === 'down' ? 'text-term-red' : ''}>
              {q.net_change != null && q.net_change > 0 ? '+' : ''}{fmt(q.net_change)}</span> pts</>} />
      <div className="num text-[11px] text-term-dim">last trade {fmtTime(q.last_trade_time)} IST</div>
      <div className="num mt-2 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] text-term-dim">
        <span>O {fmt(q.ohlc?.open)}</span><span>H {fmt(q.ohlc?.high)}</span><span>L {fmt(q.ohlc?.low)}</span>
      </div>
    </div>
  )
}

export default function MarketOverview() {
  const idx = useApi<Envelope<{ phase: string; quotes: Quote[] }>>('/api/market/indices', 15_000)
  const clk = useApi<Envelope<Clock>>('/api/system/clock', 30_000)
  const uni = useApi<Envelope<Universe>>('/api/system/universe')
  const cal = useApi<Envelope<{ days: CalDay[] }>>('/api/system/calendar?days=7')
  const c = clk.data?.data
  const u = uni.data?.data

  return (
    <div>
      <PageHeader title="Market Overview" subtitle="NSE cash market and indices. Values come from the Python engine; nothing is computed here." />
      <div className="grid grid-cols-12 gap-3">
        <Panel title="Indices" className="col-span-12 2xl:col-span-8"
               right={<>{idx.data && <DataBadge label={idx.data.label} />}<span className="text-[10px] text-term-dim">Upstox REST quote · polled 15 s</span></>}>
          {idx.error ? <ApiError error={idx.error} onRetry={idx.reload} /> : !idx.data ? <Loading /> :
            idx.data.data?.quotes?.length ? (
              <>
                <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                  {idx.data.data.quotes.map((q) => <IndexCard key={q.instrument_key} q={q} />)}
                </div>
                <EnvelopeNotes env={idx.data} hide={HIDE} />
              </>
            ) : (
              <Unavailable title="No index quotes">
                {idx.data.errors?.join('; ') || 'The provider returned no quotes.'}
              </Unavailable>
            )}
        </Panel>

        <Panel title="Market Status" className="col-span-12 md:col-span-6 xl:col-span-4 2xl:col-span-4" right={<DataBadge label="SYSTEM" />}>
          {clk.error ? <ApiError error={clk.error} onRetry={clk.reload} /> : !c ? <Loading /> : (
            <>
              <KeyValues rows={[
                ['Time (IST)', c.now_ist.replace('T', ' ').slice(0, 19)],
                ['Phase', <span className={c.phase === 'open' ? 'text-term-green' : 'text-term-amber'}>{c.phase}</span>],
                ['Day', `${c.day_status}${c.closed_reason ? ` (${c.closed_reason})` : ''}`],
                ['To close', c.minutes_to_close != null ? `${c.minutes_to_close} min` : '—'],
                ['To open', c.minutes_to_open != null ? `${c.minutes_to_open} min` : '—'],
                ['Next open', c.next_open_ist.replace('T', ' ')],
                ['Calendar', c.calendar_status],
              ]} />
              <EnvelopeNotes env={clk.data!} />
            </>
          )}
        </Panel>

        <Panel title="Market Breadth" className="col-span-12 md:col-span-6 xl:col-span-4">
          <Unavailable title="Not implemented">
            The Python engine has no breadth capability yet (advances / declines). The NSE MCP
            <span className="num"> get_market_breadth</span> tool is a candidate source, but only for interactive
            use until NSE confirms automated use and storage in writing (SYSTEM_CAPABILITIES 5.6).
          </Unavailable>
        </Panel>

        <Panel title="Top Gainers / Losers" className="col-span-12 md:col-span-6 xl:col-span-4">
          <Unavailable title="Blocked">
            Live ranking is part of the scanner, and live scanning is blocked (SYSTEM_CAPABILITIES 9.2, 10.7).
            Saved replay scans are on the Scanner page.
          </Unavailable>
        </Panel>

        <Panel title="Universe" className="col-span-12 md:col-span-6 xl:col-span-4" right={<DataBadge label="SYSTEM" />}>
          {uni.error ? <ApiError error={uni.error} onRetry={uni.reload} /> : !u ? <Loading /> : uni.data?.ok ? (
            <KeyValues rows={[
              ['Index', u.index],
              ['Members', `${u.count} (${u.mapped} mapped to instrument keys)`],
              ['Snapshot', `${u.fetched_at.replace('T', ' ').slice(0, 16)} · ${u.age.status} (${u.age.age_days} d)`],
              ['Source', <span className="break-all">{u.source}</span>],
              ['Refresh', 'automated download paused (no permission recorded)'],
            ]} />
          ) : <Unavailable>{uni.data?.errors?.join('; ')}</Unavailable>}
        </Panel>

        <Panel title="Trading Calendar · next 7 days" className="col-span-12 xl:col-span-4" right={<DataBadge label="SYSTEM" />}>
          {cal.error ? <ApiError error={cal.error} onRetry={cal.reload} /> : !cal.data ? <Loading /> : (
            <table className="num w-full text-xs">
              <tbody>
                {cal.data.data.days.map((d) => (
                  <tr key={d.date} className="border-b border-term-line/50">
                    <td className="py-0.5 text-term-dim">{d.weekday}</td>
                    <td>{d.date}</td>
                    <td className={d.day_status === 'trading_day' ? 'text-term-green' : 'text-term-dim'}>
                      {d.day_status}{d.holiday ? ` · ${d.holiday}` : ''}{d.special_session ? ` · ${d.special_session}` : ''}
                    </td>
                    <td className="text-right text-[10px] text-term-dim">{d.calendar_status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
      </div>
    </div>
  )
}

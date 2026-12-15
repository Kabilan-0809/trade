import { useMemo, useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useApi, fmt, fmtTime, type ApiState, type DataLabel, type Envelope } from '../lib/api'
import { CandleChart, type Candle, type OverlayLine } from '../components/CandleChart'
import { ApiError, DataBadge, EnvelopeNotes, KeyValues, Loading, PageHeader, Panel, Unavailable } from '../components/ui'

interface CandleData {
  label: string; instrument_key: string; interval_minutes: number; count: number
  freshness: { status: string; expected_complete: number; have_complete: number; missing_starts: string[]; last_complete_start: string | null }
  candles: Candle[]
}
interface Indicator { name: string; status: string; value: number | null; as_of_bar: string | null; detail: string; bars_used: number; bars_required: number }
interface IndResult {
  label: string; window: { status: string; problems: string[] }
  previous_close: { value: number | null; date: string | null; status: string }
  last_completed_bar: string | null; indicators: Record<string, Indicator>
}
interface SeriesValue { status: string; value: number | null; detail?: string }
type SeriesPoint = { time: string; bar: 'present' | 'missing' } & Record<string, SeriesValue | string>
export interface IndicatorSeries {
  as_of: string; session: string; interval_minutes: number; indicator_names: string[]
  warmup_bars_before_session: number; excluded_incomplete_or_future: number
  points_total: number; points_missing_bar: number; valid_points: Record<string, number>
  points: SeriesPoint[]
}
interface SeriesResult { label: string; instrument_key: string; window: { status: string; problems: string[] }; series?: IndicatorSeries }

const HIDE = [/holiday calendar for 2026/, /settings\.json not found/, /scanner\.json not found/]
const LINE_COLORS = ['#3fa9ff', '#b48cff', '#ffb000']
const SOURCES = [
  { value: 'live', label: 'Live (today)' },
  { value: 'replay', label: 'Historical replay' },
  { value: 'synthetic', label: 'Synthetic dataset' },
] as const
type Source = (typeof SOURCES)[number]['value']

const pretty = (name: string) => name.replace(/^ema_(\d+)$/, 'EMA $1').replace(/^vwap$/, 'VWAP')

/** Python's series as chart lines; a non-valid value becomes a gap, never a number. */
export function seriesToOverlays(s: IndicatorSeries): OverlayLine[] {
  return s.indicator_names.map((name, i) => ({
    key: name, label: pretty(name), color: LINE_COLORS[i % LINE_COLORS.length],
    points: s.points.map((p) => {
      const v = p[name] as SeriesValue | undefined
      return { time: p.time, value: v && v.status === 'valid' ? v.value : null }
    }),
  }))
}

function query(params: Record<string, string | undefined>) {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v)
  return q.toString()
}

export default function StockAnalysis() {
  const [params, setParams] = useSearchParams()
  const symbol = (params.get('symbol') || 'RELIANCE').toUpperCase()
  const source = (SOURCES.some((s) => s.value === params.get('source')) ? params.get('source') : 'live') as Source
  const date = source === 'live' ? '' : params.get('date') ?? ''
  const dataset = source === 'synthetic' ? params.get('dataset') ?? '' : ''
  const [form, setForm] = useState({ symbol, source, date, dataset })
  const [hidden, setHidden] = useState<string[]>([])

  const ready = source === 'live' || (date !== '' && (source === 'replay' || dataset !== ''))
  const qs = query({ symbol, source: source === 'live' ? undefined : source, date: date || undefined, dataset: dataset || undefined })
  const poll = source === 'live' ? 60_000 : 0
  const cd = useApi<Envelope<CandleData>>(ready ? `/api/stock/candles?${qs}&interval=5` : null, poll)
  const ind = useApi<Envelope<{ results: IndResult[] }>>(ready ? `/api/stock/indicators?${qs}` : null, poll)
  const ser = useApi<Envelope<{ results: SeriesResult[] }>>(ready ? `/api/stock/indicator-series?${qs}` : null, poll)
  const c = cd.data?.data
  const r = ind.data?.data?.results?.[0]
  const sr = ser.data?.data?.results?.[0]
  const s = sr?.series
  const overlays = useMemo(() => (s ? seriesToOverlays(s) : []), [s])
  const candles = useMemo(() => c?.candles ?? [], [c])

  const apply = (e: FormEvent) => {
    e.preventDefault()
    setParams(query({ symbol: form.symbol.trim().toUpperCase(), source: form.source === 'live' ? undefined : form.source,
                      date: form.source === 'live' ? undefined : form.date,
                      dataset: form.source === 'synthetic' ? form.dataset.trim() : undefined }))
  }
  const toggle = (key: string) => setHidden((h) => (h.includes(key) ? h.filter((k) => k !== key) : [...h, key]))
  const when = source === 'live' ? 'today' : date
  const input = 'num rounded-sm border border-term-line bg-term-panel px-2 py-1 text-xs text-term-text outline-none focus:border-term-amber'

  return (
    <div>
      <PageHeader title="Stock Analysis" subtitle="5-minute candles with the engine's EMA 9, EMA 21 and VWAP as of each bar's close. Cash equities only."
        right={
          <form className="flex flex-wrap items-center gap-1" onSubmit={apply} aria-label="Chart source">
            <select aria-label="Source" value={form.source} className={input}
                    onChange={(e) => setForm({ ...form, source: e.target.value as Source })}>
              {SOURCES.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            {form.source !== 'live' && (
              <input aria-label="Session date" type="date" required value={form.date} className={input}
                     onChange={(e) => setForm({ ...form, date: e.target.value })} />
            )}
            {form.source === 'synthetic' && (
              <input aria-label="Dataset" placeholder="dataset name" required value={form.dataset} spellCheck={false}
                     className={`${input} w-28`} onChange={(e) => setForm({ ...form, dataset: e.target.value })} />
            )}
            <input aria-label="Symbol" value={form.symbol} spellCheck={false} className={`${input} w-32 uppercase text-term-amber`}
                   onChange={(e) => setForm({ ...form, symbol: e.target.value })} />
            <button className="rounded-sm border border-term-line bg-term-panel2 px-3 py-1 text-xs hover:border-term-amber hover:text-term-amber">Load</button>
          </form>
        } />
      {!ready ? (
        <Unavailable title="Choose a session">A {source === 'replay' ? 'historical replay' : 'synthetic'} chart needs a session date{source === 'synthetic' ? ' and a dataset name' : ''}.</Unavailable>
      ) : (
      <div className="grid grid-cols-12 gap-3">
        <Panel title={`${symbol} · 5 min · ${when}`} className="col-span-12 xl:col-span-9"
               right={<>{cd.data && <DataBadge label={cd.data.label} />}<span className="text-[10px] text-term-dim">{sourceNote(source)}</span></>}>
          {cd.error ? <ApiError error={cd.error} onRetry={cd.reload} /> : !cd.data ? <Loading what="candles" /> : !cd.data.ok ? (
            <Unavailable title="No candles">{cd.data.errors.join('; ')}</Unavailable>
          ) : c && c.candles.length ? (
            <>
              <Legend series={ser} overlays={overlays} hidden={hidden} toggle={toggle} candleLabel={cd.data.label} />
              <CandleChart candles={candles} overlays={overlays} hidden={hidden} />
              <div className="num mt-2 flex flex-wrap gap-x-4 gap-y-0.5 text-[11px] text-term-dim">
                <span>freshness <span className={c.freshness.status === 'fresh' ? 'text-term-green' : 'text-term-amber'}>{c.freshness.status.replace(/_/g, ' ')}</span></span>
                <span>complete bars {c.freshness.have_complete}/{c.freshness.expected_complete}</span>
                <span>missing {c.freshness.missing_starts.length ? c.freshness.missing_starts.map(fmtTime).join(', ') : 'none'}</span>
                <span>last complete {fmtTime(c.freshness.last_complete_start)}</span>
                <span>as of {cd.data.as_of?.replace('T', ' ').slice(0, 16)} IST</span>
              </div>
              <EnvelopeNotes env={cd.data} hide={HIDE} />
            </>
          ) : <Unavailable title="No bars">No candles for this session (market closed, not yet open, or no data).</Unavailable>}
        </Panel>

        <Panel title="Indicators (latest)" className="col-span-12 xl:col-span-3" right={ind.data && <DataBadge label={ind.data.label} />}>
          {ind.error ? <ApiError error={ind.error} onRetry={ind.reload} /> : !ind.data ? <Loading /> : !r ? (
            <Unavailable>{ind.data.errors.join('; ') || 'No result.'}</Unavailable>
          ) : (
            <>
              <KeyValues rows={[
                ['Window', <span className={r.window.status === 'complete' ? 'text-term-green' : 'text-term-amber'}>{r.window.status}</span>],
                ['Prev close', r.previous_close.status === 'ok' ? `${fmt(r.previous_close.value)} (${r.previous_close.date})` : r.previous_close.status],
                ['Last bar', fmtTime(r.last_completed_bar)],
              ]} />
              {r.window.problems.length > 0 && (
                <ul className="mt-2 text-[11px] text-term-amber">{r.window.problems.slice(0, 6).map((p) => <li key={p}>▲ {p}</li>)}</ul>
              )}
              <table className="num mt-3 w-full text-xs">
                <tbody>
                  {Object.values(r.indicators ?? {}).map((i) => (
                    <tr key={i.name} className="border-b border-term-line/50">
                      <td className="py-1 text-term-dim">{i.name}</td>
                      <td className="text-right">{i.status === 'valid' ? fmt(i.value, i.name.includes('ratio') || i.name.includes('relative') ? 3 : 2) : '—'}</td>
                      <td className={`pl-2 text-right text-[10px] ${i.status === 'valid' ? 'text-term-green' : 'text-term-amber'}`}>{i.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="mt-2 text-[10px] text-term-dim">A value is shown only when its status is valid. Measurements, not signals.</p>
            </>
          )}
        </Panel>

        <Panel title="Indicator series · per bar" className="col-span-12 md:col-span-6" right={ser.data && <DataBadge label={ser.data.label} />}>
          <SeriesStatus series={ser} />
        </Panel>
        <Panel title="Cash-equity controls" className="col-span-12 md:col-span-6">
          <Unavailable title="Not yet available">
            Short-selling permission, intraday (MIS) availability, ASM/GSM surveillance, corporate actions and
            point-in-time index membership are not implemented in the engine, so nothing is shown here. The scanner
            marks them unknown and short candidates unverified (SYSTEM_CAPABILITIES 10).
          </Unavailable>
        </Panel>
      </div>
      )}
    </div>
  )
}

function sourceNote(source: Source) {
  if (source === 'live') return 'Upstox REST · refreshed 60 s · grey = forming bar'
  if (source === 'replay') return 'cached real data replayed as of 15:30 · not live'
  return 'generated test data · not NSE data'
}

type SeriesState = ApiState<Envelope<{ results: SeriesResult[] }>>

/** Legend and visibility toggles. Values are Python's latest valid value, otherwise its status. */
function Legend({ series, overlays, hidden, toggle, candleLabel }: {
  series: SeriesState; overlays: OverlayLine[]; hidden: string[]; toggle: (k: string) => void; candleLabel: DataLabel
}) {
  const s = series.data?.data?.results?.[0]?.series
  const last = s?.points[s.points.length - 1]
  return (
    <div className="mb-2 flex flex-wrap items-center gap-2 text-[11px]" data-testid="chart-legend">
      {series.error ? (
        <span className="text-term-red">Indicator lines unavailable: {series.error.status == null ? 'API offline' : series.error.message}</span>
      ) : !series.data ? (
        <span className="text-term-dim">Loading indicator lines…</span>
      ) : !s ? (
        <span className="text-term-amber">Indicator lines unavailable: {series.data.errors.join('; ') || 'no series returned'}</span>
      ) : overlays.map((o) => {
        const v = last?.[o.key] as SeriesValue | undefined
        const off = hidden.includes(o.key)
        return (
          <button key={o.key} type="button" aria-pressed={!off} onClick={() => toggle(o.key)}
                  title={off ? `Show ${o.label}` : `Hide ${o.label}`}
                  className={`num flex items-center gap-1.5 rounded-sm border px-2 py-0.5 ${off ? 'border-term-line text-term-dim opacity-60' : 'border-term-line text-term-text hover:border-term-amber'}`}>
            <span className="inline-block h-0.5 w-4" style={{ background: o.color }} />
            <span>{o.label}</span>
            <span className={v?.status === 'valid' ? '' : 'text-term-amber'}>
              {v?.status === 'valid' ? fmt(v.value) : (v?.status ?? '—').replace(/_/g, ' ')}
            </span>
            <span className="text-term-dim">{s.valid_points[o.key] ?? 0}/{s.points_total} valid</span>
          </button>
        )
      })}
      {series.data && series.data.label !== candleLabel && (
        <span className="text-term-red">label mismatch: candles {candleLabel}, series {series.data.label}</span>
      )}
    </div>
  )
}

function SeriesStatus({ series }: { series: SeriesState }) {
  if (series.error) return <ApiError error={series.error} onRetry={series.reload} />
  if (!series.data) return <Loading what="indicator series" />
  const res = series.data.data?.results?.[0]
  const s = res?.series
  if (!s) return <Unavailable title="No series">{series.data.errors.join('; ') || 'The engine returned no series.'}</Unavailable>
  const last = s.points[s.points.length - 1]
  return (
    <div data-testid="series-status">
      <KeyValues rows={[
        ['Session', `${s.session} · ${s.interval_minutes} min · as of ${s.as_of.replace('T', ' ')} IST`],
        ['Points', `${s.points_total} intervals · ${s.points_missing_bar} without a bar`],
        ['Warm-up', `${s.warmup_bars_before_session} bars from earlier sessions (window ${res!.window.status})`],
        ['Excluded', `${s.excluded_incomplete_or_future} forming or future bar(s)`],
      ]} />
      {s.points_total === 0 ? (
        <p className="mt-2 text-[11px] text-term-dim">No interval of this session is complete yet.</p>
      ) : (
        <table className="num mt-2 w-full text-xs">
          <thead>
            <tr className="text-left text-[10px] uppercase tracking-wider text-term-dim">
              <th className="py-1 font-normal">line</th><th className="font-normal">valid points</th><th className="font-normal">latest point</th>
            </tr>
          </thead>
          <tbody>
            {s.indicator_names.map((n) => {
              const v = last?.[n] as SeriesValue | undefined
              return (
                <tr key={n} className="border-t border-term-line/50 align-top">
                  <td className="py-1 pr-2">{pretty(n)}</td>
                  <td className="pr-2">{s.valid_points[n] ?? 0} / {s.points_total}</td>
                  <td className={v?.status === 'valid' ? 'text-term-green' : 'text-term-amber'}>
                    {v?.status === 'valid' ? `${fmt(v.value)} at ${fmtTime(last.time)}` : `${v?.status ?? '—'}${v?.detail ? `: ${v.detail}` : ''}`}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
      <p className="mt-2 text-[10px] leading-relaxed text-term-dim">
        Each point is the engine's value as of that bar's close, with the same warm-up and gap rules as the latest values.
        A line breaks wherever a bar is missing or a value is not valid (warm-up, gaps, invalid data); nothing is interpolated.
      </p>
      <EnvelopeNotes env={series.data} hide={HIDE} />
    </div>
  )
}

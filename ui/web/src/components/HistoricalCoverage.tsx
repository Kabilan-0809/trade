import type { ApiState, Envelope } from '../lib/api'
import { fmt } from '../lib/api'
import { ApiError, DataBadge, Loading, Panel, Unavailable } from './ui'

interface IntervalRow {
  earliest: string | null; latest: string | null; periods_with_data: string[]
  expected: number; received: number; missing: number; completeness_pct: number | null
  zero_volume: number; duplicates: number; invalid_ohlc: number
}
interface StockRow {
  symbol: string; category: string; series: string; has_derivatives: boolean; first_daily_bar: string | null
  daily: { earliest: string | null; latest: string | null; sessions: number; missing: number; unexplained_gaps: number }
  intraday: Record<string, IntervalRow>
  corporate_actions: { type: string; ex_date: string; verdict: string }[]
  validation_failures: string[]; api_errors: number; last_successful_request: string | null
}
export interface Coverage {
  report?: null; note?: string
  label?: string; started_at?: string; finished_at?: string; report_file?: string
  requests?: { candle_requests: number; ok: number; errors: number; seconds: number; error_codes: Record<string, number> }
  adjustment_summary?: { by_event_type: Record<string, Record<string, number>>; raw_values_equal: number; raw_values_compared: number }
  session_reference?: { source: string; daily_sessions: number; first: string | null; last: string | null }
  stocks?: StockRow[]
}

const day = (iso: string | null | undefined) => (iso ? iso.slice(0, 10) : '—')
const VERDICT_CLS: Record<string, string> = {
  unadjusted: 'text-term-amber', adjusted: 'text-term-green', 'no data': 'text-term-dim',
}

function Completeness({ r }: { r: IntervalRow | undefined }) {
  if (!r) return <span className="text-term-dim">not tested</span>
  const pct = r.completeness_pct
  const cls = pct === null ? 'text-term-dim' : pct >= 99.9 ? 'text-term-green' : pct >= 99 ? 'text-term-amber' : 'text-term-red'
  return (
    <span className="num" title={`earliest ${r.earliest ?? '—'} · periods ${r.periods_with_data.join(', ') || 'none'}`}>
      <span className={cls}>{pct === null ? 'n/a' : `${fmt(pct, 2)}%`}</span>
      <span className="text-term-dim"> {r.received}/{r.expected}</span>
    </span>
  )
}

/** System Health: the Upstox V3 historical-data pilot (Stage 1.4). Shows the saved Python report only. */
export function HistoricalCoveragePanel({ q }: { q: ApiState<Envelope<Coverage>> }) {
  const c = q.data?.data
  return (
    <Panel title="Historical data coverage · Upstox V3 pilot" className="col-span-12"
           right={q.data && <span className="flex items-center gap-2"><span className="rounded border border-term-amber px-1.5 text-[10px] text-term-amber" data-testid="pilot-badge">PILOT · NOT NIFTY 500 READINESS</span><DataBadge label="SYSTEM" /></span>}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="qualification report" />
        : !c || c.report === null || !c.stocks ? <Unavailable title="No pilot report">No Upstox V3 qualification report has been saved yet ({c?.note ?? 'not reported'}). Nothing is shown until the engine has one.</Unavailable> : (
        <div data-testid="historical-coverage">
          <p className="mb-2 text-[11px] text-term-dim">
            {c.label}. {c.stocks.length} symbols tested from the current Nifty 500. Source: Upstox API V3 historical candles; raw candles were analysed and not stored.
            Completeness = received / expected candles on sessions after the stock's first daily bar; sessions from {c.session_reference?.source ?? 'not reported'}.
          </p>
          <dl className="mb-3 grid grid-cols-[minmax(150px,auto)_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-term-dim">Last download</dt><dd className="num">{c.started_at?.replace('T', ' ')} → {c.finished_at?.replace('T', ' ')}</dd>
            <dt className="text-term-dim">Requests</dt><dd className="num">{c.requests ? `${c.requests.ok} ok · ${c.requests.errors} failed of ${c.requests.candle_requests} (${c.requests.seconds} s)` : '—'}{c.requests && Object.keys(c.requests.error_codes).length > 0 && <span className="text-term-dim"> · codes {Object.entries(c.requests.error_codes).map(([k, n]) => `${k}×${n}`).join(', ')}</span>}</dd>
            <dt className="text-term-dim">Corporate actions</dt>
            <dd data-testid="adjustment-summary">
              {c.adjustment_summary ? Object.entries(c.adjustment_summary.by_event_type).map(([t, v]) => (
                <span key={t} className="mr-3">{t}: {Object.entries(v).map(([verdict, n]) => <span key={verdict} className={VERDICT_CLS[verdict] ?? ''}>{verdict} ×{n} </span>)}</span>
              )) : '—'}
              {c.adjustment_summary && <span className="text-term-dim">· raw NSE values equal {c.adjustment_summary.raw_values_equal} of {c.adjustment_summary.raw_values_compared}</span>}
            </dd>
            <dt className="text-term-dim">Report</dt><dd className="num">{c.report_file}</dd>
          </dl>
          <div className="overflow-x-auto">
            <table className="w-full text-xs" data-testid="coverage-table">
              <thead><tr className="text-left text-[10px] uppercase tracking-wider text-term-dim">
                <th className="py-1 pr-2">Symbol</th><th className="pr-2">Selection</th><th className="pr-2">F&amp;O</th>
                <th className="pr-2">Daily (first · last · sessions · missing)</th>
                <th className="pr-2">1 min</th><th className="pr-2">5 min</th><th className="pr-2">15 min</th>
                <th className="pr-2">Corporate actions</th><th className="pr-2">Validation failures</th><th>Last success</th>
              </tr></thead>
              <tbody>
                {c.stocks.map((s) => (
                  <tr key={s.symbol} className="border-t border-term-line align-top" data-testid={`coverage-${s.symbol}`}>
                    <td className="py-1 pr-2 font-semibold">{s.symbol}{s.series !== 'EQ' && <span className="ml-1 text-term-amber">{s.series}</span>}</td>
                    <td className="pr-2 text-term-dim">{s.category}</td>
                    <td className="pr-2">{s.has_derivatives ? 'yes' : 'no'}</td>
                    <td className="pr-2 num">{day(s.daily.earliest)} · {day(s.daily.latest)} · {s.daily.sessions} · <span className={s.daily.missing ? 'text-term-red' : ''}>{s.daily.missing}</span></td>
                    <td className="pr-2"><Completeness r={s.intraday['1']} /></td>
                    <td className="pr-2"><Completeness r={s.intraday['5']} /></td>
                    <td className="pr-2"><Completeness r={s.intraday['15']} /></td>
                    <td className="pr-2">{s.corporate_actions.length === 0 ? <span className="text-term-dim">none tested</span> : s.corporate_actions.map((a) => (
                      <div key={a.type + a.ex_date}>{a.type} {a.ex_date}: <span className={VERDICT_CLS[a.verdict] ?? 'text-term-dim'}>{a.verdict}</span></div>
                    ))}</td>
                    <td className="pr-2">{s.validation_failures.length === 0 && s.api_errors === 0 ? <span className="text-term-green">none</span> : (
                      <ul className="text-term-amber">{s.api_errors > 0 && <li>{s.api_errors} API error(s)</li>}{s.validation_failures.map((f) => <li key={f}>{f}</li>)}</ul>
                    )}</td>
                    <td className="num text-term-dim">{s.last_successful_request?.replace('T', ' ').slice(0, 19) ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Panel>
  )
}

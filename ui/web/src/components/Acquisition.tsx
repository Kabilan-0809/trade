import type { ApiState, Envelope } from '../lib/api'
import { ApiError, DataBadge, Loading, Panel, Unavailable } from './ui'

export interface AcqInstrument {
  symbol: string; kind: string; instrument_key: string; isin: string | null; state: string
  first_daily_bar: string | null; listed_before_start: boolean | null; identity_valid_from: string | null
  first_session: string | null; last_session: string | null
  months_planned: number | null; months_validated: number; months_failed: number; months_validation_failed: number
  completed_ranges: string[][]; pending_ranges: string[][]
  sessions: number; candles_received: number; candles_expected: number; missing_minutes: number; missing_sessions: number
  closing_window_sessions: number; basis_dates: string[]; eligibility: Record<string, number>; backtest_eligible_sessions: number
}
export interface Acquisition {
  dataset?: null; note?: string
  dataset_version?: string; created_at?: string; dataset_root?: string; versions?: string[]
  price_basis?: string; volume_basis?: string; requested_range?: { from: string; to: string; note: string }
  universe_basis?: string; survivorship?: string; corporate_action_status?: string
  totals?: Record<string, number>; requests?: number; run_count?: number; download_hours?: number
  runs?: { started_at: string; last_record_at: string; state: string; requests: number; seconds: number; stopped: string | null; units: Record<string, number> }[]
  failed_requests?: { symbol: string; month: string; at: string; code: string | null; error: string }[]; failed_request_count?: number
  exceptions?: { symbol: string; type: string; detail: string; date?: string; month?: string }[]; exception_count?: number
  storage_gb?: number | null; definitions?: Record<string, string>; instruments?: AcqInstrument[]
  volume_basis_file?: string | null
}
export interface MisShow {
  mis_file?: { available: boolean; fresh: boolean; freshness: string; fetched_at?: string; last_modified_ist?: string | null; rows?: number; problem?: string | null; session_date: string }
  states?: Record<string, number>; members?: number; not_in_file?: string[]; interpretation?: string
  suspended?: { members_suspended_by_exchange_token: { symbol: string }[] | null; problem: string | null; file: { fetched_at: string } | null }
}

const t = (iso: string | null | undefined) => (iso ? iso.replace('T', ' ').slice(0, 16) : '—')
const ranges = (r: string[][]) => (r.length ? r.map(([a, b]) => (a === b ? a : `${a}…${b}`)).join(', ') : '—')
const STATE_CLS: Record<string, string> = {
  complete: 'text-term-green', in_progress: 'text-term-amber', pending: 'text-term-dim',
  probe_failed: 'text-term-red', no_data_in_range: 'text-term-dim',
}
const n = (v: number | undefined | null) => (v === undefined || v === null ? '—' : v.toLocaleString('en-IN'))

/** System Health: Stage 1.5 historical acquisition. Every value comes from `acquire status` (Python). */
export function AcquisitionPanel({ q }: { q: ApiState<Envelope<Acquisition>> }) {
  const a = q.data?.data
  const tot = a?.totals ?? {}
  return (
    <Panel title="Historical data acquisition · canonical 1-minute dataset" className="col-span-12"
           right={q.data && <span className="flex items-center gap-2"><span className="rounded border border-term-amber px-1.5 text-[10px] text-term-amber" data-testid="survivorship-badge">CURRENT CONSTITUENTS · SURVIVORSHIP BIAS</span><DataBadge label="SYSTEM" /></span>}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="acquisition status" />
        : !a || a.dataset === null || !a.instruments ? <Unavailable title="No dataset version">No historical dataset version exists yet ({a?.note ?? 'not reported'}).</Unavailable> : (
        <div data-testid="acquisition">
          <dl className="mb-3 grid grid-cols-[minmax(170px,auto)_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-term-dim">Dataset version</dt><dd className="num" data-testid="dataset-version">{a.dataset_version} <span className="text-term-dim">created {t(a.created_at)} · {a.dataset_root}</span></dd>
            <dt className="text-term-dim">Price basis</dt><dd className="num" data-testid="price-basis">{a.price_basis}</dd>
            <dt className="text-term-dim">Volume basis</dt><dd className="num">{a.volume_basis} <span className="text-term-dim">({a.volume_basis_file ?? 'no evidence file'})</span></dd>
            <dt className="text-term-dim">Corporate actions</dt><dd className="text-term-amber">{a.corporate_action_status}</dd>
            <dt className="text-term-dim">Universe</dt><dd>{a.universe_basis} <span className="text-term-dim">· {a.survivorship}</span></dd>
            <dt className="text-term-dim">Requested range</dt><dd className="num">{a.requested_range?.from} → {a.requested_range?.to} <span className="text-term-dim">({a.requested_range?.note})</span></dd>
            <dt className="text-term-dim">Progress</dt>
            <dd className="num" data-testid="acq-progress">
              {n(tot.state_complete)} complete · {n(tot.state_in_progress)} in progress · {n(tot.state_pending)} pending
              {tot.state_probe_failed ? <span className="text-term-red"> · {n(tot.state_probe_failed)} probe failed</span> : null}
              {tot.state_no_data_in_range ? <span> · {n(tot.state_no_data_in_range)} no data in range</span> : null}
              <span className="text-term-dim"> of {n(tot.instruments)} instruments</span>
            </dd>
            <dt className="text-term-dim">Requests</dt><dd className="num">{n(a.requests)} in {a.run_count} run(s), {a.download_hours} h downloading{(a.failed_request_count ?? 0) > 0 && <span className="text-term-red"> · {a.failed_request_count} failed</span>}</dd>
            <dt className="text-term-dim">Storage consumed</dt><dd className="num" data-testid="acq-storage">{a.storage_gb ?? '—'} GB</dd>
            <dt className="text-term-dim">Downloaded vs validated</dt>
            <dd className="num" data-testid="acq-validation">
              units downloaded {n(tot.units_downloaded)} · <span className="text-term-green">validated {n(tot.units_validated)}</span>
              {(tot.units_validation_failed ?? 0) > 0 && <span className="text-term-red"> · validation failed {n(tot.units_validation_failed)}</span>}
            </dd>
            <dt className="text-term-dim">Sessions</dt>
            <dd className="num" data-testid="acq-eligible">
              downloaded {n(tot.sessions_downloaded)} · <span className="text-term-green">backtest-eligible {n(tot.sessions_backtest_eligible)}</span>
              <span className="text-term-dim"> · closing-window flagged {n(tot.sessions_closing_window)} · candles {n(tot.candles_received)} of {n(tot.candles_expected)} expected · missing minutes {n(tot.missing_minutes)}</span>
            </dd>
          </dl>
          {a.definitions && (
            <p className="mb-2 text-[11px] text-term-dim" data-testid="acq-definitions">
              Downloaded: {a.definitions.downloaded}. Validated: {a.definitions.validated}. Backtest-eligible: {a.definitions.backtest_eligible_session}.
            </p>
          )}
          {(a.failed_requests?.length ?? 0) > 0 && (
            <div className="mb-2 text-xs" data-testid="acq-failed">
              <div className="text-[10px] uppercase tracking-wider text-term-dim">Failed requests (latest)</div>
              {a.failed_requests!.slice(-10).map((f, i) => <div key={i} className="text-term-red">{f.symbol} {f.month} {t(f.at)} {f.code ?? ''} {f.error}</div>)}
            </div>
          )}
          <details className="mb-2 text-xs" data-testid="acq-exceptions">
            <summary className="cursor-pointer text-term-amber">Data-quality exceptions: {a.exception_count}</summary>
            {(a.exceptions ?? []).slice(0, 200).map((e, i) => (
              <div key={i}><span className="font-semibold">{e.symbol}</span> <span className="text-term-amber">{e.type}</span> {e.date ?? e.month ?? ''} <span className="text-term-dim">{e.detail}</span></div>
            ))}
          </details>
          <div className="max-h-[420px] overflow-auto">
            <table className="w-full text-xs" data-testid="acq-table">
              <thead className="sticky top-0 bg-term-panel"><tr className="text-left text-[10px] uppercase tracking-wider text-term-dim">
                <th className="py-1 pr-2">Symbol</th><th className="pr-2">State</th><th className="pr-2">First daily bar</th>
                <th className="pr-2">Coverage (first · last session)</th><th className="pr-2">Completed months</th><th className="pr-2">Pending months</th>
                <th className="pr-2">Sessions</th><th className="pr-2">Eligible</th><th className="pr-2">Candles</th><th className="pr-2">Missing min</th><th>Closing window</th>
              </tr></thead>
              <tbody>
                {a.instruments.map((s) => (
                  <tr key={s.instrument_key} className="border-t border-term-line align-top" data-testid={`acq-${s.symbol}`}>
                    <td className="py-1 pr-2 font-semibold">{s.symbol}{s.kind === 'index' && <span className="ml-1 text-term-dim">index</span>}{s.identity_valid_from && <span className="ml-1 text-term-amber" title="identity valid from">id≥{s.identity_valid_from}</span>}</td>
                    <td className={`pr-2 ${STATE_CLS[s.state] ?? ''}`}>{s.state.replace(/_/g, ' ')}</td>
                    <td className="num pr-2">{s.first_daily_bar ?? '—'}</td>
                    <td className="num pr-2">{s.first_session ?? '—'} · {s.last_session ?? '—'}</td>
                    <td className="num pr-2">{ranges(s.completed_ranges)}</td>
                    <td className="num pr-2 text-term-dim">{ranges(s.pending_ranges)}{s.months_failed > 0 && <span className="text-term-red"> ({s.months_failed} failed)</span>}</td>
                    <td className="num pr-2">{n(s.sessions)}</td>
                    <td className="num pr-2 text-term-green">{n(s.backtest_eligible_sessions)}</td>
                    <td className="num pr-2">{n(s.candles_received)}<span className="text-term-dim">/{n(s.candles_expected)}</span></td>
                    <td className="num pr-2">{n(s.missing_minutes)}</td>
                    <td className="num">{n(s.closing_window_sessions)}</td>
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

/** System Health: Upstox MIS file freshness (current day only). From `mis show`. */
export function MisFilePanel({ q }: { q: ApiState<Envelope<MisShow>> }) {
  const m = q.data?.data
  const f = m?.mis_file
  return (
    <Panel title="Upstox MIS instruments file" className="col-span-12 lg:col-span-6" right={q.data && <DataBadge label="SYSTEM" />}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="MIS file" />
        : !f ? <Unavailable title="MIS file">Not reported.</Unavailable> : (
        <dl className="grid grid-cols-[minmax(130px,auto)_1fr] gap-x-3 gap-y-1 text-xs" data-testid="mis-file">
          <dt className="text-term-dim">Freshness</dt>
          <dd data-testid="mis-fresh" className={f.fresh ? 'text-term-green' : 'text-term-red'}>{!f.available ? 'UNAVAILABLE' : f.fresh ? 'FRESH' : 'STALE'} <span className="text-term-dim">· {f.freshness}{f.problem ? ` · ${f.problem}` : ''}</span></dd>
          <dt className="text-term-dim">Published / fetched</dt><dd className="num">{t(f.last_modified_ist)} / {t(f.fetched_at)}</dd>
          <dt className="text-term-dim">MIS states</dt><dd className="num">{m?.states ? Object.entries(m.states).map(([k, v]) => `${k} ${v}`).join(' · ') : '—'} <span className="text-term-dim">of {m?.members} members</span></dd>
          <dt className="text-term-dim">Not in file</dt><dd>{m?.not_in_file?.join(', ') || '—'}</dd>
          <dt className="text-term-dim">Suspended (token)</dt><dd>{m?.suspended?.members_suspended_by_exchange_token === null ? <span className="text-term-dim">{m?.suspended?.problem}</span> : (m?.suspended?.members_suspended_by_exchange_token?.map((x) => x.symbol).join(', ') || 'none')}</dd>
          <dt className="text-term-dim">Meaning</dt><dd className="text-term-dim">{m?.interpretation}</dd>
        </dl>
      )}
    </Panel>
  )
}

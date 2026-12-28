import { useApi, type Envelope, type MarketDataStatus } from '../lib/api'
import { MD_STATE } from '../components/Layout'
import { ApiError, DataBadge, Dot, EnvelopeNotes, KeyValues, Loading, PageHeader, Panel, Unavailable } from '../components/ui'
import { HistoricalCoveragePanel, type Coverage } from '../components/HistoricalCoverage'
import { AcquisitionPanel, MisFilePanel, type Acquisition, type MisShow } from '../components/Acquisition'
import { ControlsPanel, HistoricalDataPanel, ReadinessSummary, SeriesCorporatePanel, type Readiness } from '../components/Readiness'

interface Status {
  version: string; mode: string; kill_switch: boolean; capabilities: string[]; broker: unknown
  clock: { calendar_status: string; day_status: string }
  market_data: { provider: string; token_present: boolean; instrument_file: boolean }
}
interface HistoryCache {
  manifest: null | { kind?: string; provenance?: { provider: string; declarations: Record<string, unknown>; recorded_at: string; adopted: null | Record<string, unknown> } }
  files: string[]; unavailable?: string
}
interface Tests { unavailable?: string; ran_at?: string; tests_run?: number; failures?: number; errors?: number; skipped?: number; ok?: boolean; duration_seconds?: number; code_version?: string; failing?: string[] }
interface Source { id: string; operator: string; automated_retrieval: string; detail: string }
interface Perms { present: boolean; records: { permission_id: string; state: string; licensor: string }[]; invalid: string[] }
interface Universe { count: number; age: { status: string; age_days: number }; fetched_at: string }
const STATE_HELP: Record<MarketDataStatus['state'], string> = {
  healthy: 'The provider answered a health check within the freshness limit.',
  stale: 'The last health check is older than the freshness limit; current health is not known.',
  degraded: 'The current health check failed or reported a problem. Treat live data as unavailable.',
  unverified: 'No live verification is recorded for this provider; live data is unverified.',
}
const HIDE = [/holiday calendar for 2026/, /settings\.json not found/, /scanner\.json not found/]

export default function SystemHealth() {
  const api = useApi<{ ok: boolean; api_version: string; read_only: boolean }>('/api/health', 30_000)
  const st = useApi<Envelope<Status>>('/api/system/status', 30_000)
  const md = useApi<MarketDataStatus>('/api/system/market-data', 60_000)
  const hc = useApi<HistoryCache>('/api/system/history-cache')
  const ts = useApi<Tests>('/api/system/tests')
  const src = useApi<Envelope<{ universe_sources: Source[] }>>('/api/system/sources')
  const pm = useApi<Envelope<Perms>>('/api/system/permissions')
  const un = useApi<Envelope<Universe>>('/api/system/universe')
  const rd = useApi<Envelope<Readiness>>('/api/system/readiness')
  const hcov = useApi<Envelope<Coverage>>('/api/system/historical-coverage')
  const acq = useApi<Envelope<Acquisition>>('/api/system/acquisition', 60_000)
  const misq = useApi<Envelope<MisShow>>('/api/system/mis')
  const s = st.data?.data
  const m = md.data
  const v = m?.historical_verification
  const prov = hc.data?.manifest?.provenance
  const adopted = prov?.adopted as Record<string, unknown> | null | undefined

  return (
    <div>
      <PageHeader title="System Health" subtitle="Actual state reported by the Python engine and the read-only API." />
      <div className="grid grid-cols-12 gap-3">
        <Panel title="Upstox market data · current health check" className="col-span-12 lg:col-span-6"
               right={md.data && !md.error && <DataBadge label={md.data.label} />}>
          {md.error ? <ApiError error={md.error} onRetry={md.reload} /> : !m ? <Loading what="health check" /> : (
            <>
              <div className="mb-2 flex flex-wrap items-center gap-2 text-sm" data-testid="md-current">
                <Dot state={MD_STATE[m.state].dot} />
                <span className={MD_STATE[m.state].cls}>{MD_STATE[m.state].text}</span>
                <span className="text-xs text-term-dim">
                  check {m.current_check.status.replace('_', ' ')} · provider {m.provider ?? '—'}
                </span>
              </div>
              <p className="mb-2 text-[11px] text-term-dim">{STATE_HELP[m.state]}</p>
              {m.current_check.checks.length > 0 && (
                <table className="w-full text-xs">
                  <tbody>
                    {m.current_check.checks.map((c) => (
                      <tr key={c.check} className="border-b border-term-line/50 align-top">
                        <td className="py-1 pr-2"><Dot state={c.ok ? (c.detail.startsWith('skipped') ? 'warn' : 'ok') : 'bad'} /></td>
                        <td className="num whitespace-nowrap pr-3 text-term-dim">{c.check}</td>
                        <td className="break-words">{c.detail}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <KeyValues rows={[
                ['Checked at', m.current_check.checked_at ? `${m.current_check.checked_at.replace('T', ' ').slice(0, 19)} IST` : '—'],
                ['Check age', m.current_check.age_seconds != null ? `${m.current_check.age_seconds} s (stale after ${m.current_check.max_age_seconds} s)` : 'unknown'],
                ['Last successful check', m.last_successful_check_at ? m.last_successful_check_at.replace('T', ' ').slice(0, 19) : 'none since the API started'],
                ['Token', m.token_present ? `present (value never shown) · ${m.current_check.token_type ?? 'type unknown'} · expires ${m.current_check.token_expiry?.replace('T', ' ').slice(0, 16) ?? '—'}` : 'not set'],
              ]} />
              <EnvelopeNotes env={{ warnings: m.current_check.warnings, errors: m.current_check.errors }} hide={HIDE} />
            </>
          )}
        </Panel>

        <Panel title="Live verification · historical record" className="col-span-12 lg:col-span-6" right={<DataBadge label="SYSTEM" />}>
          {md.error ? <ApiError error={md.error} onRetry={md.reload} /> : !m ? <Loading /> : !v ? (
            <Unavailable title="Unverified">
              No live verification is recorded for provider {m.provider ?? '—'} (SYSTEM_CAPABILITIES 9.2). Live data from it is unverified.
            </Unavailable>
          ) : (
            <>
              <KeyValues rows={[
                ['Result', <span className="text-term-green">{v.result}</span>],
                ['When', `${v.started_at.replace('T', ' ').slice(0, 16)} – ${v.completed_at.slice(11, 16)} IST`],
                ['Scope', <span className="font-sans">{v.scope}</span>],
                ['Not covered', v.not_covered.join(', ')],
                ['Evidence', v.evidence],
              ]} />
              <p className="mt-2 text-[11px] text-term-amber">
                Past evidence only. It shows the read path worked when it was tested; it does not mean the provider
                is healthy now (see the current health check) and it does not unblock live scanning.
              </p>
            </>
          )}
        </Panel>

        <Panel title="Engine" className="col-span-12 lg:col-span-6" right={<DataBadge label="SYSTEM" />}>
          {st.error ? <ApiError error={st.error} onRetry={st.reload} /> : !s ? <Loading /> : (
            <KeyValues rows={[
              ['Version', s.version],
              ['Mode', <span className="text-term-amber">{s.mode}</span>],
              ['Kill switch', s.kill_switch ? <span className="text-term-red">ON</span> : 'off'],
              ['Broker (orders)', s.broker == null ? 'none: no order capability exists' : String(s.broker)],
              ['Token present', s.market_data.token_present ? 'yes (value never shown)' : 'no'],
              ['Instrument file', s.market_data.instrument_file ? 'present' : 'missing'],
              ['Calendar', `${s.clock.calendar_status} · today ${s.clock.day_status}`],
              ['Commands', s.capabilities.join(', ')],
              ['UI API', api.data ? `v${api.data.api_version} · read-only` : api.error ? 'offline' : '…'],
            ]} />
          )}
        </Panel>

        <Panel title="Data freshness" className="col-span-12 lg:col-span-6" right={<DataBadge label="SYSTEM" />}>
          {un.error ? <ApiError error={un.error} onRetry={un.reload} /> : !un.data ? <Loading /> : (
            <KeyValues rows={[
              ['Universe', un.data.ok ? `${un.data.data.count} members · ${un.data.data.age.status} (${un.data.data.age.age_days} d)` : un.data.errors.join('; ')],
              ['Universe snapshot', un.data.data?.fetched_at?.replace('T', ' ').slice(0, 16) ?? '—'],
              ['Quotes', 'checked per request (Index panel, Stock Analysis)'],
            ]} />
          )}
        </Panel>

        <Panel title="History cache" className="col-span-12 lg:col-span-6" right={<DataBadge label="SYSTEM" />}>
          {hc.error ? <ApiError error={hc.error} onRetry={hc.reload} /> : !hc.data ? <Loading /> : hc.data.unavailable ? (
            <Unavailable>{hc.data.unavailable}</Unavailable>
          ) : (
            <KeyValues rows={[
              ['Kind', hc.data.manifest?.kind ?? '—'],
              ['Provider', prov?.provider ?? '—'],
              ['Declarations', prov ? JSON.stringify(prov.declarations) : '—'],
              ['Provenance recorded', prov?.recorded_at?.replace('T', ' ') ?? '—'],
              ['Adopted', adopted ? `${adopted.instruments} instrument(s), ${adopted.sessions} sessions` : 'no'],
              ['Files', hc.data.files.join(', ') || 'none'],
            ]} />
          )}
        </Panel>

        <Panel title="Offline test suite" className="col-span-12 lg:col-span-6" right={<DataBadge label="SYSTEM" />}>
          {ts.error ? <ApiError error={ts.error} onRetry={ts.reload} /> : !ts.data ? <Loading /> : ts.data.unavailable ? (
            <Unavailable title="No recorded run">{ts.data.unavailable}</Unavailable>
          ) : (
            <>
              <div className="mb-2 flex items-center gap-2 text-sm">
                <Dot state={ts.data.ok ? 'ok' : 'bad'} />
                <span className={ts.data.ok ? 'text-term-green' : 'text-term-red'}>
                  {ts.data.ok ? 'All passing' : 'Failing'}: {ts.data.tests_run} tests
                </span>
              </div>
              <KeyValues rows={[
                ['Last run', ts.data.ran_at?.replace('T', ' ')],
                ['Failures / errors', `${ts.data.failures} / ${ts.data.errors}`],
                ['Skipped', String(ts.data.skipped)],
                ['Duration', `${ts.data.duration_seconds} s`],
                ['Code version', ts.data.code_version],
              ]} />
              {!!ts.data.failing?.length && <ul className="mt-2 text-[11px] text-term-red">{ts.data.failing.map((f) => <li key={f}>{f}</li>)}</ul>}
            </>
          )}
        </Panel>

        <ReadinessSummary q={rd} />
        <SeriesCorporatePanel q={rd} />
        <ControlsPanel q={rd} title="Cash-equity eligibility controls" filter={(c) => c.area === 'eligibility'} />
        <HistoricalDataPanel q={rd} />
        <AcquisitionPanel q={acq} />
        <MisFilePanel q={misq} />
        <HistoricalCoveragePanel q={hcov} />
        <ControlsPanel q={rd} title="Backtesting prerequisites" filter={(c) => c.area === 'backtest'} />

        <Panel title="Data sources & permissions" className="col-span-12 lg:col-span-6" right={<DataBadge label="SYSTEM" />}>
          {src.error ? <ApiError error={src.error} onRetry={src.reload} /> : !src.data ? <Loading /> : (
            <>
              <table className="w-full text-xs">
                <tbody>
                  {src.data.data.universe_sources.map((x) => (
                    <tr key={x.id} className="border-b border-term-line/50 align-top">
                      <td className="py-1 pr-2"><Dot state={x.automated_retrieval === 'permitted' ? 'ok' : 'warn'} /></td>
                      <td className="num pr-3">{x.id}</td>
                      <td className="pr-3 text-term-dim">{x.operator}</td>
                      <td className={x.automated_retrieval === 'permitted' ? 'text-term-green' : 'text-term-amber'}>{x.automated_retrieval}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="mt-2 text-[11px] text-term-dim">
                Permission registry: {pm.data ? (pm.data.data.present ? `${pm.data.data.records.length} valid record(s), ${pm.data.data.invalid.length} invalid` : 'not present (nothing permitted)') : '…'}
              </div>
              <div className="mt-1 text-[11px] text-term-dim">NSE MCP: researched only, not connected to the engine (SYSTEM_CAPABILITIES 5.6).</div>
            </>
          )}
        </Panel>
      </div>
    </div>
  )
}

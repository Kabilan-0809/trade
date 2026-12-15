import { useApi, type Envelope } from '../lib/api'
import { ApiError, DataBadge, KeyValues, Loading, PageHeader, Panel, Unavailable } from '../components/ui'
import { PortfolioView, RiskLimitsView, type PortfolioDoc, type RiskDoc } from '../components/PortfolioRisk'
import { SimulatorRunsView, SimulatorStatePanel, type SimDoc } from '../components/Simulator'
import { BacktestLabView, type BacktestDoc, type ExperimentsDoc } from '../components/Backtest'
import { ControlsPanel, ReadinessSummary, RestrictionSourcesPanel, type Readiness } from '../components/Readiness'

const RESTRICTIONS = new Set(['surveillance_asm_gsm', 'short_selling', 'mis_availability', 'circuit_live_fixed_band',
                              'circuit_live_dynamic', 'series_current', 'corporate_actions'])

interface Status { mode: string; kill_switch: boolean; capabilities: string[]; version: string; broker: unknown }

export function BacktestingLab() {
  const q = useApi<Envelope<BacktestDoc>>('/api/backtest/runs', 60_000)
  const x = useApi<Envelope<ExperimentsDoc>>('/api/backtest/experiments')
  return (
    <div>
      <PageHeader title="Backtesting Lab"
                  subtitle="Saved backtest runs and studies. Read-only; SYNTHETIC data only until the historical dataset passes the readiness gate." />
      <div className="mb-3 rounded-sm border border-term-amber/60 bg-term-amber/10 px-2 py-1 text-[11px] text-term-amber" role="note">
        Historical replay is refused until the acquisition is complete and the dataset passes the readiness gate. No result
        here is evidence that any strategy is profitable: that needs historical backtest and paper evidence with Indian costs and slippage.
      </div>
      <BacktestLabView q={q} x={x} />
    </div>
  )
}

export function Portfolio() {
  const q = useApi<Envelope<PortfolioDoc>>('/api/portfolio/books', 30_000)
  const sq = useApi<Envelope<SimDoc>>('/api/simulator/runs', 30_000)
  return (
    <div className="space-y-4">
      <PageHeader title="Portfolio" subtitle="Virtual historical / paper / SYNTHETIC books and simulator runs. Read-only; no broker account, no orders." />
      <section aria-label="Simulator runs"><SimulatorRunsView q={sq} /></section>
      <section aria-label="Books"><PortfolioView q={q} /></section>
    </div>
  )
}

export function RiskControl() {
  const st = useApi<Envelope<Status>>('/api/system/status', 30_000)
  const rd = useApi<Envelope<Readiness>>('/api/system/readiness')
  const rl = useApi<Envelope<RiskDoc>>('/api/risk/limits', 30_000)
  const sq = useApi<Envelope<SimDoc>>('/api/simulator/runs', 30_000)
  const s = st.data?.data
  return (
    <div>
      <PageHeader title="Risk Control" subtitle="Read-only view. Nothing here can change a limit, the mode or the kill switch." />
      <div className="grid grid-cols-12 gap-3">
        <Panel title="Safety state" className="col-span-12 lg:col-span-5" right={<DataBadge label="SYSTEM" />}>
          {st.error ? <ApiError error={st.error} onRetry={st.reload} /> : !s ? <Loading /> : (
            <KeyValues rows={[
              ['Mode', <span className="text-term-amber">{s.mode} (live mode is refused by config validation)</span>],
              ['Kill switch', s.kill_switch ? <span className="text-term-red">ON (runtime/KILL present)</span> : 'off (runtime/KILL absent)'],
              ['Order capability', s.broker == null ? 'none exists' : String(s.broker)],
              ['Live scanning', 'blocked (SYSTEM_CAPABILITIES 9.2, 10.7)'],
            ]} />
          )}
        </Panel>
        <Panel title="Risk limits & gate" className="col-span-12 lg:col-span-7" right={rl.data && <DataBadge label={rl.data.label} />}>
          <RiskLimitsView q={rl} />
        </Panel>
        <Panel title="Simulator state" className="col-span-12 lg:col-span-5" right={sq.data && <DataBadge label={sq.data.label} />}>
          <SimulatorStatePanel q={sq} />
        </Panel>
        <ReadinessSummary q={rd} title="Readiness · cash-equity intraday" />
        <RestrictionSourcesPanel q={rd} />
        <ControlsPanel q={rd} title="Trading restrictions (per stock)" className="col-span-12 xl:col-span-7"
                       filter={(c) => RESTRICTIONS.has(c.id)} />
        <ControlsPanel q={rd} title="Risk controls" className="col-span-12 xl:col-span-5" filter={(c) => c.area === 'risk'} />
      </div>
    </div>
  )
}

export function AIControlCentre() {
  const st = useApi<Envelope<Status>>('/api/system/status')
  return (
    <div>
      <PageHeader title="AI Control Centre" subtitle="Claude Code orchestrates; Python computes. No external LLM API is used." />
      <div className="grid grid-cols-12 gap-3">
        <Panel title="Orchestration model" className="col-span-12 lg:col-span-6">
          <ul className="space-y-1 text-xs text-term-dim">
            <li>▸ Claude Code runs in the user's terminal and calls <span className="num text-term-text">python -m nse_trader &lt;command&gt;</span>.</li>
            <li>▸ Every price, indicator, limit and time is computed in Python; Claude only reads the JSON.</li>
            <li>▸ Skills: market-status, market-data, scanner (thin: when to call, how to read, what never to do).</li>
            <li>▸ No LLM API key, no autonomous agent loop, no order placement.</li>
          </ul>
        </Panel>
        <Panel title="Engine commands" className="col-span-12 lg:col-span-6" right={st.data && <DataBadge label="SYSTEM" />}>
          {st.error ? <ApiError error={st.error} onRetry={st.reload} /> : !st.data ? <Loading /> : (
            <div className="num flex flex-wrap gap-1.5 text-[11px]">
              {st.data.data.capabilities.map((c) => <span key={c} className="rounded-sm border border-term-line px-1.5 py-0.5">{c}</span>)}
            </div>
          )}
        </Panel>
        <Panel title="Agent activity" className="col-span-12">
          <Unavailable title="Not implemented">No orchestration heartbeat, tick log or decision journal exists yet.</Unavailable>
        </Panel>
      </div>
    </div>
  )
}

interface SettingsDoc {
  scanner: Record<string, any> | null; scanner_file: string; settings: Record<string, any> | null
  settings_file: string; permissions_registry_present: boolean
}

export function Settings() {
  const q = useApi<SettingsDoc>('/api/settings')
  const d = q.data
  const section = (name: string) => d?.scanner?.[name] as Record<string, unknown> | undefined
  return (
    <div>
      <PageHeader title="Settings" subtitle="Read-only. Configuration is changed in the config files, never from the UI." />
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !d ? <Loading /> : (
        <div className="grid grid-cols-12 gap-3">
          <Panel title={`Engine settings · ${d.settings_file}`} className="col-span-12 lg:col-span-4" right={<DataBadge label="SYSTEM" />}>
            <pre className="num overflow-auto text-[11px] text-term-text">{JSON.stringify(d.settings, null, 2)}</pre>
            <div className="mt-2 text-[11px] text-term-dim">Permission registry: {d.permissions_registry_present ? 'present' : 'not present'}</div>
          </Panel>
          {['eligibility', 'scan', 'quality', 'indicators'].map((name) => (
            <Panel key={name} title={`Scanner ${name} · ${d.scanner_file} v${d.scanner?.version ?? '?'}`} className="col-span-12 md:col-span-6 lg:col-span-4">
              {section(name) ? (
                <KeyValues rows={Object.entries(section(name)!).map(([k, v]) => [k, typeof v === 'object' ? JSON.stringify(v) : String(v)])} />
              ) : <Unavailable>Section missing.</Unavailable>}
            </Panel>
          ))}
        </div>
      )}
    </div>
  )
}

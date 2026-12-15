import { useState } from 'react'
import type { ApiState, Envelope } from '../lib/api'
import { ApiError, DataBadge, Dot, Loading, Panel, StateChip, Unavailable } from './ui'

/** The five audit statuses, exactly as the Python engine names them. */
export type ReadinessStatus =
  | 'implemented_verified' | 'implemented_unverified' | 'missing' | 'blocked_by_permission' | 'not_applicable'

export interface Control {
  id: string; area: string; name: string; status: ReadinessStatus; status_label: string
  critical: boolean; critical_for: string[]; implementation: string; data_source: string
  source_status: string | null; data_timeliness: string; tested_with_real_data: string
  fails_closed: { value: string; detail: string }; remaining: string; evidence: string
  verified_facts: string[]; assumptions: string[]
}
export interface Decision {
  status: string; critical_controls: number; unresolved: number
  unresolved_by_status: Record<string, number>; unresolved_ids: string[]
}
export interface Readiness {
  audit_date: string; scope: string
  overall: { status: string; live_intraday: Decision; backtest: Decision; rule: string }
  status_labels: Record<ReadinessStatus, string>; status_counts: Record<string, number>
  controls: Control[]
  historical_data: {
    verified_on_disk: string[]; documented_not_verified: string[]; assumptions_and_unknowns: string[]
    answers: Record<string, string | boolean>
  }
  probes: {
    coverage: { members: number; with_intraday: number; with_daily: number; without_any: number
      intraday_interval_minutes: number
      per_symbol: { symbol: string; intraday?: Coverage; daily?: Coverage }[] }
    calendar: { years: Record<string, string> }
    series_master?: SeriesMaster
    restriction_sources?: RestrictionSources
  }
  document: string
}
export interface SeriesMaster {
  file: string; nse_eq_rows: number; fetch_record: boolean; fresh_after: string; state: string; effect: string
  freshness: { status: string; fetched_at: string | null; detail: string }
}
interface SourceState { state: string; passes: boolean; detail: string; source: string }
export interface RestrictionSources {
  controls: { control: string; applies_to: string; effect_when_not_verified: string; synthetic_replay: string
              live: SourceState; real_replay: SourceState }[]
  surveillance_rules: { classification: string; restriction: string; effect: Record<string, string>; verified: boolean; source: string }[]
  corporate_actions: { supported_types: string[]; adjustment: string; unresolved: string }
}
interface Coverage { date_range: [string, string] | null; sessions: number; missing_sessions: string[]; by_status: Record<string, number> }

const TONE: Record<ReadinessStatus, { cls: string; dot: 'ok' | 'warn' | 'bad' | 'off' }> = {
  implemented_verified: { cls: 'border-term-green/60 text-term-green', dot: 'ok' },
  implemented_unverified: { cls: 'border-term-amber/60 text-term-amber', dot: 'warn' },
  missing: { cls: 'border-term-red/60 text-term-red', dot: 'bad' },
  blocked_by_permission: { cls: 'border-term-purple/60 text-term-purple', dot: 'bad' },
  not_applicable: { cls: 'border-term-line text-term-dim', dot: 'off' },
}

export function StatusChip({ status, label }: { status: ReadinessStatus; label: string }) {
  const t = TONE[status] ?? TONE.missing
  return (
    <span data-testid="readiness-status" data-status={status}
          className={`num inline-block whitespace-nowrap rounded-sm border px-1.5 py-0.5 text-[10px] font-semibold tracking-wider ${t.cls}`}>
      {label}
    </span>
  )
}

/**
 * READY is shown only when Python says READY *and* reports no unresolved critical
 * control. Anything else (including a malformed answer) is shown as NOT READY.
 */
export function decisionText(d: Decision | undefined): 'READY' | 'NOT READY' {
  return d && d.status === 'READY' && d.unresolved === 0 ? 'READY' : 'NOT READY'
}

function DecisionLine({ name, d }: { name: string; d: Decision }) {
  const text = decisionText(d)
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-term-line/50 py-1.5 text-xs">
      <span className="w-40 text-term-dim">{name}</span>
      <span data-testid={`decision-${name}`} className={`num font-semibold ${text === 'READY' ? 'text-term-green' : 'text-term-red'}`}>{text}</span>
      <span className="num text-term-dim">
        {d.unresolved} of {d.critical_controls} critical controls unresolved
        {Object.entries(d.unresolved_by_status).filter(([, n]) => n > 0).map(([k, n]) => ` · ${n} ${k.toLowerCase()}`).join('')}
      </span>
    </div>
  )
}

export function ReadinessSummary({ q, title = 'Cash-equity readiness audit' }: { q: ApiState<Envelope<Readiness>>; title?: string }) {
  const r = q.data?.data
  return (
    <Panel title={title} className="col-span-12" right={q.data && <DataBadge label="SYSTEM" />}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="readiness audit" /> : !r?.overall ? (
        <Unavailable title="Audit unavailable">
          {q.data.errors?.length ? q.data.errors.join('; ') : 'The engine returned no audit.'} Readiness is unknown, so it is treated as NOT READY.
        </Unavailable>
      ) : (
        <div data-testid="readiness-summary">
          <DecisionLine name="Live intraday" d={r.overall.live_intraday} />
          <DecisionLine name="Backtesting" d={r.overall.backtest} />
          <div className="mt-2 flex flex-wrap gap-1.5">
            {(Object.keys(TONE) as ReadinessStatus[]).map((s) => (
              <span key={s} className="flex items-center gap-1 text-[11px] text-term-dim">
                <StatusChip status={s} label={r.status_labels[s]} />
                <span className="num">{r.status_counts[r.status_labels[s]] ?? 0}</span>
              </span>
            ))}
          </div>
          <p className="mt-2 text-[11px] text-term-dim">
            {r.overall.rule}. Audit of {r.audit_date}; scope: {r.scope}. Details: {r.document}.
          </p>
        </div>
      )}
    </Panel>
  )
}

/** One row per control; details expand. Every word comes from the Python audit. */
export function ControlTable({ controls }: { controls: Control[] }) {
  const [open, setOpen] = useState<string | null>(null)
  if (!controls.length) return <Unavailable>No controls in this group.</Unavailable>
  return (
    <table className="w-full text-xs" data-testid="control-table">
      <thead>
        <tr className="border-b border-term-line text-left text-[10px] uppercase tracking-wider text-term-dim">
          <th className="py-1 pr-2 font-normal">Control</th>
          <th className="py-1 pr-2 font-normal">Status</th>
          <th className="py-1 pr-2 font-normal">Fails closed</th>
          <th className="py-1 font-normal">Critical for</th>
        </tr>
      </thead>
      <tbody>
        {controls.map((c) => (
          <ControlRow key={c.id} c={c} open={open === c.id} onToggle={() => setOpen(open === c.id ? null : c.id)} />
        ))}
      </tbody>
    </table>
  )
}

function ControlRow({ c, open, onToggle }: { c: Control; open: boolean; onToggle: () => void }) {
  const fc = c.fails_closed.value
  return (
    <>
      <tr className="border-b border-term-line/50 align-top" data-testid={`control-${c.id}`}>
        <td className="py-1 pr-2">
          <button type="button" onClick={onToggle} aria-expanded={open}
                  className="flex items-start gap-1.5 text-left hover:text-term-amber">
            <span className="mt-1"><Dot state={TONE[c.status]?.dot ?? 'bad'} /></span>
            <span>{c.name}</span>
          </button>
        </td>
        <td className="py-1 pr-2"><StatusChip status={c.status} label={c.status_label} /></td>
        <td className={`num py-1 pr-2 ${fc === 'yes' ? 'text-term-green' : fc === 'n/a' ? 'text-term-dim' : 'text-term-red'}`}>{fc}</td>
        <td className="num py-1 text-term-dim">{c.critical_for.length ? c.critical_for.map((x) => x.replace('_', ' ')).join(', ') : '—'}</td>
      </tr>
      {open && (
        <tr className="border-b border-term-line/50">
          <td colSpan={4} className="bg-term-bg/40 px-3 py-2">
            <dl className="grid grid-cols-[minmax(120px,auto)_1fr] gap-x-4 gap-y-1 text-[11px]">
              {([
                ['Implementation', c.implementation], ['Data source', c.data_source],
                ['Source status', c.source_status ?? '—'], ['Current / historical', c.data_timeliness],
                ['Tested with real data', c.tested_with_real_data], ['Fails closed', `${fc}: ${c.fails_closed.detail}`],
                ['Remaining', c.remaining], ['Evidence', c.evidence],
              ] as [string, string][]).map(([k, v]) => (
                <div key={k} className="contents"><dt className="text-term-dim">{k}</dt><dd className="break-words">{v}</dd></div>
              ))}
              {c.verified_facts.length > 0 && <><dt className="text-term-dim">Verified facts</dt>
                <dd><ul>{c.verified_facts.map((f) => <li key={f}>✔ {f}</li>)}</ul></dd></>}
              {c.assumptions.length > 0 && <><dt className="text-term-amber">Assumptions</dt>
                <dd><ul className="text-term-amber">{c.assumptions.map((f) => <li key={f}>? {f}</li>)}</ul></dd></>}
            </dl>
          </td>
        </tr>
      )}
    </>
  )
}

export function ControlsPanel({ q, title, filter, className = 'col-span-12' }: {
  q: ApiState<Envelope<Readiness>>; title: string; filter: (c: Control) => boolean; className?: string
}) {
  const r = q.data?.data
  return (
    <Panel title={title} className={className} right={q.data && <DataBadge label="SYSTEM" />}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="readiness audit" />
        : !r?.controls ? <Unavailable title="Audit unavailable">No audit returned; nothing is assumed to be in place.</Unavailable>
        : <ControlTable controls={r.controls.filter(filter)} />}
    </Panel>
  )
}

export function HistoricalDataPanel({ q }: { q: ApiState<Envelope<Readiness>> }) {
  const r = q.data?.data
  const cov = r?.probes?.coverage
  return (
    <Panel title="Historical data readiness · Nifty 500" className="col-span-12" right={q.data && <DataBadge label="SYSTEM" />}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="readiness audit" />
        : !r?.historical_data || !cov ? <Unavailable title="Audit unavailable">No historical-data audit returned.</Unavailable> : (
        <div className="grid grid-cols-12 gap-3" data-testid="historical-readiness">
          <div className="col-span-12 lg:col-span-4">
            <div className="mb-1 text-[10px] uppercase tracking-wider text-term-dim">Local cache coverage</div>
            <dl className="grid grid-cols-[minmax(140px,auto)_1fr] gap-x-3 gap-y-1 text-xs">
              <dt className="text-term-dim">Universe members</dt><dd className="num">{cov.members}</dd>
              <dt className="text-term-dim">With {cov.intraday_interval_minutes}-min bars</dt><dd className="num">{cov.with_intraday}</dd>
              <dt className="text-term-dim">With daily bars</dt><dd className="num">{cov.with_daily}</dd>
              <dt className="text-term-dim">With nothing cached</dt><dd className="num text-term-red">{cov.without_any}</dd>
            </dl>
            {cov.per_symbol.map((s) => (
              <div key={s.symbol} className="num mt-1 text-[11px] text-term-dim">
                {s.symbol}: {(['intraday', 'daily'] as const).map((k) => s[k]
                  ? `${k} ${s[k]!.date_range?.join('…') ?? '—'} (${s[k]!.sessions} sessions, ${s[k]!.missing_sessions.length} missing)`
                  : `${k} none`).join(' · ')}
              </div>
            ))}
            <div className="mt-2 mb-1 text-[10px] uppercase tracking-wider text-term-dim">Calendar by year</div>
            <div className="num flex flex-wrap gap-1.5 text-[11px]">
              {Object.entries(r.probes.calendar.years).map(([y, s]) => (
                <span key={y} className={`rounded-sm border px-1.5 py-0.5 ${s === 'verified' ? 'border-term-green/60 text-term-green' : 'border-term-line text-term-amber'}`}>{y} {s}</span>
              ))}
            </div>
          </div>
          <FactList className="col-span-12 lg:col-span-4" title="Verified (on disk)" mark="✔" tone="text-term-text" items={r.historical_data.verified_on_disk} />
          <div className="col-span-12 lg:col-span-4">
            <FactList title="Documented, not verified" mark="◦" tone="text-term-dim" items={r.historical_data.documented_not_verified} />
            <FactList className="mt-2" title="Assumptions and unknowns" mark="?" tone="text-term-amber" items={r.historical_data.assumptions_and_unknowns} />
          </div>
        </div>
      )}
    </Panel>
  )
}

function FactList({ title, items, mark, tone, className = '' }: { title: string; items: string[]; mark: string; tone: string; className?: string }) {
  return (
    <div className={className}>
      <div className="mb-1 text-[10px] uppercase tracking-wider text-term-dim">{title}</div>
      <ul className={`space-y-1 text-[11px] ${tone}`}>{items.map((f) => <li key={f}>{mark} {f}</li>)}</ul>
    </div>
  )
}

const NAMES: Record<string, string> = {
  mis: 'MIS (intraday product)', surveillance: 'Surveillance (ASM / GSM / ESM)', short_selling: 'Short selling',
  corporate_actions: 'Corporate actions',
}

/** Live series source freshness and corporate-action readiness (System Health). */
export function SeriesCorporatePanel({ q }: { q: ApiState<Envelope<Readiness>> }) {
  const r = q.data?.data
  const sm = r?.probes?.series_master
  const rs = r?.probes?.restriction_sources
  const ca = rs?.controls.find((c) => c.control === 'corporate_actions')
  return (
    <Panel title="Current series · corporate actions" className="col-span-12" right={q.data && <DataBadge label="SYSTEM" />}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="readiness audit" />
        : !sm || !rs || !ca ? <Unavailable title="Not reported">The engine did not report series freshness or corporate-action sources.</Unavailable> : (
        <div className="grid grid-cols-12 gap-4" data-testid="series-ca">
          <div className="col-span-12 lg:col-span-6">
            <div className="mb-1 flex items-center gap-2 text-[10px] uppercase tracking-wider text-term-dim">Live series source <StateChip state={sm.state} /></div>
            <dl className="grid grid-cols-[minmax(140px,auto)_1fr] gap-x-3 gap-y-1 text-xs">
              <dt className="text-term-dim">File</dt><dd className="num">{sm.file} · {sm.nse_eq_rows} NSE_EQ rows</dd>
              <dt className="text-term-dim">Fetch record</dt><dd>{sm.fetch_record ? 'present (hash checked)' : 'none'}</dd>
              <dt className="text-term-dim">Fetched at</dt><dd className="num">{sm.freshness.fetched_at?.replace('T', ' ') ?? 'unknown'}</dd>
              <dt className="text-term-dim">Freshness</dt><dd><span className="num">{sm.freshness.status}</span> · {sm.freshness.detail}</dd>
              <dt className="text-term-dim">Rule</dt><dd>fetched on the session date at or after {sm.fresh_after} IST; key, ISIN, symbol and universe series must agree</dd>
              <dt className="text-term-dim">Effect</dt><dd>{sm.effect}</dd>
            </dl>
            <p className="mt-1 text-[11px] text-term-dim">Replays never use this file: real replays need a point-in-time reference; synthetic replays use their own manifest.</p>
          </div>
          <div className="col-span-12 lg:col-span-6">
            <div className="mb-1 text-[10px] uppercase tracking-wider text-term-dim">Corporate-action guard</div>
            <dl className="grid grid-cols-[minmax(140px,auto)_1fr] gap-x-3 gap-y-1 text-xs">
              <dt className="text-term-dim">Live</dt><dd className="flex flex-wrap items-center gap-1"><StateChip state={ca.live.state} /> {ca.live.detail}</dd>
              <dt className="text-term-dim">Real replay</dt><dd className="flex flex-wrap items-center gap-1"><StateChip state={ca.real_replay.state} /> {ca.real_replay.detail}</dd>
              <dt className="text-term-dim">Synthetic replay</dt><dd>{ca.synthetic_replay}</dd>
              <dt className="text-term-dim">Supported</dt><dd>{rs.corporate_actions.supported_types.join(', ')}: {rs.corporate_actions.adjustment}</dd>
              <dt className="text-term-dim">Unresolved</dt><dd>{rs.corporate_actions.unresolved}</dd>
              <dt className="text-term-dim">Effect</dt><dd>{ca.effect_when_not_verified}</dd>
            </dl>
          </div>
        </div>
      )}
    </Panel>
  )
}

/** MIS, surveillance and short selling, each separately, with what each source gives today (Risk Control). */
export function RestrictionSourcesPanel({ q }: { q: ApiState<Envelope<Readiness>> }) {
  const rs = q.data?.data?.probes?.restriction_sources
  return (
    <Panel title="Per-stock restrictions · MIS, surveillance, short selling" className="col-span-12" right={q.data && <DataBadge label="SYSTEM" />}>
      {q.error ? <ApiError error={q.error} onRetry={q.reload} /> : !q.data ? <Loading what="readiness audit" />
        : !rs ? <Unavailable title="Not reported">The engine did not report restriction sources; nothing is assumed allowed.</Unavailable> : (
        <div data-testid="restriction-sources">
          <table className="w-full text-xs">
            <thead><tr className="border-b border-term-line text-left text-[10px] uppercase tracking-wider text-term-dim">
              <th className="py-1 pr-2 font-normal">Control</th><th className="py-1 pr-2 font-normal">Applies to</th>
              <th className="py-1 pr-2 font-normal">Live</th><th className="py-1 pr-2 font-normal">Real replay</th>
              <th className="py-1 pr-2 font-normal">Synthetic replay</th><th className="py-1 font-normal">When not verified</th></tr></thead>
            <tbody>{rs.controls.filter((c) => c.control !== 'corporate_actions').map((c) => (
              <tr key={c.control} data-testid={`restriction-${c.control}`} className="border-b border-term-line/50 align-top">
                <td className="py-1 pr-2">{NAMES[c.control] ?? c.control}</td>
                <td className="py-1 pr-2 text-term-dim">{c.applies_to}</td>
                <td className="py-1 pr-2" title={c.live.detail}><StateChip state={c.live.state} /></td>
                <td className="py-1 pr-2" title={c.real_replay.detail}><StateChip state={c.real_replay.state} /></td>
                <td className="py-1 pr-2 text-[11px] text-term-dim">{c.synthetic_replay}</td>
                <td className="py-1 text-term-red">{c.effect_when_not_verified}</td>
              </tr>))}</tbody>
          </table>
          <p className="mt-1 text-[11px] text-term-dim">Live and real replay: {rs.controls[0]?.live.source}.</p>
          <div className="mt-3 mb-1 text-[10px] uppercase tracking-wider text-term-dim">Surveillance rules (restriction and its effect per side)</div>
          <table className="w-full text-xs" data-testid="surveillance-rules">
            <thead><tr className="border-b border-term-line text-left text-[10px] uppercase tracking-wider text-term-dim">
              <th className="py-1 pr-2 font-normal">Classification</th><th className="py-1 pr-2 font-normal">Restriction</th>
              <th className="py-1 pr-2 font-normal">Long</th><th className="py-1 pr-2 font-normal">Short</th><th className="py-1 font-normal">Rule</th></tr></thead>
            <tbody>{rs.surveillance_rules.map((x) => (
              <tr key={x.classification} className="border-b border-term-line/50 align-top">
                <td className="num py-1 pr-2">{x.classification}</td><td className="py-1 pr-2 text-term-dim">{x.restriction}</td>
                <td className="num py-1 pr-2">{x.effect.long}</td><td className="num py-1 pr-2">{x.effect.short}</td>
                <td className="py-1"><StateChip state={x.verified ? 'VERIFIED' : 'UNVERIFIED'} /> <span className="text-[11px] text-term-dim">{x.source}</span></td>
              </tr>))}</tbody>
          </table>
          <p className="mt-1 text-[11px] text-term-dim">An unverified rule never allows a trade: a listed stock fails closed on both sides until the rule is verified from the current NSE circular.</p>
        </div>
      )}
    </Panel>
  )
}

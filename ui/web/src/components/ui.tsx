import type { ReactNode } from 'react'
import type { ApiFailure, DataLabel, Envelope } from '../lib/api'

const LABEL_STYLE: Record<DataLabel, string> = {
  LIVE: 'border-term-green/60 text-term-green bg-term-green/10',
  'HISTORICAL REPLAY': 'border-term-blue/60 text-term-blue bg-term-blue/10',
  SYNTHETIC: 'border-term-purple/60 text-term-purple bg-term-purple/10',
  MOCK: 'border-term-red/60 text-term-red bg-term-red/10',
  SYSTEM: 'border-term-line text-term-dim bg-term-panel2',
}
const LABEL_TEXT: Record<DataLabel, string> = {
  LIVE: 'LIVE',
  'HISTORICAL REPLAY': 'HISTORICAL REPLAY',
  SYNTHETIC: 'SYNTHETIC · NOT NSE DATA',
  MOCK: 'MOCK · TEST DATA',
  SYSTEM: 'SYSTEM',
}

const LABEL_HELP: Record<DataLabel, string> = {
  LIVE: 'Fetched from the provider now (Upstox REST), through the Python engine',
  'HISTORICAL REPLAY': 'Real cached market data replayed as of a past time; not live',
  SYNTHETIC: 'Generated test data. Not NSE market data; never trade on it',
  MOCK: 'Test fixture data from the API test runner',
  SYSTEM: 'Engine state or configuration, not market data',
}

export function DataBadge({ label }: { label: DataLabel | string | undefined }) {
  const l = (label ?? 'SYSTEM') as DataLabel
  return (
    <span data-testid="data-badge" data-label={l} title={LABEL_HELP[l]} className={`num inline-flex items-center rounded-sm border px-1.5 py-0.5 text-[10px] font-semibold tracking-wider ${LABEL_STYLE[l] ?? LABEL_STYLE.SYSTEM}`}>
      {LABEL_TEXT[l] ?? l}
    </span>
  )
}

export function Panel({ title, right, children, className = '' }: {
  title: string; right?: ReactNode; children: ReactNode; className?: string
}) {
  return (
    <section aria-label={title} className={`flex min-w-0 flex-col rounded-sm border border-term-line bg-term-panel ${className}`}>
      <header className="flex items-center justify-between gap-2 border-b border-term-line bg-term-panel2 px-3 py-1.5">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-term-amber">{title}</h2>
        <div className="flex items-center gap-2">{right}</div>
      </header>
      <div className="min-w-0 flex-1 p-3">{children}</div>
    </section>
  )
}

export function Stat({ label, value, sub, tone }: {
  label: string; value: ReactNode; sub?: ReactNode; tone?: 'up' | 'down' | 'warn' | 'ok' | 'dim'
}) {
  const color = tone === 'up' || tone === 'ok' ? 'text-term-green' : tone === 'down' ? 'text-term-red'
    : tone === 'warn' ? 'text-term-amber' : tone === 'dim' ? 'text-term-dim' : 'text-term-text'
  return (
    <div className="min-w-0">
      <div className="text-[10px] uppercase tracking-wider text-term-dim">{label}</div>
      <div className={`num truncate text-lg leading-tight ${color}`}>{value}</div>
      {sub && <div className="num truncate text-[11px] text-term-dim">{sub}</div>}
    </div>
  )
}

export function Dot({ state }: { state: 'ok' | 'warn' | 'bad' | 'off' }) {
  const c = state === 'ok' ? 'bg-term-green' : state === 'warn' ? 'bg-term-amber' : state === 'bad' ? 'bg-term-red' : 'bg-term-dim'
  return <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${c}`} />
}

/** A capability that is not implemented or not reachable: say so, show no values. */
export function Unavailable({ title = 'Unavailable', children }: { title?: string; children: ReactNode }) {
  return (
    <div role="status" data-testid="unavailable" className="flex h-full min-h-24 flex-col items-start justify-center gap-1 rounded-sm border border-dashed border-term-line bg-term-bg/40 px-3 py-3">
      <div className="text-[11px] font-semibold uppercase tracking-wider text-term-dim">{title}</div>
      <div className="text-xs leading-relaxed text-term-dim">{children}</div>
    </div>
  )
}

export function Loading({ what = 'data' }: { what?: string }) {
  return (
    <div role="status" aria-live="polite" className="flex items-center gap-2 py-2 text-xs text-term-dim">
      <span className="inline-block h-2 w-2 animate-pulse rounded-full bg-term-amber" />Loading {what}…
    </div>
  )
}

/** A failed request: say what failed, show no values, offer a retry. */
export function ApiError({ error, onRetry }: { error: ApiFailure; onRetry?: () => void }) {
  const offline = error.status == null
  const rejected = error.status != null && error.status >= 400 && error.status < 500
  return (
    <div role="alert" data-testid="api-error"
         className="flex flex-col items-start gap-1 rounded-sm border border-dashed border-term-red/50 bg-term-red/5 px-3 py-3">
      <div className="text-[11px] font-semibold uppercase tracking-wider text-term-red">
        {offline ? 'API offline' : rejected ? 'Request rejected' : 'API error'}
      </div>
      <div className="text-xs leading-relaxed text-term-dim">
        {offline
          ? 'The read-only API did not answer. Start it as described in ui/README.md.'
          : rejected ? `The API refused this request: ${error.message}.` : `The API failed: ${error.message}.`}
        {' '}No values are shown.
      </div>
      {onRetry && (
        <button type="button" onClick={onRetry}
                className="mt-1 rounded-sm border border-term-line px-2 py-0.5 text-[11px] text-term-text hover:border-term-amber hover:text-term-amber">
          Retry
        </button>
      )}
    </div>
  )
}

/** Engine notes that are information (past evidence), not a problem. */
const INFO = [/last verified .* not a current health check/]

/** CLI warnings / errors, shown verbatim. */
export function EnvelopeNotes({ env, hide = [] }: { env: Pick<Envelope, 'warnings' | 'errors'>; hide?: RegExp[] }) {
  const warnings = (env.warnings ?? []).filter((w) => !hide.some((h) => h.test(w)))
  if (!warnings.length && !(env.errors ?? []).length) return null
  return (
    <ul className="mt-2 space-y-0.5 text-[11px]">
      {(env.errors ?? []).map((e) => <li key={e} className="text-term-red">✖ {e}</li>)}
      {warnings.map((w) => INFO.some((r) => r.test(w))
        ? <li key={w} className="text-term-dim">ⓘ {w}</li>
        : <li key={w} className="text-term-amber">▲ {w}</li>)}
    </ul>
  )
}

export function PageHeader({ title, subtitle, right }: { title: string; subtitle?: string; right?: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-end justify-between gap-x-4 gap-y-2 border-b border-term-line pb-2">
      <div className="min-w-0">
        <h1 className="text-base font-semibold tracking-wide text-term-text">{title}</h1>
        {subtitle && <p className="text-xs text-term-dim">{subtitle}</p>}
      </div>
      <div className="flex items-center gap-2">{right}</div>
    </div>
  )
}

export function KeyValues({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[minmax(110px,auto)_1fr] gap-x-4 gap-y-1 text-xs">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-term-dim">{k}</dt>
          <dd className="num min-w-0 break-words text-term-text">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

/** Per-stock control states, exactly as the Python engine names them. */
export type ControlState = 'VERIFIED' | 'RESTRICTED' | 'UNVERIFIED' | 'UNKNOWN' | 'BLOCKED'
const STATE_STYLE: Record<ControlState, string> = {
  VERIFIED: 'border-term-green/60 text-term-green',
  RESTRICTED: 'border-term-blue/60 text-term-blue',
  UNVERIFIED: 'border-term-amber/60 text-term-amber',
  UNKNOWN: 'border-term-dim/60 text-term-dim',
  BLOCKED: 'border-term-red/60 text-term-red',
}
const STATE_HELP: Record<ControlState, string> = {
  VERIFIED: 'Known from a recorded source and allows the trade',
  RESTRICTED: 'A verified restriction applies, but the trade is still allowed',
  UNVERIFIED: 'Information exists but cannot be trusted (stale, conflicting or an unverified rule): blocks',
  UNKNOWN: 'No information: blocks',
  BLOCKED: 'The information forbids the trade',
}

export function StateChip({ state }: { state: string | null | undefined }) {
  const s = (state ?? 'UNKNOWN') as ControlState
  return (
    <span data-testid="state-chip" data-state={s} title={STATE_HELP[s] ?? s}
          className={`num inline-block whitespace-nowrap rounded-sm border px-1 py-px text-[10px] font-semibold tracking-wider ${STATE_STYLE[s] ?? STATE_STYLE.UNKNOWN}`}>
      {s}
    </span>
  )
}

/** ELIGIBLE / INELIGIBLE / NOT ASSESSED / not recorded (older audits), for one side. */
export function SideChip({ status }: { status: string | null | undefined }) {
  const cls = status === 'eligible' ? 'border-term-green/60 text-term-green'
    : status === 'ineligible' ? 'border-term-red/60 text-term-red' : 'border-term-line text-term-dim'
  const text = status === 'eligible' ? 'ELIGIBLE' : status === 'ineligible' ? 'INELIGIBLE'
    : status === 'not_assessed' ? 'NOT ASSESSED' : 'NOT RECORDED'
  return <span data-testid="side-chip" data-status={status ?? 'not_recorded'}
               className={`num inline-block whitespace-nowrap rounded-sm border px-1 py-px text-[10px] font-semibold tracking-wider ${cls}`}>{text}</span>
}

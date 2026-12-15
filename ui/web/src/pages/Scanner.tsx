import { useEffect, useState } from 'react'
import type { ColumnDef } from '@tanstack/react-table'
import { useApi, fmt, type DataLabel } from '../lib/api'
import { DataTable } from '../components/DataTable'
import { ApiError, DataBadge, KeyValues, Loading, PageHeader, Panel, SideChip, StateChip, Unavailable } from '../components/ui'

interface ScanItem {
  date: string; file: string; as_of: string; source: string; status: string; data_label: string
  label: DataLabel; dataset: string | null; summary: Record<string, number> | null; unreadable?: string | null
}
interface Candidate {
  symbol: string; series: string | null; candidate: string
  price: { change_pct: number | null; last_price: number | null } | null
  classification: string | null; classification_reasons: string[] | null; momentum_reasons: string[] | null
  indicators: Record<string, { value: number | null; status: string }>
  data_quality: string | null; trading_eligibility: string | null
  restrictions: Control[] | null; short_selling: Control | null
  long_eligibility?: Side | null; short_eligibility?: Side | null
  corporate_actions?: { status: string; detail: string; price_basis: string; source: string } | null
}
/** One control as recorded by the engine (Stage 1.3 audits). */
interface Control { check: string; state?: string; status: string; detail: string; source?: string | null; as_of?: string | null }
interface Failure { check: string; state: string; reason: string; source: string | null; as_of: string | null }
interface Side { status: string; failed: Failure[] }
interface Ranked {
  symbol: string; rank: number; change_pct: number | null; last_price: number | null; classification: string | null
  candidate: string | null; not_a_candidate_reason: string | null
}
interface Excluded { symbol: string; stages: string[]; reasons: string[]; long_eligibility?: Side | null; short_eligibility?: Side | null }
interface ScanDetail {
  label: DataLabel; as_of: string; source: string; data_label: string; status: string; entries_allowed: boolean
  problems: string[]; phase: string; day_status: string; config_version: string; code_version: string
  summary: Record<string, number> | null; dataset: Record<string, unknown>
  long_candidates: Candidate[]; short_candidates: Candidate[]; top_gainers: Ranked[] | null; top_losers: Ranked[] | null
  excluded: Excluded[] | null; declaration_source: string | null; reference_dataset?: Record<string, unknown> | null
}

const pct = (v: number | null | undefined) => (v == null ? '—' : `${v > 0 ? '+' : ''}${fmt(v, 2)}%`)
const tone = (v: number | null | undefined) => (v == null ? '' : v > 0 ? 'text-term-green' : v < 0 ? 'text-term-red' : '')

const candidateCols: ColumnDef<Candidate, any>[] = [
  { header: 'Symbol', accessorKey: 'symbol', cell: (c) => <span className="num whitespace-nowrap font-semibold text-term-amber">{c.getValue()}</span> },
  { header: 'Last', accessorFn: (r) => r.price?.last_price, cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'Chg %', accessorFn: (r) => r.price?.change_pct, cell: (c) => <span className={`num ${tone(c.getValue())}`}>{pct(c.getValue())}</span> },
  { header: 'EMA 9', accessorFn: (r) => r.indicators?.ema_9?.value, cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'EMA 21', accessorFn: (r) => r.indicators?.ema_21?.value, cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'VWAP', accessorFn: (r) => r.indicators?.vwap?.value, cell: (c) => <span className="num">{fmt(c.getValue())}</span> },
  { header: 'ER', accessorFn: (r) => r.indicators?.efficiency_ratio_12?.value, cell: (c) => <span className="num">{fmt(c.getValue(), 3)}</span> },
  { header: 'RVOL', accessorFn: (r) => r.indicators?.relative_volume?.value, cell: (c) => <span className="num">{fmt(c.getValue(), 2)}</span> },
  { header: 'Why (Python rules)', accessorFn: (r) => [...(r.classification_reasons ?? []), ...(r.momentum_reasons ?? [])].join(' | '),
    cell: (c) => <div className="min-w-[22rem] max-w-[48rem] text-[11px] leading-snug text-term-dim">{c.getValue()}</div> },
  { header: 'Long / short', id: 'sides', cell: (c) => <SidePair long={c.row.original.long_eligibility} short={c.row.original.short_eligibility} /> },
  { header: 'MIS · surveillance · short', id: 'restrictions', cell: (c) => {
    const r = c.row.original
    const ctl = [...(r.restrictions ?? []), ...(r.short_selling ? [r.short_selling] : [])]
    if (!ctl.length) return <span className="text-[11px] text-term-dim">not recorded</span>
    return <div className="flex flex-wrap gap-1">{ctl.map((x) => (
      <span key={x.check} title={`${x.detail} · source: ${x.source ?? '—'} · as of ${x.as_of ?? '—'}`} className="flex items-center gap-0.5 text-[10px] text-term-dim">
        {x.check.replace('_', ' ')} <StateChip state={x.state} />
      </span>))}</div>
  } },
]

function SidePair({ long, short }: { long?: Side | null; short?: Side | null }) {
  return (
    <div className="flex flex-col gap-0.5 text-[10px] text-term-dim">
      <span className="flex items-center gap-1">L <SideChip status={long?.status} /></span>
      <span className="flex items-center gap-1">S <SideChip status={short?.status} /></span>
    </div>
  )
}

/** Failed controls of one side: control, state, reason, evidence source and time. */
function FailureList({ side, name }: { side?: Side | null; name: string }) {
  if (!side) return <div className="text-[11px] text-term-dim">{name}: not recorded in this audit (older format).</div>
  return (
    <div data-testid={`failures-${name}`}>
      <div className="mb-1 flex items-center gap-2 text-[11px] text-term-dim">{name} <SideChip status={side.status} /></div>
      {side.failed.length === 0 ? <div className="text-[11px] text-term-dim">{side.status === 'eligible' ? 'every check passed' : 'not assessed'}</div> : (
        <table className="w-full text-[11px]">
          <thead><tr className="text-left text-[10px] uppercase tracking-wider text-term-dim">
            <th className="pr-2 font-normal">Control</th><th className="pr-2 font-normal">State</th><th className="pr-2 font-normal">Reason</th>
            <th className="pr-2 font-normal">Evidence source</th><th className="font-normal">Data time</th></tr></thead>
          <tbody>{side.failed.map((f) => (
            <tr key={f.check} className="border-t border-term-line/50 align-top">
              <td className="num pr-2">{f.check}</td><td className="pr-2"><StateChip state={f.state} /></td>
              <td className="pr-2 text-term-dim">{f.reason}</td><td className="pr-2 text-term-dim">{f.source ?? '—'}</td>
              <td className="num text-term-dim">{f.as_of?.replace('T', ' ').slice(0, 16) ?? '—'}</td>
            </tr>))}</tbody>
        </table>
      )}
    </div>
  )
}
const rankedCols: ColumnDef<Ranked, any>[] = [
  { header: '#', accessorKey: 'rank', cell: (c) => <span className="num text-term-dim">{c.getValue()}</span> },
  { header: 'Symbol', accessorKey: 'symbol', cell: (c) => <span className="num whitespace-nowrap text-term-amber">{c.getValue()}</span> },
  { header: 'Chg %', accessorKey: 'change_pct', cell: (c) => <span className={`num ${tone(c.getValue())}`}>{pct(c.getValue())}</span> },
  { header: 'Class', accessorKey: 'classification', cell: (c) => <span className="text-[11px]">{c.getValue() ?? '—'}</span> },
  { header: 'Not a candidate because', accessorKey: 'not_a_candidate_reason', cell: (c) => <div className="min-w-[16rem] text-[11px] leading-snug text-term-dim">{c.getValue() ?? 'candidate'}</div> },
]
const excludedCols = (pick: (s: string) => void): ColumnDef<Excluded, any>[] => [
  { header: 'Symbol', accessorKey: 'symbol', cell: (c) => (
    <button type="button" onClick={() => pick(c.getValue())} className="num whitespace-nowrap text-term-amber underline decoration-dotted hover:text-term-text">{c.getValue()}</button>) },
  { header: 'Long / short', id: 'sides', cell: (c) => <SidePair long={c.row.original.long_eligibility} short={c.row.original.short_eligibility} /> },
  { header: 'Failed controls', id: 'failed', cell: (c) => {
    const r = c.row.original
    const seen = new Map<string, string>()
    for (const f of [...(r.long_eligibility?.failed ?? []), ...(r.short_eligibility?.failed ?? [])]) if (!seen.has(f.check)) seen.set(f.check, f.state)
    if (!seen.size) return <span className="text-[11px] text-term-dim">{r.long_eligibility ? 'none' : 'not recorded'}</span>
    return <div className="flex min-w-[12rem] flex-wrap gap-1">{[...seen].map(([k, st]) => (
      <span key={k} className="flex items-center gap-0.5 text-[10px] text-term-dim">{k} <StateChip state={st} /></span>))}</div>
  } },
  { header: 'Stage(s)', accessorFn: (r) => (r.stages ?? []).join(', '), cell: (c) => <span className="num text-[11px]">{c.getValue()}</span> },
  { header: 'Rejection reasons', accessorFn: (r) => (r.reasons ?? []).join(' | '), cell: (c) => <div className="min-w-[20rem] text-[11px] leading-snug text-term-dim">{c.getValue()}</div> },
]

const NOT_RECORDED = '— (not recorded in this audit)'
const kindSuffix = (label: DataLabel) => (label === 'SYNTHETIC' ? ' · synthetic test data' : label === 'HISTORICAL REPLAY' ? ' · historical replay' : '')

/** Saved scans are never live: say what they are, loudly for synthetic data. */
export function NotLiveBanner({ d }: { d: Pick<ScanDetail, 'label' | 'data_label' | 'as_of'> }) {
  const when = d.as_of?.replace('T', ' ').slice(0, 16) ?? 'an unknown time'
  if (d.label === 'SYNTHETIC') {
    return (
      <div role="note" data-testid="not-live-banner" className="col-span-12 rounded-sm border border-term-purple/60 bg-term-purple/10 px-3 py-2 text-xs text-term-purple">
        <b>SYNTHETIC TEST DATA — NOT NSE MARKET DATA.</b> {d.data_label || 'Synthetic test dataset'}. Symbols, prices and
        candidates below are generated by the test-data generator. They are not live candidates and must never be traded.
      </div>
    )
  }
  return (
    <div role="note" data-testid="not-live-banner" className="col-span-12 rounded-sm border border-term-blue/60 bg-term-blue/10 px-3 py-2 text-xs text-term-blue">
      <b>HISTORICAL REPLAY — NOT LIVE.</b> Saved scan of cached market data as of {when}. Candidates describe that moment only.
      Live scanning is blocked.
    </div>
  )
}

export default function Scanner() {
  const list = useApi<{ scans: ScanItem[]; note: string }>('/api/scanner/scans')
  const [sel, setSel] = useState<string | null>(null)
  useEffect(() => {
    if (!sel && list.data?.scans?.length) setSel(`${list.data.scans[0].date}/${list.data.scans[0].file}`)
  }, [list.data, sel])
  const det = useApi<ScanDetail>(sel ? `/api/scanner/scans/${sel}` : null)
  const d = det.data
  const [focus, setFocus] = useState<string | null>(null)
  useEffect(() => { setFocus(null) }, [sel])
  const focused = d?.excluded?.find((e) => e.symbol === focus) ?? null

  return (
    <div>
      <PageHeader title="Scanner" subtitle="Saved scan audits written by the Python scanner. The UI never runs a scan; live scanning is blocked."
        right={list.data?.scans?.length ? (
          <select value={sel ?? ''} onChange={(e) => setSel(e.target.value)}
                  className="num rounded-sm border border-term-line bg-term-panel px-2 py-1 text-xs text-term-text">
            {list.data.scans.map((s) => (
              <option key={`${s.date}/${s.file}`} value={`${s.date}/${s.file}`}>
                {s.date} · {s.file} · {s.label}{s.unreadable ? ' · UNREADABLE' : ''}
              </option>
            ))}
          </select>
        ) : null} />
      {list.error ? <ApiError error={list.error} onRetry={list.reload} /> : !list.data ? <Loading /> : !list.data.scans.length ? (
        <Unavailable title="No saved scans">No scan audit exists in runtime/scans. Run a replay scan with the Python CLI.</Unavailable>
      ) : det.error ? <ApiError error={det.error} onRetry={det.reload} /> : !d ? <Loading /> : (
        <div className="grid grid-cols-12 gap-3">
          <NotLiveBanner d={d} />
          <Panel title="Scan" className="col-span-12 lg:col-span-4" right={<DataBadge label={d.label} />}>
            <KeyValues rows={[
              ['As of', d.as_of?.replace('T', ' ').slice(0, 16) ?? '—'],
              ['Status', <span className={d.status === 'ok' ? 'text-term-green' : 'text-term-amber'}>{d.status ?? '—'}</span>],
              ['Entries allowed', d.entries_allowed ? 'yes (in this saved replay)' : 'no'],
              ['Phase / day', `${d.phase ?? '—'} / ${d.day_status ?? 'not recorded'}`],
              ['Dataset', `${String(d.dataset?.kind ?? 'unknown')} ${String(d.dataset?.name ?? '')}`],
              ['Config / code', `${d.config_version ?? '—'} / ${d.code_version ?? '—'}`],
              ['Zero-volume decl.', d.declaration_source || NOT_RECORDED],
              ['Reference data', d.reference_dataset ? String(d.reference_dataset.dataset_id) : 'none'],
            ]} />
            {(d.problems ?? []).length > 0 && (
              <ul className="mt-2 space-y-0.5 text-[11px] text-term-amber">{d.problems.map((p) => <li key={p}>▲ {p}</li>)}</ul>
            )}
          </Panel>
          <Panel title="Summary" className="col-span-12 lg:col-span-8" right={<DataBadge label={d.label} />}>
            {d.summary && Object.keys(d.summary).length ? (
              <div className="num grid grid-cols-2 gap-3 sm:grid-cols-3 2xl:grid-cols-6">
                {Object.entries(d.summary).map(([k, v]) => (
                  <div key={k} className="rounded-sm border border-term-line px-2 py-1.5">
                    <div className="truncate text-[10px] uppercase tracking-wider text-term-dim" title={k}>{k.replace(/_/g, ' ')}</div>
                    <div className="text-base">{v}</div>
                  </div>
                ))}
              </div>
            ) : <Unavailable title="Not recorded">This audit has no summary.</Unavailable>}
            <p className="mt-2 text-[11px] text-term-dim">Candidates are rule matches, not trades or recommendations. A candidate passed every check for its side, including MIS, surveillance and (for shorts) short-selling permission from the dataset's recorded source.</p>
          </Panel>
          <Panel title={`Long candidates (${d.long_candidates.length})${kindSuffix(d.label)}`} className="col-span-12" right={<DataBadge label={d.label} />}>
            <DataTable data={d.long_candidates} columns={candidateCols} empty="No long candidates in this scan (a valid result)." />
          </Panel>
          <Panel title={`Short candidates (${d.short_candidates.length})${kindSuffix(d.label)}`} className="col-span-12" right={<DataBadge label={d.label} />}>
            <DataTable data={d.short_candidates} columns={candidateCols} empty="No short candidates in this scan (a valid result)." />
          </Panel>
          <Panel title={`Top gainers${kindSuffix(d.label)}`} className="col-span-12" right={<DataBadge label={d.label} />}>
            {d.top_gainers ? <DataTable data={d.top_gainers} columns={rankedCols} empty="No gainers in this scan." />
              : <Unavailable title="Not recorded">This older audit has no ranking lists.</Unavailable>}
          </Panel>
          <Panel title={`Top losers${kindSuffix(d.label)}`} className="col-span-12" right={<DataBadge label={d.label} />}>
            {d.top_losers ? <DataTable data={d.top_losers} columns={rankedCols} empty="No losers in this scan." />
              : <Unavailable title="Not recorded">This older audit has no ranking lists.</Unavailable>}
          </Panel>
          <Panel title={`Excluded (${d.excluded?.length ?? 0}) · rejection reasons`} className="col-span-12" right={<DataBadge label={d.label} />}>
            {d.excluded ? <DataTable data={d.excluded} columns={excludedCols(setFocus)} maxHeight={360} empty="No stock was excluded." />
              : <Unavailable title="Not recorded">This audit has no exclusion list.</Unavailable>}
            <p className="mt-2 text-[11px] text-term-dim">Click a symbol for its long and short decisions with each failed control, its evidence source and data time.
              UNKNOWN, UNVERIFIED and BLOCKED all reject; missing information is never treated as a pass.</p>
          </Panel>
          <Panel title={`Eligibility detail${focused ? ` · ${focused.symbol}` : ''}`} className="col-span-12" right={<DataBadge label={d.label} />}>
            {!focused ? <Unavailable title="No stock selected">Select an excluded symbol above to see why each side was rejected.</Unavailable> : (
              <div className="grid grid-cols-12 gap-3">
                <div className="col-span-12 xl:col-span-6"><FailureList side={focused.long_eligibility} name="Long" /></div>
                <div className="col-span-12 xl:col-span-6"><FailureList side={focused.short_eligibility} name="Short" /></div>
              </div>
            )}
          </Panel>
        </div>
      )}
    </div>
  )
}

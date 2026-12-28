import { useEffect, type ReactNode } from 'react'
import { NavLink, useNavigate } from 'react-router-dom'
import { useApi, fmtTime, type Envelope, type MarketDataStatus } from '../lib/api'
import { Dot } from './ui'

export const NAV = [
  { to: '/', label: 'Market Overview' },
  { to: '/live', label: 'Live Feed' },
  { to: '/scanner', label: 'Scanner' },
  { to: '/stock', label: 'Stock Analysis' },
  { to: '/backtest', label: 'Backtesting Lab' },
  { to: '/portfolio', label: 'Portfolio' },
  { to: '/risk', label: 'Risk Control' },
  { to: '/ai', label: 'AI Control Centre' },
  { to: '/health', label: 'System Health' },
  { to: '/settings', label: 'Settings' },
]

interface StatusData {
  version: string; mode: string; kill_switch: boolean
  clock: { now_ist: string; phase: string; day_status: string; minutes_to_close: number | null; minutes_to_open: number | null }
}

const PHASE_STYLE: Record<string, string> = {
  open: 'text-term-green', pre_open: 'text-term-amber', post_close: 'text-term-amber', closed: 'text-term-dim',
}

/** Current provider state as computed by the API (Python). A past verification never shows as healthy. */
export const MD_STATE: Record<MarketDataStatus['state'], { text: string; dot: 'ok' | 'warn' | 'bad'; cls: string }> = {
  healthy: { text: 'HEALTHY', dot: 'ok', cls: 'text-term-green' },
  stale: { text: 'CHECK STALE', dot: 'warn', cls: 'text-term-amber' },
  degraded: { text: 'DEGRADED', dot: 'bad', cls: 'text-term-red' },
  unverified: { text: 'UNVERIFIED', dot: 'warn', cls: 'text-term-amber' },
}

function TopBar() {
  const st = useApi<Envelope<StatusData>>('/api/system/status', 30_000)
  const md = useApi<MarketDataStatus>('/api/system/market-data', 60_000)
  const s = st.data?.data
  const phase = s?.clock?.phase
  const m = md.error ? null : md.data
  const view = m ? MD_STATE[m.state] : null
  return (
    <header className="flex min-h-9 shrink-0 flex-wrap items-center gap-x-4 gap-y-1 border-b border-term-line bg-term-panel px-3 py-1 text-[11px]">
      <span className="num font-bold tracking-widest text-term-amber">TRADER<span className="text-term-dim"> // NSE CASH</span></span>
      <span className="h-4 w-px bg-term-line" />
      {st.error ? (
        <span className="flex items-center gap-1.5 text-term-red"><Dot state="bad" /> API offline</span>
      ) : (
        <>
          <span className="num text-term-text">{fmtTime(s?.clock?.now_ist)} <span className="text-term-dim">IST</span></span>
          <span className={`num uppercase ${PHASE_STYLE[phase ?? ''] ?? 'text-term-dim'}`}>
            {phase ? `MKT ${phase.replace('_', '-')}` : 'MKT —'}
            {phase === 'open' && s?.clock?.minutes_to_close != null && <span className="text-term-dim"> · {s.clock.minutes_to_close}m to close</span>}
          </span>
        </>
      )}
      <span className="ml-auto flex items-center gap-1.5" data-testid="md-state"
            title={m ? `current health check: ${m.current_check.status}${m.current_check.checked_at ? ` at ${fmtTime(m.current_check.checked_at)} IST` : ''}` : undefined}>
        <Dot state={view ? view.dot : 'off'} />
        <span className="text-term-dim">UPSTOX DATA</span>
        <span className={view ? view.cls : 'text-term-dim'}>
          {md.error ? 'UNKNOWN' : view ? view.text : '…'}
        </span>
        {m?.current_check.checked_at && <span className="num text-term-dim">@ {fmtTime(m.current_check.checked_at)}</span>}
      </span>
      <span className="hidden h-4 w-px bg-term-line md:inline-block" />
      <span className="flex flex-wrap items-center gap-1.5">
        <span className="num rounded-sm border border-term-amber/50 px-1.5 text-term-amber">{(s?.mode ?? '—').toUpperCase()} MODE</span>
        <span className={`num rounded-sm border px-1.5 ${s?.kill_switch ? 'border-term-red text-term-red' : 'border-term-line text-term-dim'}`}>
          KILL {s ? (s.kill_switch ? 'ON' : 'OFF') : '—'}
        </span>
        <span className="num rounded-sm border border-term-line px-1.5 text-term-dim">LIVE SCAN BLOCKED</span>
        <span className="num rounded-sm border border-term-line px-1.5 text-term-dim">READ-ONLY</span>
      </span>
    </header>
  )
}

/** Alt+1 … Alt+9 open the pages in sidebar order (function keys belong to the browser). */
function useShortcuts() {
  const navigate = useNavigate()
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!e.altKey || e.ctrlKey || e.metaKey) return
      const n = Number(e.key)
      if (Number.isInteger(n) && n >= 1 && n <= NAV.length) {
        e.preventDefault()
        navigate(NAV[n - 1].to)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navigate])
}

export function Layout({ children }: { children: ReactNode }) {
  useShortcuts()
  return (
    <div className="flex h-full flex-col">
      <TopBar />
      <div className="flex min-h-0 flex-1">
        <nav aria-label="Pages" className="flex w-44 shrink-0 flex-col border-r border-term-line bg-term-panel lg:w-52">
          <div className="px-3 pb-1 pt-3 text-[10px] uppercase tracking-[0.18em] text-term-dim">Workspace</div>
          {NAV.map((n, i) => (
            <NavLink key={n.to} to={n.to} end={n.to === '/'} title={`${n.label} (Alt+${i + 1})`}
              className={({ isActive }) =>
                `flex items-center justify-between border-l-2 px-3 py-1.5 text-xs ${isActive
                  ? 'border-term-amber bg-term-panel2 text-term-amber'
                  : 'border-transparent text-term-text hover:bg-term-panel2 hover:text-term-amber'}`}>
              <span className="truncate">{n.label}</span><span className="num text-[10px] text-term-dim">{i + 1}</span>
            </NavLink>
          ))}
          <div className="mt-auto border-t border-term-line p-3 text-[10px] leading-relaxed text-term-dim">
            Alt+1…9 switch pages.
            <br />Scope: NSE cash equities (Nifty 500) and indices. F&amp;O out of scope.
            <br />No orders can be placed from this UI.
          </div>
        </nav>
        <main className="min-w-0 flex-1 overflow-auto p-4">{children}</main>
      </div>
    </div>
  )
}

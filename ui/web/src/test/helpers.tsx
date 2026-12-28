import type { ReactElement } from 'react'
import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { vi } from 'vitest'

/** A route answer: a JSON body (200), an HTTP error, a network failure, or a request that never ends. */
export type Answer = unknown | { __status: number; detail: string } | 'NETWORK' | 'PENDING'

/** Stub fetch by URL prefix (longest prefix wins). Unknown URLs fail like an offline API. */
export function mockApi(routes: Record<string, Answer>) {
  const calls: string[] = []
  const fn = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input)
    calls.push(url)
    const key = Object.keys(routes).filter((k) => url.startsWith(k)).sort((a, b) => b.length - a.length)[0]
    const answer = key === undefined ? 'NETWORK' : routes[key]
    if (answer === 'NETWORK') throw new TypeError('Failed to fetch')
    if (answer === 'PENDING') return new Promise<Response>(() => {})
    if (answer && typeof answer === 'object' && '__status' in (answer as object)) {
      const a = answer as { __status: number; detail: string }
      return new Response(JSON.stringify({ detail: a.detail }), { status: a.__status, headers: { 'Content-Type': 'application/json' } })
    }
    return new Response(JSON.stringify(answer), { status: 200, headers: { 'Content-Type': 'application/json' } })
  })
  vi.stubGlobal('fetch', fn)
  return { fn, calls }
}

export function renderAt(ui: ReactElement, path = '/') {
  return render(<MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>)
}

export function envelope<T>(data: T, label = 'LIVE', extra: Record<string, unknown> = {}) {
  return { label, ok: true, command: 'x', as_of: '2026-12-03T10:00:00+05:30', data, warnings: [], errors: [],
           exit_code: 0, elapsed_ms: 1, cached: false, ...extra }
}

/** Text of an element with section references like "SYSTEM_CAPABILITIES 9.2, 10.7" removed. */
export function withoutDocRefs(text: string) {
  return text.replace(/SYSTEM_CAPABILITIES[\s\d.,/]*/g, '').replace(/\bAlt\+\d/g, '')
}

export const STATUS = envelope({
  version: '0.10.0', mode: 'paper', kill_switch: false, capabilities: ['status', 'clock'], broker: null,
  clock: { now_ist: '2026-12-03T10:00:00+05:30', phase: 'open', day_status: 'trading_day', calendar_status: 'provider',
           minutes_to_close: 330, minutes_to_open: null },
  market_data: { provider: 'upstox', token_present: true, instrument_file: true },
}, 'SYSTEM')

export const VERIFICATION = {
  provider: 'upstox', result: 'passed', kind: 'historical', scope: 'market-data read path',
  not_covered: ['rate limiting', 'live scanning'], started_at: '2026-12-03T11:38:00+05:30',
  completed_at: '2026-12-03T11:46:00+05:30', evidence: 'SYSTEM_CAPABILITIES 9.2',
}

export function marketData(state: string, current: string, verification: unknown = VERIFICATION) {
  return {
    label: 'LIVE', state, provider: 'upstox', token_present: true,
    current_check: { status: current, checked_at: '2026-12-03T10:00:00+05:30', age_seconds: 12, max_age_seconds: 120,
                     cached: false, healthy: current === 'healthy', checks: [], token_expires_at: null, token_type: 'STANDARD', token_expiry: '2026-12-04T03:30:00+05:30', errors: [], warnings: [] },
    last_successful_check_at: current === 'healthy' ? '2026-12-03T10:00:00+05:30' : null,
    historical_verification: verification, note: '',
  }
}

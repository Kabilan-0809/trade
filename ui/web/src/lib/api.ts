import { useCallback, useEffect, useState } from 'react'

/** Data label set by the API. Never inferred in the browser. */
export type DataLabel = 'LIVE' | 'HISTORICAL REPLAY' | 'SYNTHETIC' | 'MOCK' | 'SYSTEM'

/** The Python CLI JSON envelope, passed through by the API with a label. */
export interface Envelope<T = Record<string, unknown>> {
  label: DataLabel
  ok: boolean
  command: string
  as_of?: string
  data: T
  warnings: string[]
  errors: string[]
  exit_code: number
  elapsed_ms: number
  cached: boolean
}

/** A failed API request. status null = no HTTP answer (API offline or network). */
export class ApiFailure extends Error {
  status: number | null
  constructor(message: string, status: number | null) {
    super(message)
    this.status = status
  }
}

export interface ApiState<T> {
  data: T | null
  error: ApiFailure | null
  loading: boolean
  fetchedAt: Date | null
  reload: () => void
}

export async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, { signal, headers: { Accept: 'application/json' } })
  } catch (e) {
    if (signal?.aborted) throw e
    throw new ApiFailure('the read-only API is not reachable', null)
  }
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`
    try {
      const body = await res.json()
      if (body && typeof body.detail === 'string') detail = body.detail
    } catch {
      /* keep status text */
    }
    throw new ApiFailure(detail, res.status)
  }
  try {
    return (await res.json()) as T
  } catch {
    throw new ApiFailure('the API answer was not valid JSON', res.status)
  }
}

/** GET with optional polling. Failures are shown, never replaced with values. */
export function useApi<T>(path: string | null, pollMs = 0): ApiState<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<ApiFailure | null>(null)
  const [loading, setLoading] = useState(false)
  const [fetchedAt, setFetchedAt] = useState<Date | null>(null)
  const [tick, setTick] = useState(0)
  const reload = useCallback(() => setTick((t) => t + 1), [])
  useEffect(() => {
    if (!path) return
    const ctl = new AbortController()
    setLoading(true)
    getJson<T>(path, ctl.signal)
      .then((d) => {
        setData(d)
        setError(null)
        setFetchedAt(new Date())
      })
      .catch((e: unknown) => {
        if (ctl.signal.aborted) return
        setError(e instanceof ApiFailure ? e : new ApiFailure(e instanceof Error ? e.message : String(e), null))
      })
      .finally(() => {
        if (!ctl.signal.aborted) setLoading(false)
      })
    return () => ctl.abort()
  }, [path, tick])

  useEffect(() => {
    if (!pollMs || !path) return
    const id = window.setInterval(() => setTick((t) => t + 1), pollMs)
    return () => window.clearInterval(id)
  }, [pollMs, path])

  return { data, error, loading, fetchedAt, reload }
}

/** Display-only number formatting (no calculation). */
export function fmt(v: unknown, digits = 2): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return v.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function fmtTime(iso: unknown): string {
  if (typeof iso !== 'string' || !iso) return '—'
  const m = iso.match(/T(\d{2}:\d{2}(:\d{2})?)/)
  return m ? m[1] : iso
}

/** /api/system/market-data: current health check kept apart from the historical verification. */
export interface Verification {
  provider: string; result: string; kind: string; scope: string; not_covered: string[]
  started_at: string; completed_at: string; evidence: string
}
export interface MarketDataStatus {
  label: DataLabel
  state: 'healthy' | 'stale' | 'degraded' | 'unverified'
  provider: string | null
  token_present: boolean | null
  current_check: {
    status: 'healthy' | 'stale' | 'unhealthy' | 'check_failed'
    checked_at: string | null; age_seconds: number | null; max_age_seconds: number; cached: boolean
    healthy: boolean | null; checks: { check: string; ok: boolean; detail: string }[]
    token_expires_at: string | null; token_type: string | null; token_expiry: string | null; errors: string[]; warnings: string[]
  }
  last_successful_check_at: string | null
  historical_verification: Verification | null
  note: string
}

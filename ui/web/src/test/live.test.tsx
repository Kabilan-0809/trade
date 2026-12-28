import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import LiveFeed from '../pages/LiveFeed'
import { envelope, mockApi, renderAt } from './helpers'

const row = (symbol: string, over: Record<string, unknown> = {}) => ({
  key: `NSE_EQ|${symbol}`, symbol, kind: 'equity', available: true, ltp: 1235, cp: 1235.5, change_pct: -0.04,
  bid: 1234.95, ask: 1235.05, vtt: 8660628, ltt: '2026-12-22T15:59:59.051+05:30', recv_age_seconds: 0.4, trade_age_seconds: 75.5,
  last_candle: { minute: '2026-12-22T15:28:00.000+05:30', open: 1, high: 2, low: 0.5, close: 1.5, volume: 10, validation: 'VALIDATED' },
  ...over,
})
const UP = envelope({
  running: true, up: true, status: 'UP', status_since: '2026-12-22T09:14:00.000+05:30', updated_at: '2026-12-22T10:00:00.000+05:30',
  age_seconds: 0.8, reconnects: 1, frames: 120, decode_errors: 0, subscribed: 504, with_data: 2, last_frame_at: '2026-12-22T10:00:00.000+05:30',
  market_info: { segment_status: { NSE_EQ: 'NORMAL_OPEN' } }, candles: { final: 30 },
  universe: { fetched_at: '2026-12-03T00:33:37+05:30', count: 501 },
  rows: [row('RELIANCE'), row('SJVN', { change_pct: 19.98, last_candle: null })],
})

describe('Live Feed', () => {
  it('shows feed state, counters and the screener rows as given by the engine', async () => {
    mockApi({ '/api/live/feed': UP })
    renderAt(<LiveFeed />, '/live')
    expect(await screen.findByText('RELIANCE')).toBeInTheDocument()
    expect(screen.getByText('UP')).toBeInTheDocument()
    expect(screen.getByText('504 / 2')).toBeInTheDocument()
    expect(screen.getByText('NORMAL_OPEN')).toBeInTheDocument()
    expect(screen.getByText('19.98')).toBeInTheDocument()
    expect(screen.getAllByText('0.4')).toHaveLength(2)          // message age and trade age are separate columns
    expect(screen.getAllByText('75.5')).toHaveLength(2)
    await userEvent.type(screen.getByLabelText('Filter symbols'), 'sjv')
    expect(screen.queryByText('RELIANCE')).not.toBeInTheDocument()
    expect(screen.getByText('SJVN')).toBeInTheDocument()
  })

  it('not running: says so and shows no rows or invented values', async () => {
    mockApi({ '/api/live/feed': envelope({ running: false, reason: 'no feed has run' }, 'LIVE', { exit_code: 1 }) })
    renderAt(<LiveFeed />, '/live')
    expect(await screen.findByText('NOT RUNNING')).toBeInTheDocument()
    expect(screen.getByTestId('unavailable')).toHaveTextContent('No live data')
  })

  it('API failure shows the error', async () => {
    mockApi({ '/api/live/feed': 'NETWORK' })
    renderAt(<LiveFeed />, '/live')
    expect(await screen.findByRole('button', { name: /retry/i })).toBeInTheDocument()
  })
})

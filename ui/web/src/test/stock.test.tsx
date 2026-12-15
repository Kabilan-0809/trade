import { describe, expect, it, vi, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route, Routes } from 'react-router-dom'
import StockAnalysis, { seriesToOverlays, type IndicatorSeries } from '../pages/StockAnalysis'
import { toLineData } from '../components/CandleChart'
import { envelope, mockApi, renderAt } from './helpers'

// jsdom has no canvas: record what the page asks the chart library to draw.
const chartLog = vi.hoisted(() => ({ series: [] as { type: string; options: Record<string, unknown>; data: unknown[]; applied: Record<string, unknown>[] }[] }))
vi.mock('lightweight-charts', () => {
  const makeSeries = (type: string, options: Record<string, unknown>) => {
    const rec = { type, options, data: [] as unknown[], applied: [] as Record<string, unknown>[] }
    chartLog.series.push(rec)
    return {
      setData: (d: unknown[]) => { rec.data = d },
      applyOptions: (o: Record<string, unknown>) => { rec.applied.push(o) },
      priceScale: () => ({ applyOptions: () => {} }),
    }
  }
  return {
    CandlestickSeries: 'Candlestick', HistogramSeries: 'Histogram', LineSeries: 'Line', ColorType: { Solid: 0 },
    createChart: () => ({
      addSeries: (type: string, options: Record<string, unknown>) => makeSeries(type, options),
      timeScale: () => ({ fitContent: () => {} }),
      remove: () => {},
    }),
  }
})

beforeEach(() => { chartLog.series = [] })
const lines = () => chartLog.series.filter((s) => s.type === 'Line')

const CANDLES = ['09:15', '09:20', '09:25'].map((t, i) => ({
  start: `2026-12-03T${t}:00+05:30`, open: 100 + i, high: 101 + i, low: 99 + i, close: 100.5 + i, volume: 1000, complete: true,
}))
const CANDLE_DATA = { label: 'RELIANCE', instrument_key: 'NSE_EQ|INE002A01018', interval_minutes: 5, count: 3, candles: CANDLES,
  freshness: { status: 'fresh', expected_complete: 3, have_complete: 3, missing_starts: [], last_complete_start: '2026-12-03T09:25:00+05:30' } }
const v = (value: number) => ({ status: 'valid', value })
const bad = (status: string, detail = 'x') => ({ status, value: null, detail })

const SERIES: IndicatorSeries = {
  as_of: '2026-12-03T09:30+05:30', session: '2026-12-03', interval_minutes: 5, indicator_names: ['ema_9', 'ema_21', 'vwap'],
  warmup_bars_before_session: 750, excluded_incomplete_or_future: 0, points_total: 4, points_missing_bar: 1,
  valid_points: { ema_9: 2, ema_21: 0, vwap: 2 },
  points: [
    { time: '2026-12-03T09:15+05:30', bar: 'present', ema_9: v(100.11), ema_21: bad('unsettled', 'seed weight 0.3 > 0.01'), vwap: v(100.2) },
    { time: '2026-12-03T09:20+05:30', bar: 'present', ema_9: v(100.33), ema_21: bad('unsettled', 'seed weight 0.2 > 0.01'), vwap: v(100.4) },
    { time: '2026-12-03T09:25+05:30', bar: 'missing', ema_9: bad('missing_bar'), ema_21: bad('missing_bar'), vwap: bad('missing_bar') },
    { time: '2026-12-03T09:30+05:30', bar: 'present', ema_9: bad('gaps_in_window', '1 missing'), ema_21: bad('gaps_in_window', '1 missing'), vwap: bad('gaps_in_window', '1 missing') },
  ],
}
function seriesEnv(series: IndicatorSeries | undefined, label = 'LIVE', provider = 'upstox') {
  return envelope({ provider, results: [{ label: 'RELIANCE', instrument_key: 'NSE_EQ|INE002A01018', window: { status: 'complete', problems: [] },
                                         ...(series ? { series } : {}) }] }, label)
}
function api(over: Record<string, unknown> = {}, label = 'LIVE') {
  return mockApi({
    '/api/stock/candles': envelope(CANDLE_DATA, label),
    '/api/stock/indicators?': envelope({ results: [] }, label),
    '/api/stock/indicator-series': seriesEnv(SERIES, label),
    ...over,
  })
}
const page = (path = '/stock') => renderAt(<Routes><Route path="/stock" element={<StockAnalysis />} /></Routes>, path)

describe('series to chart lines (no calculation)', () => {
  it('uses only valid Python values; anything else is a gap', () => {
    const [ema9, ema21, vwap] = seriesToOverlays(SERIES)
    expect(ema9.points.map((p) => p.value)).toEqual([100.11, 100.33, null, null])
    expect(ema21.points.every((p) => p.value === null)).toBe(true)
    expect(vwap.label).toBe('VWAP')
    const data = toLineData(ema9.points)
    expect(data[0]).toEqual({ time: Date.UTC(2026, 11, 3, 9, 15) / 1000, value: 100.11 })
    expect(data[2]).toEqual({ time: Date.UTC(2026, 11, 3, 9, 25) / 1000 })      // whitespace: line breaks
    expect('value' in data[3]).toBe(false)
  })

  it('a number with a non-valid status is never drawn', () => {
    const odd = { ...SERIES, points: [{ ...SERIES.points[0], ema_21: { status: 'unsettled', value: 99.9 } }] }
    expect(seriesToOverlays(odd)[1].points[0].value).toBeNull()
  })
})

describe('Stock Analysis chart', () => {
  it('draws candles plus three overlay lines with gaps where values are missing', async () => {
    api()
    page()
    await waitFor(() => expect(lines()).toHaveLength(3))
    expect(chartLog.series.find((s) => s.type === 'Candlestick')!.data).toHaveLength(3)
    const [ema9, ema21, vwap] = lines()
    expect(ema9.data.filter((d) => 'value' in (d as object))).toHaveLength(2)
    expect(ema9.data).toHaveLength(4)
    expect(ema21.data.every((d) => !('value' in (d as object)))).toBe(true)     // never valid: no line at all
    expect(vwap.options.color).not.toBe(ema9.options.color)
    expect(lines().every((l) => l.options.visible === true)).toBe(true)
  })

  it('legend toggles hide and show a line without redrawing the others', async () => {
    api()
    page()
    const legend = await screen.findByTestId('chart-legend')
    const vwapBtn = await within(legend).findByRole('button', { name: /VWAP/ })
    expect(vwapBtn).toHaveAttribute('aria-pressed', 'true')
    expect(within(legend).getAllByRole('button')).toHaveLength(3)
    await userEvent.click(vwapBtn)
    expect(vwapBtn).toHaveAttribute('aria-pressed', 'false')
    expect(lines()[2].applied.at(-1)).toEqual({ visible: false })
    expect(lines()[0].applied.at(-1)).toEqual({ visible: true })
    await userEvent.click(vwapBtn)
    expect(lines()[2].applied.at(-1)).toEqual({ visible: true })
  })

  it('shows missing and invalid values honestly', async () => {
    api()
    page()
    const legend = await screen.findByTestId('chart-legend')
    await waitFor(() => expect(within(legend).getByRole('button', { name: /EMA 21/ })).toHaveTextContent('gaps in window'))
    expect(within(legend).getByRole('button', { name: /EMA 21/ })).toHaveTextContent('0/4 valid')
    const status = screen.getByTestId('series-status')
    expect(status).toHaveTextContent('4 intervals · 1 without a bar')
    expect(status).toHaveTextContent('gaps_in_window: 1 missing')
    expect(status).toHaveTextContent('750 bars from earlier sessions')
  })

  it('an empty series (no complete interval yet) is explained', async () => {
    api({ '/api/stock/indicator-series': seriesEnv({ ...SERIES, points: [], points_total: 0, points_missing_bar: 0,
                                                     valid_points: { ema_9: 0, ema_21: 0, vwap: 0 } }) })
    page()
    expect(await screen.findByText('No interval of this session is complete yet.')).toBeInTheDocument()
    await waitFor(() => expect(lines()).toHaveLength(3))
    expect(lines().every((l) => l.data.length === 0)).toBe(true)
  })

  it('series API failure: candles stay, no lines, error with retry', async () => {
    api({ '/api/stock/indicator-series': 'NETWORK' })
    page()
    const legend = await screen.findByTestId('chart-legend')
    await waitFor(() => expect(legend).toHaveTextContent('Indicator lines unavailable: API offline'))
    expect(lines()).toHaveLength(0)
    expect(chartLog.series.find((s) => s.type === 'Candlestick')!.data).toHaveLength(3)
    const panel = screen.getByRole('region', { name: 'Indicator series · per bar' })
    expect(within(panel).getByRole('alert')).toHaveTextContent('API offline')
    expect(within(panel).getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('engine refusal (no series in the answer) is shown, not drawn', async () => {
    api({ '/api/stock/indicator-series': { ...envelope({}, 'LIVE'), ok: false, exit_code: 2, errors: ['IndicatorInputError: bars not strictly increasing'] } })
    page()
    expect(await screen.findByText(/Indicator lines unavailable: IndicatorInputError/)).toBeInTheDocument()
    expect(lines()).toHaveLength(0)
  })

  it('loading states', async () => {
    api({ '/api/stock/indicator-series': 'PENDING' })
    page()
    expect(await screen.findByText('Loading indicator lines…')).toBeInTheDocument()
    expect(screen.getByText('Loading indicator series…')).toBeInTheDocument()
  })
})

describe('data source labels', () => {
  it('historical replay is labelled and requested as replay, never live', async () => {
    const { calls } = api({}, 'HISTORICAL REPLAY')
    page('/stock?symbol=RELIANCE&source=replay&date=2026-12-02')
    await waitFor(() => expect(lines()).toHaveLength(3))
    const labels = screen.getAllByTestId('data-badge').map((b) => b.getAttribute('data-label'))
    expect(new Set(labels)).toEqual(new Set(['HISTORICAL REPLAY']))
    expect(screen.getByText(/not live/)).toBeInTheDocument()
    expect(screen.getByRole('region', { name: /RELIANCE · 5 min · 2026-12-02/ })).toBeInTheDocument()
    expect(calls.some((u) => u.startsWith('/api/stock/indicator-series?symbol=RELIANCE&source=replay&date=2026-12-02'))).toBe(true)
  })

  it('synthetic data is labelled as not NSE data', async () => {
    api({}, 'SYNTHETIC')
    page('/stock?symbol=SYN-TREND-UP&source=synthetic&date=2026-11-27&dataset=demo')
    await waitFor(() => expect(lines()).toHaveLength(3))
    expect(screen.getAllByText('SYNTHETIC · NOT NSE DATA').length).toBeGreaterThanOrEqual(3)
    expect(screen.getByText(/not NSE data/)).toBeInTheDocument()
    expect(screen.queryByText(/^LIVE$/)).toBeNull()
  })

  it('a label mismatch between candles and series is flagged', async () => {
    api({ '/api/stock/indicator-series': seriesEnv(SERIES, 'SYNTHETIC') })
    page()
    expect(await screen.findByText('label mismatch: candles LIVE, series SYNTHETIC')).toBeInTheDocument()
  })

  it('replay without a date asks for one and requests nothing', async () => {
    const { calls } = api()
    page('/stock?source=replay')
    expect(await screen.findByText('Choose a session')).toBeInTheDocument()
    expect(calls.filter((u) => u.startsWith('/api/stock'))).toEqual([])
  })
})

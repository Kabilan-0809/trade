import { useEffect, useRef } from 'react'
import {
  CandlestickSeries, ColorType, HistogramSeries, LineSeries, createChart,
  type IChartApi, type ISeriesApi, type LineData, type UTCTimestamp, type WhitespaceData,
} from 'lightweight-charts'

export interface Candle {
  start: string; open: number; high: number; low: number; close: number; volume: number; complete: boolean
}

/** One overlay line: values exactly as Python returned them; null = no value at that bar. */
export interface OverlayLine {
  key: string
  label: string
  color: string
  points: { time: string; value: number | null }[]
}

// IST wall-clock seconds so the time axis reads in IST (the chart has no zones).
export function istSeconds(iso: string): UTCTimestamp {
  const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?/)
  if (!m) return 0 as UTCTimestamp
  return (Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] ?? 0)) / 1000) as UTCTimestamp
}

/** Line data with a whitespace point wherever Python gave no value, so the line breaks there. */
export function toLineData(points: OverlayLine['points']): (LineData | WhitespaceData)[] {
  return points.map((p) => (typeof p.value === 'number' && Number.isFinite(p.value)
    ? { time: istSeconds(p.time), value: p.value }
    : { time: istSeconds(p.time) }))
}

/** Candles exactly as Python returned them (forming bars grey), with optional overlay lines. */
export function CandleChart({ candles, overlays = [], hidden = [], height = 400 }: {
  candles: Candle[]; overlays?: OverlayLine[]; hidden?: string[]; height?: number
}) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const linesRef = useRef<Map<string, ISeriesApi<'Line'>>>(new Map())

  useEffect(() => {
    if (!ref.current) return
    const chart = createChart(ref.current, {
      height,
      layout: { background: { type: ColorType.Solid, color: '#0e1217' }, textColor: '#7b8794', fontSize: 11 },
      grid: { vertLines: { color: '#161d25' }, horzLines: { color: '#161d25' } },
      rightPriceScale: { borderColor: '#1f2832' },
      timeScale: { borderColor: '#1f2832', timeVisible: true, secondsVisible: false },
      crosshair: { mode: 0 },
      autoSize: true,
    })
    chartRef.current = chart
    const price = chart.addSeries(CandlestickSeries, {
      upColor: '#19c37d', downColor: '#ff4d4f', borderVisible: false,
      wickUpColor: '#19c37d', wickDownColor: '#ff4d4f',
    })
    const vol = chart.addSeries(HistogramSeries, { priceFormat: { type: 'volume' }, priceScaleId: '' })
    vol.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } })
    price.setData(candles.map((c) => ({
      time: istSeconds(c.start), open: c.open, high: c.high, low: c.low, close: c.close,
      ...(c.complete ? {} : { color: '#5b6672', wickColor: '#5b6672' }),
    })))
    vol.setData(candles.map((c) => ({
      time: istSeconds(c.start), value: c.volume,
      color: !c.complete ? '#3a434d' : c.close >= c.open ? 'rgba(25,195,125,0.45)' : 'rgba(255,77,79,0.45)',
    })))
    const lines = new Map<string, ISeriesApi<'Line'>>()
    for (const o of overlays) {
      const s = chart.addSeries(LineSeries, {
        color: o.color, lineWidth: 2, priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: true, title: '', visible: !hidden.includes(o.key),
      })
      s.setData(toLineData(o.points))
      lines.set(o.key, s)
    }
    linesRef.current = lines
    chart.timeScale().fitContent()
    return () => { chart.remove(); chartRef.current = null; linesRef.current = new Map() }
    // `hidden` is applied by the effect below without rebuilding the chart
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [candles, overlays, height])

  useEffect(() => {
    for (const [key, s] of linesRef.current) s.applyOptions({ visible: !hidden.includes(key) })
  }, [hidden])

  return <div ref={ref} data-testid="candle-chart" className="w-full" style={{ height }} />
}

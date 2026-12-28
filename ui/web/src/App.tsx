import { lazy, Suspense } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { Layout } from './components/Layout'
import { Loading } from './components/ui'

// Route-level code splitting: the chart library loads only with Stock Analysis,
// the table library only with the Scanner.
const MarketOverview = lazy(() => import('./pages/MarketOverview'))
const Scanner = lazy(() => import('./pages/Scanner'))
const LiveFeed = lazy(() => import('./pages/LiveFeed'))
const StockAnalysis = lazy(() => import('./pages/StockAnalysis'))
const SystemHealth = lazy(() => import('./pages/SystemHealth'))
const other = () => import('./pages/Other')
const BacktestingLab = lazy(() => other().then((m) => ({ default: m.BacktestingLab })))
const Portfolio = lazy(() => other().then((m) => ({ default: m.Portfolio })))
const RiskControl = lazy(() => other().then((m) => ({ default: m.RiskControl })))
const AIControlCentre = lazy(() => other().then((m) => ({ default: m.AIControlCentre })))
const Settings = lazy(() => other().then((m) => ({ default: m.Settings })))

export function AppRoutes() {
  return (
    <Layout>
      <Suspense fallback={<Loading what="page" />}>
        <Routes>
          <Route path="/" element={<MarketOverview />} />
          <Route path="/live" element={<LiveFeed />} />
          <Route path="/scanner" element={<Scanner />} />
          <Route path="/stock" element={<StockAnalysis />} />
          <Route path="/backtest" element={<BacktestingLab />} />
          <Route path="/portfolio" element={<Portfolio />} />
          <Route path="/risk" element={<RiskControl />} />
          <Route path="/ai" element={<AIControlCentre />} />
          <Route path="/health" element={<SystemHealth />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="*" element={<MarketOverview />} />
        </Routes>
      </Suspense>
    </Layout>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <AppRoutes />
    </BrowserRouter>
  )
}

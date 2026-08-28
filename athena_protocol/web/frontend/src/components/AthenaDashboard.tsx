import React, { useState, useEffect } from 'react'
import ConfigPanel from './ConfigPanel'
import PerformanceCards from './PerformanceCards'
import EquityCurveChart from './EquityCurveChart'
import ExitReasonPie from './ExitReasonPie'
import TradesTable from './TradesTable'
import LogViewer from './LogViewer'
import LearningStatus from './LearningStatus'
import LiveDashboard from './LiveDashboard'
import VixBBChart from './VixBBChart'
import HoldingsPanel from './HoldingsPanel'
import ParamsEditor from './ParamsEditor'
import { getConfigDefaults, healthCheck } from '../api'
import { useLiveSocket } from '../hooks/useLiveSocket'

type Tab = 'live' | 'chart' | 'holdings' | 'params' | 'backtest' | 'learning'

const TABS: { id: Tab; label: string; accentClass: string }[] = [
  { id: 'live',      label: 'Live',         accentClass: 'border-green-500 text-green-400' },
  { id: 'chart',     label: 'VIX Chart',    accentClass: 'border-yellow-500 text-yellow-400' },
  { id: 'holdings',  label: 'Holdings',     accentClass: 'border-blue-400 text-blue-400' },
  { id: 'params',    label: 'Parameters',   accentClass: 'border-orange-500 text-orange-400' },
  { id: 'backtest',  label: 'Backtest',     accentClass: 'border-blue-500 text-blue-400' },
  { id: 'learning',  label: 'Learning',     accentClass: 'border-purple-500 text-purple-400' },
]

export default function AthenaDashboard() {
  const [activeTab, setActiveTab] = useState<Tab>('live')
  const [configDefaults, setConfigDefaults] = useState<any>(null)
  const [configError, setConfigError] = useState(false)
  const [apiHealthy, setApiHealthy] = useState(false)
  const [backtest, setBacktest] = useState<any>(null)
  const [learning, setLearning] = useState<any>(null)

  const { connected: wsConnected } = useLiveSocket()

  useEffect(() => {
    const init = async () => {
      try {
        const health = await healthCheck()
        setApiHealthy(health.status === 'healthy')
        const defaults = await getConfigDefaults()
        setConfigDefaults(defaults)
      } catch {
        setApiHealthy(false)
        setConfigError(true)
      }
    }
    init()
  }, [])

  return (
    <div className="min-h-screen bg-gray-900 text-white">
      {/* Header */}
      <header className="bg-gray-800 border-b border-gray-700 px-6 py-4">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-2xl font-bold text-white tracking-tight">ATHENA COMMAND CENTER</h1>
            <p className="text-gray-400 text-xs mt-0.5">VIX Mean-Reversion — Live Dashboard & Controls</p>
          </div>
          <div className="flex items-center gap-5 text-xs">
            <div>
              WS:{' '}
              <span className={wsConnected ? 'text-green-400 font-semibold' : 'text-red-400'}>
                {wsConnected ? '● Live' : '○ Off'}
              </span>
            </div>
            <div>
              API:{' '}
              <span className={apiHealthy ? 'text-green-400 font-semibold' : 'text-red-400'}>
                {apiHealthy ? '✓ Up' : '✗ Down'}
              </span>
            </div>
          </div>
        </div>
      </header>

      {/* Tab nav */}
      <div className="bg-gray-800 border-b border-gray-700 px-6">
        <div className="flex gap-0 overflow-x-auto">
          {TABS.map(tab => {
            const inactive = 'border-transparent text-gray-400 hover:text-white'
            const active = tab.accentClass
            const needsConfig = tab.id === 'backtest' || tab.id === 'learning'
            return (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id)}
                disabled={needsConfig && configError && !configDefaults}
                className={`px-4 py-3 font-semibold border-b-2 transition whitespace-nowrap text-sm
                  ${activeTab === tab.id ? active : inactive}
                  ${needsConfig && configError && !configDefaults ? 'opacity-40 cursor-not-allowed' : ''}`}
              >
                {tab.label}
              </button>
            )
          })}
        </div>
      </div>

      {/* Content */}
      <div className="p-6">
        {activeTab === 'live' && <LiveDashboard />}

        {activeTab === 'chart' && <VixBBChart />}

        {activeTab === 'holdings' && <HoldingsPanel />}

        {activeTab === 'params' && <ParamsEditor />}

        {activeTab === 'backtest' && (
          configDefaults ? (
            <div className="space-y-6">
              <div className="grid grid-cols-3 gap-6">
                <ConfigPanel
                  defaults={configDefaults}
                  onBacktestStart={(result: any) => setBacktest(result)}
                />
                <div className="col-span-2">
                  <PerformanceCards backtest={backtest} />
                </div>
              </div>
              {backtest?.results ? (
                <EquityCurveChart results={backtest.results} />
              ) : (
                <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
                  <p className="text-gray-400 text-center py-12">Run a backtest to see the equity curve</p>
                </div>
              )}
              {backtest?.results && <ExitReasonPie results={backtest.results} />}
              {backtest?.results && <TradesTable trades={backtest.results.trades} />}
              {backtest && (
                <LogViewer backtest={backtest} onResultsReady={(r: any) => setBacktest(r)} />
              )}
            </div>
          ) : (
            <div className="bg-gray-800 rounded-lg p-8 border border-gray-700 text-center">
              <p className="text-gray-400">
                {configError
                  ? 'Backtest API unavailable — check that athena_api.py is running and brain modules are importable.'
                  : 'Loading backtest config…'}
              </p>
            </div>
          )
        )}

        {activeTab === 'learning' && (
          configDefaults ? (
            <LearningStatus onLearningStart={(result: any) => setLearning(result)} />
          ) : (
            <div className="bg-gray-800 rounded-lg p-8 border border-gray-700 text-center">
              <p className="text-gray-400">
                {configError ? 'Backtest API unavailable.' : 'Loading…'}
              </p>
            </div>
          )
        )}
      </div>
    </div>
  )
}

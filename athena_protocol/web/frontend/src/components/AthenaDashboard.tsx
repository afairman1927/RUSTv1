import React, { useState, useEffect } from 'react'
import ConfigPanel from './ConfigPanel'
import PerformanceCards from './PerformanceCards'
import EquityCurveChart from './EquityCurveChart'
import ExitReasonPie from './ExitReasonPie'
import TradesTable from './TradesTable'
import LogViewer from './LogViewer'
import LearningStatus from './LearningStatus'
import { getConfigDefaults, healthCheck } from '../api'

export default function AthenaDashboard() {
  const [activeTab, setActiveTab] = useState<'backtest' | 'learning'>('backtest')
  const [configDefaults, setConfigDefaults] = useState<any>(null)
  const [apiHealthy, setApiHealthy] = useState(false)
  const [backtest, setBacktest] = useState<any>(null)
  const [learning, setLearning] = useState<any>(null)

  useEffect(() => {
    // Check API health and load defaults
    const init = async () => {
      try {
        const health = await healthCheck()
        setApiHealthy(health.status === 'healthy')

        const defaults = await getConfigDefaults()
        setConfigDefaults(defaults)
      } catch (err) {
        console.error('Failed to initialize dashboard:', err)
        setApiHealthy(false)
      }
    }

    init()
  }, [])

  if (!configDefaults) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-gray-900">
        <div className="text-white text-xl">Loading Athena Command Center...</div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-gray-900 text-white">
      {/* Header */}
      <header className="bg-gray-800 border-b border-gray-700 p-6">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-3xl font-bold text-white">
              ATHENA COMMAND CENTER
            </h1>
            <p className="text-gray-400 text-sm mt-1">
              VIX Mean-Reversion Backtest & Learning Engine
            </p>
          </div>
          <div className="flex items-center gap-4">
            <div className="text-sm">
              API Status:{' '}
              <span
                className={
                  apiHealthy ? 'text-green-400 font-semibold' : 'text-red-400'
                }
              >
                {apiHealthy ? '✓ Connected' : '✗ Offline'}
              </span>
            </div>
          </div>
        </div>
      </header>

      {/* Tab Navigation */}
      <div className="bg-gray-800 border-b border-gray-700 px-6">
        <div className="flex gap-4">
          <button
            onClick={() => setActiveTab('backtest')}
            className={`px-4 py-3 font-semibold border-b-2 transition ${
              activeTab === 'backtest'
                ? 'border-blue-500 text-blue-400'
                : 'border-transparent text-gray-400 hover:text-white'
            }`}
          >
            Backtest Dashboard
          </button>
          <button
            onClick={() => setActiveTab('learning')}
            className={`px-4 py-3 font-semibold border-b-2 transition ${
              activeTab === 'learning'
                ? 'border-green-500 text-green-400'
                : 'border-transparent text-gray-400 hover:text-white'
            }`}
          >
            Learning Engine
          </button>
        </div>
      </div>

      {/* Main Content */}
      <div className="p-6">
        {activeTab === 'backtest' ? (
          <div className="space-y-6">
            {/* Top Row: Config Panel + Performance Cards */}
            <div className="grid grid-cols-3 gap-6">
              <ConfigPanel
                defaults={configDefaults}
                onBacktestStart={(result) => setBacktest(result)}
              />
              <div className="col-span-2">
                <PerformanceCards backtest={backtest} />
              </div>
            </div>

            {/* Equity Curve */}
            {backtest && backtest.results ? (
              <EquityCurveChart results={backtest.results} />
            ) : (
              <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
                <p className="text-gray-400 text-center py-12">
                  Run a backtest to see the equity curve
                </p>
              </div>
            )}

            {/* Exit Reason Breakdown */}
            {backtest && backtest.results ? (
              <ExitReasonPie results={backtest.results} />
            ) : null}

            {/* Trades Table */}
            {backtest && backtest.results ? (
              <TradesTable trades={backtest.results.trades} />
            ) : null}

            {/* Logs */}
            {backtest ? (
              <LogViewer
                backtest={backtest}
                onResultsReady={(result) => setBacktest(result)}
              />
            ) : null}
          </div>
        ) : (
          <LearningStatus onLearningStart={(result) => setLearning(result)} />
        )}
      </div>
    </div>
  )
}

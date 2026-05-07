import React, { useState, useEffect } from 'react'
import { runBacktest, BacktestRequest } from '../api'

interface ConfigPanelProps {
  defaults: any
  onBacktestStart: (result: any) => void
}

export default function ConfigPanel({ defaults, onBacktestStart }: ConfigPanelProps) {
  const [startDate, setStartDate] = useState('2026-03-01')
  const [endDate, setEndDate] = useState('2026-05-06')
  const [mode, setMode] = useState<'single' | 'grid_search'>('single')
  const [useGpu, setUseGpu] = useState(false)
  const [selectedTickers, setSelectedTickers] = useState<string[]>(['VIX', 'SPX'])
  const [loading, setLoading] = useState(false)

  const handleRunBacktest = async () => {
    setLoading(true)
    try {
      const request: BacktestRequest = {
        start_date: startDate,
        end_date: endDate,
        mode,
        tickers: selectedTickers,
        use_gpu: useGpu,
      }

      const result = await runBacktest(request)
      onBacktestStart(result)
    } catch (error) {
      console.error('Failed to run backtest:', error)
    } finally {
      setLoading(false)
    }
  }

  const toggleTicker = (ticker: string) => {
    setSelectedTickers((prev) =>
      prev.includes(ticker)
        ? prev.filter((t) => t !== ticker)
        : [...prev, ticker]
    )
  }

  return (
    <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
      <h2 className="text-xl font-bold mb-6 flex items-center gap-2">
        <span className="text-2xl">⚙️</span>
        Configuration Panel
      </h2>

      <div className="space-y-4">
        {/* Date Inputs */}
        <div>
          <label className="block text-sm font-semibold mb-2 text-gray-300">
            Start Date
          </label>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white"
          />
        </div>

        <div>
          <label className="block text-sm font-semibold mb-2 text-gray-300">
            End Date
          </label>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white"
          />
        </div>

        {/* Mode Selection */}
        <div>
          <label className="block text-sm font-semibold mb-2 text-gray-300">
            Mode
          </label>
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value as 'single' | 'grid_search')}
            className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white"
          >
            <option value="single">Single Backtest</option>
            <option value="grid_search">Grid Search</option>
          </select>
        </div>

        {/* Ticker Selection */}
        <div>
          <label className="block text-sm font-semibold mb-2 text-gray-300">
            Tickers
          </label>
          <div className="space-y-2">
            {['VIX', 'SPX', 'VX'].map((ticker) => (
              <label key={ticker} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={selectedTickers.includes(ticker)}
                  onChange={() => toggleTicker(ticker)}
                  className="w-4 h-4 bg-gray-700 border-gray-600 rounded"
                />
                <span className="text-sm text-gray-300">{ticker}</span>
              </label>
            ))}
          </div>
        </div>

        {/* GPU Toggle */}
        <div className="flex items-center gap-3 pt-2">
          <input
            type="checkbox"
            id="gpu-toggle"
            checked={useGpu}
            onChange={(e) => setUseGpu(e.target.checked)}
            className="w-4 h-4 bg-gray-700 border-gray-600 rounded"
          />
          <label htmlFor="gpu-toggle" className="text-sm text-gray-300">
            Enable GPU Acceleration
          </label>
        </div>

        {/* Action Buttons */}
        <button
          onClick={handleRunBacktest}
          disabled={loading}
          className="w-full mt-6 bg-blue-600 hover:bg-blue-700 disabled:bg-gray-600 text-white font-semibold py-2 px-4 rounded transition"
        >
          {loading ? 'Running...' : '▶ Run Backtest'}
        </button>
      </div>
    </div>
  )
}

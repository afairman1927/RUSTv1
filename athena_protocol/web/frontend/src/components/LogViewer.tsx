import React, { useEffect, useState, useRef } from 'react'
import { getBacktestResults } from '../api'

interface LogViewerProps {
  backtest: any
  onResultsReady?: (results: any) => void
}

export default function LogViewer({ backtest, onResultsReady }: LogViewerProps) {
  const [logs, setLogs] = useState<string[]>([])
  const [progress, setProgress] = useState(0)
  const [status, setStatus] = useState<string>('queued')
  const logEndRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!backtest?.run_id) return

    const runId = backtest.run_id
    const logEntries: string[] = [
      `[${new Date().toLocaleTimeString()}] Backtest submitted: ${runId}`,
      `[${new Date().toLocaleTimeString()}] Status: queued`,
    ]
    setLogs([...logEntries])

    const pollInterval = setInterval(async () => {
      try {
        const result = await getBacktestResults(runId)

        if (result.status === 'running') {
          const pct = ((result.progress || 0) * 100).toFixed(0)
          setProgress(result.progress ? result.progress * 100 : 0)
          setStatus('running')
          logEntries.push(
            `[${new Date().toLocaleTimeString()}] Running... ${pct}% ${result.message || ''}`
          )
          setLogs([...logEntries])
        } else if (result.status === 'completed') {
          setProgress(100)
          setStatus('completed')
          logEntries.push(
            `[${new Date().toLocaleTimeString()}] Backtest completed!`
          )
          if (result.results) {
            const s = result.results.summary || {}
            logEntries.push(
              `[${new Date().toLocaleTimeString()}] Total trades: ${s.total_trades || 0}`
            )
            logEntries.push(
              `[${new Date().toLocaleTimeString()}] Win rate: ${(s.win_rate || 0).toFixed(1)}%`
            )
            logEntries.push(
              `[${new Date().toLocaleTimeString()}] Total P&L: $${(s.total_pnl || 0).toFixed(2)}`
            )
          }
          setLogs([...logEntries])
          clearInterval(pollInterval)
          if (onResultsReady && result.results) {
            onResultsReady(result)
          }
        } else if (result.status === 'failed') {
          setStatus('failed')
          logEntries.push(
            `[${new Date().toLocaleTimeString()}] FAILED: ${result.message || 'Unknown error'}`
          )
          setLogs([...logEntries])
          clearInterval(pollInterval)
        }
      } catch (error: any) {
        logEntries.push(
          `[${new Date().toLocaleTimeString()}] Error polling status: ${error.message}`
        )
        setLogs([...logEntries])
      }
    }, 3000)

    return () => clearInterval(pollInterval)
  }, [backtest?.run_id])

  useEffect(() => {
    logEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [logs])

  const statusColor = status === 'completed' ? 'text-green-400' : status === 'failed' ? 'text-red-400' : 'text-yellow-400'

  return (
    <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
      <h2 className="text-xl font-bold mb-4 flex items-center gap-2">
        <span className="text-2xl">📝</span>
        Execution Logs
        <span className={`text-sm font-normal ml-auto ${statusColor}`}>
          {status.toUpperCase()}
        </span>
      </h2>

      {/* Progress Bar */}
      {status !== 'completed' && status !== 'failed' && (
        <div className="mb-4">
          <div className="w-full bg-gray-700 rounded-full h-2">
            <div
              className="bg-blue-500 h-2 rounded-full transition-all duration-300"
              style={{ width: `${progress}%` }}
            ></div>
          </div>
          <p className="text-xs text-gray-400 mt-1">{progress.toFixed(0)}%</p>
        </div>
      )}

      {/* Log Terminal */}
      <div className="bg-gray-900 rounded border border-gray-700 p-4 font-mono text-sm text-gray-300 space-y-1 max-h-64 overflow-y-auto">
        {logs.length === 0 ? (
          <p className="text-gray-500">Waiting for logs...</p>
        ) : (
          logs.map((log, idx) => (
            <div key={idx} className={log.includes('FAILED') ? 'text-red-400' : log.includes('completed') ? 'text-green-400' : 'text-gray-400'}>
              {log}
            </div>
          ))
        )}
        <div ref={logEndRef} />
      </div>

      {status === 'completed' && (
        <div className="mt-4 p-3 bg-green-900 border border-green-700 rounded text-green-300 text-sm">
          Backtest execution completed successfully
        </div>
      )}

      {status === 'failed' && (
        <div className="mt-4 p-3 bg-red-900 border border-red-700 rounded text-red-300 text-sm">
          Backtest failed. Check that IB Gateway is running and historical data is available.
        </div>
      )}
    </div>
  )
}

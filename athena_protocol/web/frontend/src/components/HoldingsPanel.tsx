import React, { useEffect, useState } from 'react'
import { useLiveSocket } from '../hooks/useLiveSocket'
import { getLiveTrades } from '../api'

interface Trade {
  entry_timestamp?: string
  exit_timestamp?: string
  session?: string
  side?: string
  strike?: number
  expiry?: string
  entry_vix?: number
  exit_vix?: number
  entry_zscore?: number
  entry_premium?: number
  exit_premium?: number
  premium_pnl?: number
  pnl_vix?: number
  held_min?: number
  reason?: string
  entry_regime?: string
}

function formatTime(iso?: string): string {
  if (!iso) return '—'
  try {
    return new Date(iso).toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' })
  } catch { return iso }
}

export default function HoldingsPanel() {
  const { payload } = useLiveSocket()
  const { brain } = payload
  const [trades, setTrades] = useState<Trade[]>([])
  const [loadError, setLoadError] = useState(false)

  useEffect(() => {
    const fetchTrades = async () => {
      try {
        const data = await getLiveTrades()
        setTrades(data.trades || [])
        setLoadError(false)
      } catch {
        setLoadError(true)
      }
    }
    fetchTrades()
    const id = setInterval(fetchTrades, 15000)
    return () => clearInterval(id)
  }, [])

  // Today's trades: filter by today's date (ET)
  const todayET = new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' })
  const todayTrades = trades.filter(t => {
    if (!t.entry_timestamp) return false
    try {
      const d = new Date(t.entry_timestamp).toLocaleDateString('en-CA', { timeZone: 'America/New_York' })
      return d === todayET
    } catch { return false }
  })

  const totalPremiumPnl = todayTrades.reduce((sum, t) => sum + (t.premium_pnl ?? 0), 0)
  const totalVixPnl     = todayTrades.reduce((sum, t) => sum + (t.pnl_vix ?? 0), 0)
  const wins            = todayTrades.filter(t => (t.pnl_vix ?? 0) > 0).length
  const winRate         = todayTrades.length > 0 ? Math.round((wins / todayTrades.length) * 100) : null

  return (
    <div className="space-y-6">

      {/* Open positions */}
      <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
        <h3 className="text-sm font-semibold text-gray-300 uppercase tracking-wide mb-3">
          Open Positions ({brain?.positions?.length ?? 0})
        </h3>
        {!brain ? (
          <p className="text-gray-500 text-sm">Brain offline — no live data</p>
        ) : brain.positions.length === 0 ? (
          <p className="text-gray-500 text-sm">No open positions</p>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="text-xs text-gray-500 border-b border-gray-700">
                <th className="text-left pb-2">Side</th>
                <th className="text-right pb-2">Strike</th>
                <th className="text-right pb-2">Expiry</th>
                <th className="text-right pb-2">Entry VIX</th>
                <th className="text-right pb-2">Premium In</th>
                <th className="text-right pb-2">Held</th>
                <th className="text-right pb-2">VIX P&L</th>
                <th className="text-right pb-2">Regime</th>
              </tr>
            </thead>
            <tbody>
              {brain.positions.map((pos, i) => (
                <tr key={i} className="border-b border-gray-700/40">
                  <td className={`py-2 font-bold ${pos.side === 'PUT' ? 'text-red-400' : 'text-green-400'}`}>
                    {pos.side}
                  </td>
                  <td className="text-right font-mono">{pos.strike.toFixed(1)}</td>
                  <td className="text-right font-mono text-gray-400">{pos.expiry}</td>
                  <td className="text-right font-mono">{pos.entry_vix.toFixed(2)}</td>
                  <td className="text-right font-mono text-gray-300">${pos.entry_premium.toFixed(2)}</td>
                  <td className="text-right font-mono">{pos.held_min.toFixed(1)}m</td>
                  <td className={`text-right font-mono font-bold ${pos.pnl_vix >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                    {pos.pnl_vix > 0 ? '+' : ''}{pos.pnl_vix.toFixed(2)}
                  </td>
                  <td className="text-right text-xs text-gray-400">{pos.entry_regime}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Today's summary */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-1">Today's Trades</div>
          <div className="text-2xl font-mono font-bold text-white">{todayTrades.length}</div>
        </div>
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-1">Win Rate</div>
          <div className={`text-2xl font-mono font-bold ${winRate !== null && winRate >= 50 ? 'text-green-400' : 'text-red-400'}`}>
            {winRate !== null ? `${winRate}%` : '—'}
          </div>
          <div className="text-xs text-gray-500 mt-1">{wins} / {todayTrades.length}</div>
        </div>
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-1">VIX P&L (pts)</div>
          <div className={`text-2xl font-mono font-bold ${totalVixPnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {totalVixPnl > 0 ? '+' : ''}{totalVixPnl.toFixed(2)}
          </div>
        </div>
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-1">Premium P&L</div>
          <div className={`text-2xl font-mono font-bold ${totalPremiumPnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
            {totalPremiumPnl >= 0 ? '+' : ''}${totalPremiumPnl.toFixed(2)}
          </div>
        </div>
      </div>

      {/* Today's completed trades */}
      <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-semibold text-gray-300 uppercase tracking-wide">
            Today's Completed Trades ({todayTrades.length})
          </h3>
          {loadError && <span className="text-xs text-red-400">Failed to load trades</span>}
        </div>
        {todayTrades.length === 0 ? (
          <p className="text-gray-500 text-sm">No completed trades today</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm min-w-[700px]">
              <thead>
                <tr className="text-xs text-gray-500 border-b border-gray-700">
                  <th className="text-left pb-2">Entry</th>
                  <th className="text-left pb-2">Exit</th>
                  <th className="text-center pb-2">Side</th>
                  <th className="text-right pb-2">Strike</th>
                  <th className="text-right pb-2">VIX In/Out</th>
                  <th className="text-right pb-2">Held</th>
                  <th className="text-right pb-2">VIX P&L</th>
                  <th className="text-right pb-2">Prem P&L</th>
                  <th className="text-left pb-2 pl-3">Exit Reason</th>
                </tr>
              </thead>
              <tbody>
                {[...todayTrades].reverse().map((t, i) => (
                  <tr key={i} className="border-b border-gray-700/40 hover:bg-gray-700/20">
                    <td className="py-1.5 text-xs text-gray-400 font-mono">{formatTime(t.entry_timestamp)}</td>
                    <td className="text-xs text-gray-400 font-mono">{formatTime(t.exit_timestamp)}</td>
                    <td className={`text-center font-bold text-xs ${t.side === 'PUT' ? 'text-red-400' : 'text-green-400'}`}>
                      {t.side}
                    </td>
                    <td className="text-right font-mono">{t.strike?.toFixed(1) ?? '—'}</td>
                    <td className="text-right font-mono text-gray-300">
                      {t.entry_vix?.toFixed(2)} → {t.exit_vix?.toFixed(2)}
                    </td>
                    <td className="text-right font-mono text-gray-400">{t.held_min?.toFixed(1)}m</td>
                    <td className={`text-right font-mono font-bold ${(t.pnl_vix ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                      {(t.pnl_vix ?? 0) > 0 ? '+' : ''}{t.pnl_vix?.toFixed(2) ?? '—'}
                    </td>
                    <td className={`text-right font-mono font-bold ${(t.premium_pnl ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                      {(t.premium_pnl ?? 0) >= 0 ? '+' : ''}${t.premium_pnl?.toFixed(2) ?? '—'}
                    </td>
                    <td className="pl-3 text-xs text-gray-400 max-w-xs truncate">{t.reason ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* All-time recent trades */}
      {trades.length > todayTrades.length && (
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <h3 className="text-sm font-semibold text-gray-300 uppercase tracking-wide mb-3">
            Recent History (last {Math.min(trades.length, 20)} trades)
          </h3>
          <div className="overflow-x-auto">
            <table className="w-full text-xs min-w-[700px]">
              <thead>
                <tr className="text-gray-500 border-b border-gray-700">
                  <th className="text-left pb-2">Date</th>
                  <th className="text-center pb-2">Side</th>
                  <th className="text-right pb-2">Strike</th>
                  <th className="text-right pb-2">Session</th>
                  <th className="text-right pb-2">VIX P&L</th>
                  <th className="text-right pb-2">Prem P&L</th>
                  <th className="text-right pb-2">Regime</th>
                </tr>
              </thead>
              <tbody>
                {[...trades].reverse().slice(0, 20).map((t, i) => (
                  <tr key={i} className="border-b border-gray-700/30">
                    <td className="py-1 text-gray-400 font-mono">
                      {t.entry_timestamp ? new Date(t.entry_timestamp).toLocaleDateString('en-US', {
                        month: 'short', day: 'numeric', timeZone: 'America/New_York'
                      }) : '—'}
                    </td>
                    <td className={`text-center font-bold ${t.side === 'PUT' ? 'text-red-400' : 'text-green-400'}`}>
                      {t.side}
                    </td>
                    <td className="text-right font-mono">{t.strike?.toFixed(1) ?? '—'}</td>
                    <td className="text-right text-gray-400">{t.session ?? '—'}</td>
                    <td className={`text-right font-mono font-bold ${(t.pnl_vix ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                      {(t.pnl_vix ?? 0) > 0 ? '+' : ''}{t.pnl_vix?.toFixed(2) ?? '—'}
                    </td>
                    <td className={`text-right font-mono font-bold ${(t.premium_pnl ?? 0) >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                      {(t.premium_pnl ?? 0) >= 0 ? '+' : ''}${t.premium_pnl?.toFixed(2) ?? '—'}
                    </td>
                    <td className="text-right text-gray-500">{t.entry_regime ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

    </div>
  )
}

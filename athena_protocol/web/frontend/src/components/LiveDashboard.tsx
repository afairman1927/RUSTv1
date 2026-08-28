import React, { useEffect, useState } from 'react'
import { useLiveSocket } from '../hooks/useLiveSocket'
import { getLiveProcesses } from '../api'

const BOX_STATE_LABELS: Record<string, { label: string; color: string }> = {
  above_upper: { label: 'BREAK ABOVE — PUT setup', color: 'text-red-400' },
  upper_zone:  { label: 'Upper zone', color: 'text-orange-400' },
  mid:         { label: 'Inside box', color: 'text-gray-300' },
  lower_zone:  { label: 'Lower zone', color: 'text-blue-400' },
  below_lower: { label: 'BREAK BELOW — CALL setup', color: 'text-green-400' },
  no_data:     { label: 'Warming up…', color: 'text-gray-500' },
}

function StatCard({ label, value, sub, valueColor }: {
  label: string; value: string; sub?: string; valueColor?: string
}) {
  return (
    <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
      <div className="text-xs text-gray-400 uppercase tracking-wide mb-1">{label}</div>
      <div className={`text-2xl font-mono font-bold ${valueColor ?? 'text-white'}`}>{value}</div>
      {sub && <div className="text-xs text-gray-500 mt-1">{sub}</div>}
    </div>
  )
}

function ProcessDot({ running }: { running: boolean }) {
  return (
    <span className={`inline-block w-2 h-2 rounded-full mr-2 ${running ? 'bg-green-400' : 'bg-red-500'}`} />
  )
}

export default function LiveDashboard() {
  const { payload, connected } = useLiveSocket()
  const { brain, regime } = payload
  const [processes, setProcesses] = useState<Record<string, any>>({})

  useEffect(() => {
    const fetchProcs = async () => {
      try {
        const data = await getLiveProcesses()
        setProcesses(data.processes || {})
      } catch { /* ignore */ }
    }
    fetchProcs()
    const id = setInterval(fetchProcs, 10000)
    return () => clearInterval(id)
  }, [])

  const brainOnline = !!brain && brain.connected
  const staleMs = brain ? (Date.now() / 1000 - brain.ts) * 1000 : Infinity
  const brainStale = staleMs > 90_000

  const boxInfo = BOX_STATE_LABELS[brain?.box_state ?? 'no_data'] ?? BOX_STATE_LABELS.no_data

  const zColor = !brain ? 'text-gray-400'
    : Math.abs(brain.z_score) > 1.5 ? 'text-red-400'
    : Math.abs(brain.z_score) > 1.0 ? 'text-orange-400'
    : 'text-gray-200'

  const slopeDir = !brain ? '' : brain.slope > 0.03 ? '↑' : brain.slope < -0.03 ? '↓' : '~'
  const contangoLabel = !brain ? '—'
    : brain.contango > 0 ? `+${brain.contango.toFixed(2)} contango`
    : `${brain.contango.toFixed(2)} backwardation`

  return (
    <div className="space-y-6">

      {/* Connection banner */}
      <div className={`rounded-lg px-4 py-2 text-sm font-medium flex items-center gap-3 ${
        connected ? 'bg-green-900/40 border border-green-700 text-green-300'
                  : 'bg-red-900/40 border border-red-700 text-red-300'
      }`}>
        <span className={`w-2 h-2 rounded-full ${connected ? 'bg-green-400 animate-pulse' : 'bg-red-500'}`} />
        {connected
          ? brainOnline
            ? brainStale ? 'Feed connected — brain state STALE (>90s)' : 'Feed connected — brain online'
            : 'Feed connected — brain not running'
          : 'WebSocket disconnected — reconnecting…'}
      </div>

      {/* Main stats grid */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <StatCard
          label="VIX Spot"
          value={brain ? brain.vix.toFixed(2) : '—'}
          sub={brain ? `z = ${brain.z_score > 0 ? '+' : ''}${brain.z_score.toFixed(2)}` : undefined}
          valueColor={brain && brain.vix > 0 ? 'text-yellow-300' : 'text-gray-500'}
        />
        <StatCard
          label="Z-Score"
          value={brain ? `${brain.z_score > 0 ? '+' : ''}${brain.z_score.toFixed(3)}` : '—'}
          sub={brain ? `std mult ${brain.bb_std_mult}σ` : undefined}
          valueColor={zColor}
        />
        <StatCard
          label="VVIX"
          value={brain ? brain.vvix.toFixed(1) : '—'}
          sub={brain ? `VX front ${brain.vx_front.toFixed(2)}` : undefined}
          valueColor={brain && brain.vvix > 100 ? 'text-red-400' : 'text-gray-200'}
        />
        <StatCard
          label="VX Contango"
          value={brain ? (brain.contango > 0 ? '+' : '') + brain.contango.toFixed(2) : '—'}
          sub={contangoLabel}
          valueColor={brain && brain.contango < -0.05 ? 'text-red-400' : 'text-gray-200'}
        />
      </div>

      {/* Bollinger box state */}
      {brain && (
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-3">Bollinger Range-Box</div>
          <div className="grid grid-cols-3 gap-4 text-center mb-3">
            <div>
              <div className="text-xs text-gray-500 mb-1">Upper Band</div>
              <div className="text-xl font-mono font-bold text-red-400">{brain.bb_upper.toFixed(2)}</div>
            </div>
            <div>
              <div className="text-xs text-gray-500 mb-1">Mean ({brain.buffer_fill}/{brain.buffer_cap})</div>
              <div className="text-xl font-mono font-bold text-gray-200">{brain.vix_mean.toFixed(2)}</div>
            </div>
            <div>
              <div className="text-xs text-gray-500 mb-1">Lower Band</div>
              <div className="text-xl font-mono font-bold text-green-400">{brain.bb_lower.toFixed(2)}</div>
            </div>
          </div>
          <div className="text-center">
            <span className={`text-sm font-semibold ${boxInfo.color}`}>{boxInfo.label}</span>
          </div>
          <div className="mt-2 text-center text-xs text-gray-500">
            Slope: <span className="font-mono">{slopeDir} {brain.slope > 0 ? '+' : ''}{brain.slope.toFixed(4)}</span>
            {' · '}Target expiry: <span className="font-mono">{brain.target_expiry || 'unresolved'}</span>
          </div>
        </div>
      )}

      {/* Regime + trading gate */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700 space-y-2">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-2">Regime</div>
          <div className="flex items-center gap-2">
            <span className="text-gray-400 text-xs w-20">Local:</span>
            <span className="font-mono text-sm text-purple-300">{brain?.regime ?? '—'}</span>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-gray-400 text-xs w-20">Intl:</span>
            <span className="font-mono text-sm text-blue-300">{brain?.intl_regime ?? '—'}</span>
          </div>
          {regime && (
            <>
              <div className="flex items-center gap-2">
                <span className="text-gray-400 text-xs w-20">Size mult:</span>
                <span className="font-mono text-sm text-gray-200">{regime.profile.position_size_mult}×</span>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-gray-400 text-xs w-20">Sides:</span>
                <span className="font-mono text-sm text-gray-200">{regime.profile.allowed_sides.join(', ')}</span>
              </div>
            </>
          )}
        </div>

        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-3">Trade Gate</div>
          <div className={`text-lg font-bold mb-2 ${brain?.trading_enabled ? 'text-green-400' : 'text-yellow-400'}`}>
            {brain ? (brain.trading_enabled ? '● ENABLED (paper)' : '○ WATCH MODE') : '—'}
          </div>
          <div className="grid grid-cols-2 gap-y-1 text-xs text-gray-400">
            <span>Session trades:</span>
            <span className="font-mono text-gray-200">{brain?.session_trades ?? '—'}</span>
            <span>Session wins:</span>
            <span className="font-mono text-gray-200">{brain?.session_wins ?? '—'}</span>
            <span>Daily P&L:</span>
            <span className={`font-mono ${brain && brain.daily_pnl >= 0 ? 'text-green-400' : 'text-red-400'}`}>
              {brain ? `$${brain.daily_pnl.toFixed(2)}` : '—'}
            </span>
          </div>
        </div>
      </div>

      {/* Open positions */}
      {brain && brain.positions.length > 0 && (
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-xs text-gray-400 uppercase tracking-wide mb-3">Open Positions</div>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-xs text-gray-500 border-b border-gray-700">
                <th className="text-left pb-2">Side</th>
                <th className="text-right pb-2">Strike</th>
                <th className="text-right pb-2">Expiry</th>
                <th className="text-right pb-2">Entry VIX</th>
                <th className="text-right pb-2">Z at Entry</th>
                <th className="text-right pb-2">Held</th>
                <th className="text-right pb-2">VIX P&L</th>
              </tr>
            </thead>
            <tbody>
              {brain.positions.map((pos, i) => (
                <tr key={i} className="border-b border-gray-700/50">
                  <td className={`py-2 font-semibold ${pos.side === 'PUT' ? 'text-red-400' : 'text-green-400'}`}>
                    {pos.side}
                  </td>
                  <td className="text-right font-mono">{pos.strike.toFixed(1)}</td>
                  <td className="text-right font-mono text-gray-400">{pos.expiry}</td>
                  <td className="text-right font-mono">{pos.entry_vix.toFixed(2)}</td>
                  <td className="text-right font-mono">{pos.entry_zscore > 0 ? '+' : ''}{pos.entry_zscore.toFixed(2)}</td>
                  <td className="text-right font-mono">{pos.held_min.toFixed(1)}m</td>
                  <td className={`text-right font-mono font-bold ${pos.pnl_vix >= 0 ? 'text-green-400' : 'text-red-400'}`}>
                    {pos.pnl_vix > 0 ? '+' : ''}{pos.pnl_vix.toFixed(2)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Process health */}
      <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
        <div className="text-xs text-gray-400 uppercase tracking-wide mb-3">Process Health</div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          {[
            { key: 'vix_brain', label: 'VIX Brain' },
            { key: 'intl_tracker', label: 'Intl Tracker' },
            { key: 'sniper', label: 'Sniper (Rust)' },
            { key: 'watchdog', label: 'Watchdog' },
          ].map(({ key, label }) => {
            const info = processes[key]
            return (
              <div key={key} className="text-sm">
                <div className="flex items-center">
                  <ProcessDot running={!!info} />
                  <span className="text-gray-300">{label}</span>
                </div>
                {info && (
                  <div className="text-xs text-gray-500 mt-1 ml-4">
                    PID {info.pid} · CPU {info.cpu_pct}%
                  </div>
                )}
                {!info && <div className="text-xs text-red-500 mt-1 ml-4">Not running</div>}
              </div>
            )
          })}
        </div>
      </div>

    </div>
  )
}

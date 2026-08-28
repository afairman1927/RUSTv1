import React, { useState, useEffect } from 'react'
import { useLiveSocket } from '../hooks/useLiveSocket'
import { updateLiveParams, restartBrain } from '../api'

interface ParamDef {
  key: string
  label: string
  type: 'float' | 'int'
  step: number
  min: number
  max: number
  description: string
}

const PARAM_DEFS: ParamDef[] = [
  { key: 'bb_std_multiplier',   label: 'BB Std Multiplier (σ)', type: 'float', step: 0.1, min: 0.5, max: 3.0,  description: 'Bollinger band width — entry fires when VIX breaks this many σ from mean' },
  { key: 'exit_band_tol',       label: 'Exit Band Tolerance (σ)', type: 'float', step: 0.1, min: 0.0, max: 2.0, description: 'Exit when VIX returns within this many σ of the mean' },
  { key: 'cooldown_sec',        label: 'Cooldown (sec)',         type: 'int',   step: 30,  min: 0,   max: 900,  description: 'Minimum seconds between successive entries' },
  { key: 'max_concurrent',      label: 'Max Concurrent',         type: 'int',   step: 1,   min: 1,   max: 5,    description: 'Maximum open positions at once' },
  { key: 'min_entry_premium',   label: 'Min Entry Premium ($)',  type: 'float', step: 0.05, min: 0.0, max: 1.0, description: 'Skip entry if option ask is below this (stale/zero quote guard)' },
  { key: 'max_vvix',            label: 'Max VVIX',               type: 'float', step: 5,   min: 50,  max: 200,  description: 'Block entries when vol-of-vol exceeds this (mean-reversion breaks)' },
  { key: 'peak_give_back_frac', label: 'Peak Give-Back Frac',    type: 'float', step: 0.05, min: 0.0, max: 1.0, description: 'Exit if P&L drops below peak × (1 - this) — trail-stop on winners' },
  { key: 'trend_slope_threshold', label: 'Trend Slope Threshold', type: 'float', step: 0.01, min: 0.0, max: 0.2, description: 'VIX pts/sample above which we consider it trending (delays entry)' },
  { key: 'trend_watch_min',     label: 'Trend Watch (min)',      type: 'int',   step: 5,   min: 0,   max: 60,   description: 'Minutes to wait before entering during a trend' },
  { key: 'daily_loss_limit',    label: 'Daily Loss Limit ($)',   type: 'float', step: 25,  min: -2000, max: 0,  description: 'Stop new entries for the day if realized P&L hits this' },
]

function ParamRow({ def, value, onChange }: {
  def: ParamDef
  value: number
  onChange: (key: string, v: number) => void
}) {
  return (
    <div className="bg-gray-700/40 rounded-lg p-3 border border-gray-600">
      <div className="flex items-center justify-between gap-4">
        <div className="flex-1 min-w-0">
          <div className="font-medium text-gray-200 text-sm">{def.label}</div>
          <div className="text-xs text-gray-500 mt-0.5 truncate">{def.description}</div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <input
            type="number"
            step={def.step}
            min={def.min}
            max={def.max}
            value={value}
            onChange={e => {
              const v = def.type === 'int' ? parseInt(e.target.value) : parseFloat(e.target.value)
              if (!isNaN(v)) onChange(def.key, v)
            }}
            className="w-24 bg-gray-800 border border-gray-600 rounded px-2 py-1 text-sm font-mono text-white focus:border-blue-500 focus:outline-none text-right"
          />
        </div>
      </div>
    </div>
  )
}

export default function ParamsEditor() {
  const { payload } = useLiveSocket()
  const liveParams = payload.brain?.params

  const [values, setValues] = useState<Record<string, number>>({})
  const [dirty, setDirty] = useState(false)
  const [status, setStatus] = useState<{ type: 'idle' | 'saving' | 'success' | 'error'; msg: string }>({
    type: 'idle', msg: ''
  })
  const [restartStatus, setRestartStatus] = useState<string>('')

  // Sync form from live params (on first load and when brain restarts)
  useEffect(() => {
    if (!liveParams || dirty) return
    const next: Record<string, number> = {}
    for (const def of PARAM_DEFS) {
      const v = (liveParams as any)[def.key]
      if (v !== undefined) next[def.key] = v
    }
    setValues(next)
  }, [liveParams, dirty])

  // Seed defaults on mount if brain is offline
  useEffect(() => {
    if (Object.keys(values).length === 0) {
      const defaults: Record<string, number> = {
        bb_std_multiplier: 1.5,
        exit_band_tol: 1.0,
        cooldown_sec: 180,
        max_concurrent: 1,
        min_entry_premium: 0.10,
        max_vvix: 120.0,
        peak_give_back_frac: 0.30,
        trend_slope_threshold: 0.03,
        trend_watch_min: 15,
        daily_loss_limit: -300.0,
      }
      setValues(defaults)
    }
  }, [])

  const handleChange = (key: string, v: number) => {
    setValues(prev => ({ ...prev, [key]: v }))
    setDirty(true)
    setStatus({ type: 'idle', msg: '' })
  }

  const handleApply = async () => {
    setStatus({ type: 'saving', msg: 'Writing overrides…' })
    try {
      await updateLiveParams(values)
      setDirty(false)
      setStatus({ type: 'success', msg: 'Written — brain will pick up within 30s' })
    } catch (e: any) {
      setStatus({ type: 'error', msg: e?.message ?? 'Failed to write params' })
    }
  }

  const handleApplyAndRestart = async () => {
    setStatus({ type: 'saving', msg: 'Writing overrides…' })
    try {
      await updateLiveParams(values)
      setDirty(false)
      setStatus({ type: 'success', msg: 'Params written — restarting brain…' })
      setRestartStatus('Restarting…')
      await restartBrain()
      setRestartStatus('Restart signal sent — brain coming up in ~5s')
    } catch (e: any) {
      setStatus({ type: 'error', msg: e?.message ?? 'Failed' })
      setRestartStatus('')
    }
  }

  const handleRestartOnly = async () => {
    setRestartStatus('Sending restart…')
    try {
      const result = await restartBrain()
      setRestartStatus(`Restart signal sent (killed PIDs: ${result.killed_pids?.join(', ') || 'none'})`)
    } catch (e: any) {
      setRestartStatus(`Error: ${e?.message ?? 'unknown'}`)
    }
  }

  const statusColor = {
    idle: '',
    saving: 'text-yellow-400',
    success: 'text-green-400',
    error: 'text-red-400',
  }[status.type]

  return (
    <div className="space-y-6">

      {/* Live param status */}
      <div className="flex items-center justify-between bg-gray-800 rounded-lg p-3 border border-gray-700">
        <div className="text-sm text-gray-400">
          {payload.brain
            ? <span className="text-green-400">● Brain online — params loaded from live state</span>
            : <span className="text-yellow-500">○ Brain offline — showing defaults</span>
          }
        </div>
        {dirty && (
          <span className="text-xs text-yellow-400 font-medium">Unsaved changes</span>
        )}
      </div>

      {/* Param rows */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {PARAM_DEFS.map(def => (
          <ParamRow
            key={def.key}
            def={def}
            value={values[def.key] ?? 0}
            onChange={handleChange}
          />
        ))}
      </div>

      {/* Apply buttons */}
      <div className="flex flex-wrap items-center gap-3 pt-2">
        <button
          onClick={handleApply}
          disabled={status.type === 'saving'}
          className="px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed text-white font-semibold rounded-lg text-sm transition"
        >
          Apply (hot-reload, ~30s)
        </button>
        <button
          onClick={handleApplyAndRestart}
          disabled={status.type === 'saving'}
          className="px-4 py-2 bg-orange-600 hover:bg-orange-500 disabled:opacity-50 disabled:cursor-not-allowed text-white font-semibold rounded-lg text-sm transition"
        >
          Apply + Restart Brain
        </button>
        {status.msg && (
          <span className={`text-sm ${statusColor}`}>{status.msg}</span>
        )}
      </div>

      {/* Restart controls */}
      <div className="bg-gray-800 rounded-lg p-4 border border-gray-700 space-y-3">
        <div className="text-sm font-semibold text-gray-300 uppercase tracking-wide">Brain Process Control</div>
        <div className="flex items-center gap-3">
          <button
            onClick={handleRestartOnly}
            className="px-4 py-2 bg-red-700 hover:bg-red-600 text-white font-semibold rounded-lg text-sm transition"
          >
            Restart Brain (no param change)
          </button>
          {restartStatus && (
            <span className="text-sm text-yellow-400">{restartStatus}</span>
          )}
        </div>
        <p className="text-xs text-gray-500">
          This kills the running brain process and spawns a fresh one from{' '}
          <code className="font-mono text-gray-400">RUSTv2/brain/vix_mean_revert_brain.py</code>.
          IB Gateway must be running — the brain will reconnect automatically.
        </p>
      </div>

      {/* Regime overlay table */}
      {payload.regime && (
        <div className="bg-gray-800 rounded-lg p-4 border border-gray-700">
          <div className="text-sm font-semibold text-gray-300 uppercase tracking-wide mb-3">
            Active Regime Profile — {payload.regime.regime}
          </div>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-3 text-sm">
            {Object.entries(payload.regime.profile).map(([k, v]) => (
              <div key={k} className="flex justify-between items-center bg-gray-700/40 rounded px-3 py-2">
                <span className="text-gray-400 text-xs">{k.replace(/_/g, ' ')}</span>
                <span className="font-mono text-gray-200 text-xs">
                  {Array.isArray(v) ? v.join(', ') : String(v)}
                </span>
              </div>
            ))}
          </div>
          <p className="text-xs text-gray-600 mt-2">
            Regime profile is applied on top of base params by the international tracker (read-only here).
          </p>
        </div>
      )}

    </div>
  )
}

import React, { useMemo } from 'react'
import {
  ComposedChart,
  Line,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
  ReferenceLine,
  Brush,
} from 'recharts'
import { useLiveSocket, VixHistoryPoint } from '../hooks/useLiveSocket'

function CustomTooltip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null
  const d = payload[0]?.payload as VixHistoryPoint | undefined
  if (!d) return null
  return (
    <div className="bg-gray-900 border border-gray-600 rounded p-3 text-xs font-mono shadow-lg">
      <div className="text-gray-400 mb-1">{d.t}</div>
      <div className="text-yellow-300">VIX  {d.vix.toFixed(2)}</div>
      <div className="text-red-400">  ↑  {d.upper.toFixed(2)}</div>
      <div className="text-gray-300"> ── {d.mean.toFixed(2)}</div>
      <div className="text-green-400">  ↓  {d.lower.toFixed(2)}</div>
      <div className="text-purple-300">  z  {d.z > 0 ? '+' : ''}{d.z.toFixed(3)}</div>
    </div>
  )
}

export default function VixBBChart() {
  const { payload, connected } = useLiveSocket()
  const { vix_history: raw, brain } = payload

  // Downsample if too many points (keep every Nth for readability)
  const data = useMemo(() => {
    if (!raw?.length) return []
    const n = raw.length > 200 ? Math.ceil(raw.length / 200) : 1
    return raw.filter((_, i) => i % n === 0 || i === raw.length - 1)
  }, [raw])

  // Y-axis domain: pad 10% outside the min/max of bands
  const { yMin, yMax } = useMemo(() => {
    if (!data.length) return { yMin: 10, yMax: 30 }
    const allVals = data.flatMap(d => [d.vix, d.upper, d.lower])
    const lo = Math.min(...allVals)
    const hi = Math.max(...allVals)
    const pad = (hi - lo) * 0.12
    return { yMin: parseFloat((lo - pad).toFixed(1)), yMax: parseFloat((hi + pad).toFixed(1)) }
  }, [data])

  const lastPoint = data[data.length - 1]

  return (
    <div className="bg-gray-800 rounded-lg p-4 border border-gray-700 space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold text-white">VIX Spot — Bollinger Bands (Live)</h2>
          <p className="text-xs text-gray-400 mt-0.5">
            {data.length} samples · rolling {brain?.params?.bb_period ?? '?'}-period
            · {brain?.bb_std_mult ?? '?'}σ bands
          </p>
        </div>
        <div className="text-right">
          <div className={`text-xs font-medium mb-1 ${connected ? 'text-green-400' : 'text-red-400'}`}>
            {connected ? '● live' : '○ offline'}
          </div>
          {lastPoint && (
            <div className="text-2xl font-mono font-bold text-yellow-300">
              {lastPoint.vix.toFixed(2)}
            </div>
          )}
        </div>
      </div>

      {data.length === 0 ? (
        <div className="flex items-center justify-center h-72 text-gray-500 text-sm">
          {connected ? 'Waiting for brain data…' : 'WebSocket offline — API must be running'}
        </div>
      ) : (
        <ResponsiveContainer width="100%" height={360}>
          <ComposedChart data={data} margin={{ top: 8, right: 16, left: 0, bottom: 8 }}>
            <defs>
              <linearGradient id="bbFill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="5%" stopColor="#6366f1" stopOpacity={0.15} />
                <stop offset="95%" stopColor="#6366f1" stopOpacity={0.05} />
              </linearGradient>
            </defs>

            <CartesianGrid strokeDasharray="3 3" stroke="#374151" />
            <XAxis
              dataKey="t"
              tick={{ fill: '#9ca3af', fontSize: 11 }}
              interval="preserveStartEnd"
              tickLine={false}
            />
            <YAxis
              domain={[yMin, yMax]}
              tick={{ fill: '#9ca3af', fontSize: 11 }}
              tickLine={false}
              axisLine={false}
              width={44}
            />
            <Tooltip content={<CustomTooltip />} />
            <Legend
              wrapperStyle={{ fontSize: 12, color: '#9ca3af' }}
              iconType="line"
            />

            {/* Shaded band area — render "upper" as area, "lower" as its baseline */}
            <Area
              type="monotone"
              dataKey="upper"
              stroke="#ef4444"
              strokeWidth={1.5}
              strokeDasharray="5 3"
              fill="url(#bbFill)"
              dot={false}
              name="BB Upper"
              legendType="line"
            />
            <Area
              type="monotone"
              dataKey="lower"
              stroke="#22c55e"
              strokeWidth={1.5}
              strokeDasharray="5 3"
              fill="#111827"
              dot={false}
              name="BB Lower"
              legendType="line"
            />

            {/* Mean line */}
            <Line
              type="monotone"
              dataKey="mean"
              stroke="#6b7280"
              strokeWidth={1}
              strokeDasharray="3 2"
              dot={false}
              name="BB Mean"
            />

            {/* VIX spot — main line */}
            <Line
              type="monotone"
              dataKey="vix"
              stroke="#fbbf24"
              strokeWidth={2.5}
              dot={false}
              name="VIX"
              isAnimationActive={false}
            />

            <Brush
              dataKey="t"
              height={20}
              stroke="#4b5563"
              fill="#1f2937"
              travellerWidth={6}
            />
          </ComposedChart>
        </ResponsiveContainer>
      )}

      {/* Current level badges */}
      {lastPoint && brain && (
        <div className="flex flex-wrap gap-3 text-xs font-mono pt-1">
          <span className="bg-red-900/40 border border-red-700 text-red-300 px-2 py-1 rounded">
            Upper {lastPoint.upper.toFixed(2)}
          </span>
          <span className="bg-gray-700 text-gray-300 px-2 py-1 rounded">
            Mean {lastPoint.mean.toFixed(2)}
          </span>
          <span className="bg-green-900/40 border border-green-700 text-green-300 px-2 py-1 rounded">
            Lower {lastPoint.lower.toFixed(2)}
          </span>
          <span className={`px-2 py-1 rounded font-bold ${
            Math.abs(lastPoint.z) > 1.5
              ? 'bg-orange-900/40 border border-orange-600 text-orange-300'
              : 'bg-gray-700 text-gray-300'
          }`}>
            z = {lastPoint.z > 0 ? '+' : ''}{lastPoint.z.toFixed(3)}
          </span>
        </div>
      )}
    </div>
  )
}

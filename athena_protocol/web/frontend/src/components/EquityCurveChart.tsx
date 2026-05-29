import React, { useMemo } from 'react'
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
} from 'recharts'

interface EquityCurveChartProps {
  results: any
}

export default function EquityCurveChart({ results }: EquityCurveChartProps) {
  const chartData = useMemo(() => {
    const trades = results.trades || []
    const startingCash = results.summary?.starting_cash || 10000

    let cumulativePnL = 0
    const data = trades
      .filter((_, i) => i % Math.max(1, Math.floor(trades.length / 50)) === 0) // Sample for readability
      .map((trade, idx) => ({
        time: new Date(trade.exit_time).toLocaleTimeString(),
        date: new Date(trade.exit_time).toLocaleDateString(),
        equity: startingCash + (cumulativePnL += trade.gross_premium_pnl || 0),
        pnl: cumulativePnL,
      }))

    // Add final point if not included
    if (trades.length > 0) {
      const lastTrade = trades[trades.length - 1]
      const finalCumulativePnL = trades.reduce(
        (sum, t) => sum + (t.gross_premium_pnl || 0),
        0
      )
      data.push({
        time: new Date(lastTrade.exit_time).toLocaleTimeString(),
        date: new Date(lastTrade.exit_time).toLocaleDateString(),
        equity: startingCash + finalCumulativePnL,
        pnl: finalCumulativePnL,
      })
    }

    return data
  }, [results])

  return (
    <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
      <h2 className="text-xl font-bold mb-4 flex items-center gap-2">
        <span className="text-2xl">📈</span>
        Equity Curve
      </h2>

      {chartData.length > 0 ? (
        <ResponsiveContainer width="100%" height={400}>
          <LineChart data={chartData}>
            <CartesianGrid strokeDasharray="3 3" stroke="#333" />
            <XAxis
              dataKey="date"
              stroke="#999"
              tick={{ fontSize: 12 }}
              angle={-45}
              textAnchor="end"
              height={80}
            />
            <YAxis stroke="#999" tick={{ fontSize: 12 }} />
            <Tooltip
              contentStyle={{ backgroundColor: '#1f2937', border: '1px solid #444' }}
              labelStyle={{ color: '#fff' }}
              formatter={(value: any) => `$${parseFloat(value).toFixed(2)}`}
            />
            <Legend wrapperStyle={{ color: '#999' }} />
            <Line
              type="monotone"
              dataKey="equity"
              stroke="#3b82f6"
              dot={false}
              name="Equity Value"
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      ) : (
        <div className="w-full h-96 flex items-center justify-center text-gray-400">
          No trade data available
        </div>
      )}
    </div>
  )
}

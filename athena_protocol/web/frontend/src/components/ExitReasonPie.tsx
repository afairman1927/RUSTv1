import React, { useMemo } from 'react'
import { PieChart, Pie, Cell, Legend, Tooltip, ResponsiveContainer } from 'recharts'

interface ExitReasonPieProps {
  results: any
}

const COLORS = {
  mean_revert: '#3b82f6',
  stop_loss: '#ef4444',
  peak_giveback: '#f59e0b',
  chandelier: '#10b981',
  eod: '#8b5cf6',
}

export default function ExitReasonPie({ results }: ExitReasonPieProps) {
  const chartData = useMemo(() => {
    const metrics = results.metrics || {}
    const exitReasons = metrics.exit_reasons || {}

    return Object.entries(exitReasons).map(([reason, count]) => ({
      name: reason,
      value: count as number,
      color: COLORS[reason as keyof typeof COLORS] || '#6b7280',
    }))
  }, [results])

  const totalTrades = chartData.reduce((sum, item) => sum + item.value, 0)

  return (
    <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
      <h2 className="text-xl font-bold mb-4 flex items-center gap-2">
        <span className="text-2xl">🔄</span>
        Exit Reason Breakdown
      </h2>

      {chartData.length > 0 ? (
        <div className="grid grid-cols-3 gap-6">
          <div className="col-span-2">
            <ResponsiveContainer width="100%" height={300}>
              <PieChart>
                <Pie
                  data={chartData}
                  cx="50%"
                  cy="50%"
                  labelLine={false}
                  label={(entry) =>
                    `${entry.name}: ${((entry.value / totalTrades) * 100).toFixed(1)}%`
                  }
                  outerRadius={100}
                  fill="#8884d8"
                  dataKey="value"
                >
                  {chartData.map((entry, index) => (
                    <Cell key={`cell-${index}`} fill={entry.color} />
                  ))}
                </Pie>
                <Tooltip
                  formatter={(value: any) =>
                    `${value} (${((value / totalTrades) * 100).toFixed(1)}%)`
                  }
                />
              </PieChart>
            </ResponsiveContainer>
          </div>

          {/* Legend */}
          <div className="space-y-3">
            {chartData.map((item) => (
              <div key={item.name} className="flex items-center gap-2">
                <div
                  className="w-4 h-4 rounded"
                  style={{ backgroundColor: item.color }}
                ></div>
                <span className="text-sm text-gray-300">{item.name}</span>
                <span className="text-sm font-semibold text-gray-400">
                  {item.value}
                </span>
              </div>
            ))}
          </div>
        </div>
      ) : (
        <div className="w-full h-64 flex items-center justify-center text-gray-400">
          No exit data available
        </div>
      )}
    </div>
  )
}

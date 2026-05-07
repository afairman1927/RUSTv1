import React, { useEffect, useState } from 'react'

interface PerformanceCardsProps {
  backtest: any
}

interface MetricValue {
  value: number | string
  format: string
}

function AnimatedNumber({
  value,
  format,
}: {
  value: number | string
  format: string
}) {
  const [displayValue, setDisplayValue] = useState(0)

  useEffect(() => {
    if (typeof value !== 'number') return

    let current = 0
    const target = value
    const increment = target / 30

    const timer = setInterval(() => {
      current += increment
      if (current >= target) {
        setDisplayValue(target)
        clearInterval(timer)
      } else {
        setDisplayValue(current)
      }
    }, 16)

    return () => clearInterval(timer)
  }, [value])

  if (format === '%') {
    return <span>{displayValue.toFixed(1)}%</span>
  } else if (format === 'x') {
    return <span>{displayValue.toFixed(2)}x</span>
  } else if (format === '$') {
    return <span>${displayValue.toFixed(0)}</span>
  }
  return <span>{displayValue.toFixed(0)}</span>
}

export default function PerformanceCards({ backtest }: PerformanceCardsProps) {
  if (!backtest || !backtest.results) {
    const placeholders = [
      { title: 'Win Rate', icon: '📊', placeholder: '--%' },
      { title: 'Profit Factor', icon: '📈', placeholder: '--x' },
      { title: 'Total P&L', icon: '💰', placeholder: '$--' },
      { title: 'Trade Count', icon: '🔄', placeholder: '--' },
    ]
    return (
      <div className="grid grid-cols-2 gap-4">
        {placeholders.map((card) => (
          <div
            key={card.title}
            className="bg-gray-800 rounded-lg p-6 border border-gray-700"
          >
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-sm font-semibold text-gray-300">{card.title}</h3>
              <span className="text-2xl">{card.icon}</span>
            </div>
            <div className="text-3xl font-bold text-gray-600">
              {card.placeholder}
            </div>
          </div>
        ))}
      </div>
    )
  }

  const metrics = backtest.results.metrics || {}
  const summary = backtest.results.summary || {}

  const cards = [
    {
      title: 'Win Rate',
      value: metrics.win_rate_pct || 0,
      format: '%',
      icon: '📊',
      color: 'text-green-400',
    },
    {
      title: 'Profit Factor',
      value: metrics.profit_factor || 0,
      format: 'x',
      icon: '📈',
      color: 'text-blue-400',
    },
    {
      title: 'Total P&L',
      value: summary.total_pnl || 0,
      format: '$',
      icon: '💰',
      color: summary.total_pnl >= 0 ? 'text-green-400' : 'text-red-400',
    },
    {
      title: 'Trade Count',
      value: metrics.total_trades || 0,
      format: 'count',
      icon: '🔄',
      color: 'text-yellow-400',
    },
  ]

  return (
    <div className="grid grid-cols-2 gap-4">
      {cards.map((card) => (
        <div
          key={card.title}
          className="bg-gray-800 rounded-lg p-6 border border-gray-700"
        >
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-sm font-semibold text-gray-300">{card.title}</h3>
            <span className="text-2xl">{card.icon}</span>
          </div>
          <div className={`text-3xl font-bold ${card.color}`}>
            <AnimatedNumber value={card.value} format={card.format} />
          </div>
        </div>
      ))}
    </div>
  )
}

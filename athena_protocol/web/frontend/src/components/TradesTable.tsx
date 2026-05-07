import React, { useState, useMemo } from 'react'

interface Trade {
  entry_time: string
  exit_time: string
  side: string
  strike: number
  exit_reason: string
  gross_premium_pnl: number
  hold_minutes: number
}

interface TradesTableProps {
  trades: Trade[]
}

const ROWS_PER_PAGE = 10

export default function TradesTable({ trades }: TradesTableProps) {
  const [currentPage, setCurrentPage] = useState(1)
  const [sortField, setSortField] = useState<keyof Trade>('entry_time')
  const [sortDesc, setSortDesc] = useState(true)

  const sortedTrades = useMemo(() => {
    const sorted = [...trades].sort((a, b) => {
      const aVal = a[sortField]
      const bVal = b[sortField]

      if (typeof aVal === 'string' && typeof bVal === 'string') {
        return sortDesc
          ? bVal.localeCompare(aVal)
          : aVal.localeCompare(bVal)
      }

      const aNum = Number(aVal) || 0
      const bNum = Number(bVal) || 0
      return sortDesc ? bNum - aNum : aNum - bNum
    })

    return sorted
  }, [trades, sortField, sortDesc])

  const paginatedTrades = useMemo(() => {
    const startIdx = (currentPage - 1) * ROWS_PER_PAGE
    return sortedTrades.slice(startIdx, startIdx + ROWS_PER_PAGE)
  }, [sortedTrades, currentPage])

  const totalPages = Math.ceil(trades.length / ROWS_PER_PAGE)

  const handleSort = (field: keyof Trade) => {
    if (sortField === field) {
      setSortDesc(!sortDesc)
    } else {
      setSortField(field)
      setSortDesc(true)
    }
  }

  return (
    <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
      <h2 className="text-xl font-bold mb-4 flex items-center gap-2">
        <span className="text-2xl">📋</span>
        Trade History (Top {ROWS_PER_PAGE} per page)
      </h2>

      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="border-b border-gray-700 bg-gray-900">
            <tr>
              <th className="px-4 py-3 text-left font-semibold text-gray-300 cursor-pointer hover:text-white"
                  onClick={() => handleSort('entry_time')}>
                Entry Time {sortField === 'entry_time' && (sortDesc ? '▼' : '▲')}
              </th>
              <th className="px-4 py-3 text-left font-semibold text-gray-300 cursor-pointer hover:text-white"
                  onClick={() => handleSort('side')}>
                Side {sortField === 'side' && (sortDesc ? '▼' : '▲')}
              </th>
              <th className="px-4 py-3 text-left font-semibold text-gray-300 cursor-pointer hover:text-white"
                  onClick={() => handleSort('strike')}>
                Strike {sortField === 'strike' && (sortDesc ? '▼' : '▲')}
              </th>
              <th className="px-4 py-3 text-right font-semibold text-gray-300 cursor-pointer hover:text-white"
                  onClick={() => handleSort('gross_premium_pnl')}>
                P&L {sortField === 'gross_premium_pnl' && (sortDesc ? '▼' : '▲')}
              </th>
              <th className="px-4 py-3 text-left font-semibold text-gray-300 cursor-pointer hover:text-white"
                  onClick={() => handleSort('hold_minutes')}>
                Hold (min) {sortField === 'hold_minutes' && (sortDesc ? '▼' : '▲')}
              </th>
              <th className="px-4 py-3 text-left font-semibold text-gray-300">
                Exit Reason
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-700">
            {paginatedTrades.map((trade, idx) => (
              <tr key={idx} className="hover:bg-gray-700 transition">
                <td className="px-4 py-3 text-gray-300">
                  {new Date(trade.entry_time).toLocaleTimeString()}
                </td>
                <td className="px-4 py-3">
                  <span className={`font-semibold ${
                    trade.side === 'PUT' ? 'text-red-400' : 'text-green-400'
                  }`}>
                    {trade.side}
                  </span>
                </td>
                <td className="px-4 py-3 text-gray-300">{trade.strike.toFixed(1)}</td>
                <td className="px-4 py-3 text-right font-semibold">
                  <span className={trade.gross_premium_pnl >= 0 ? 'text-green-400' : 'text-red-400'}>
                    ${trade.gross_premium_pnl.toFixed(2)}
                  </span>
                </td>
                <td className="px-4 py-3 text-gray-300">
                  {trade.hold_minutes?.toFixed(1) || '—'}
                </td>
                <td className="px-4 py-3">
                  <span className="text-xs bg-gray-700 text-gray-300 px-2 py-1 rounded">
                    {trade.exit_reason}
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Pagination */}
      {totalPages > 1 && (
        <div className="flex items-center justify-between mt-4 pt-4 border-t border-gray-700">
          <span className="text-sm text-gray-400">
            Page {currentPage} of {totalPages} ({trades.length} total trades)
          </span>
          <div className="flex gap-2">
            <button
              onClick={() => setCurrentPage(Math.max(1, currentPage - 1))}
              disabled={currentPage === 1}
              className="px-3 py-1 bg-gray-700 disabled:bg-gray-800 text-white rounded text-sm hover:bg-gray-600"
            >
              ← Previous
            </button>
            <button
              onClick={() => setCurrentPage(Math.min(totalPages, currentPage + 1))}
              disabled={currentPage === totalPages}
              className="px-3 py-1 bg-gray-700 disabled:bg-gray-800 text-white rounded text-sm hover:bg-gray-600"
            >
              Next →
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

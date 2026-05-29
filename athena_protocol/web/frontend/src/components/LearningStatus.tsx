import React, { useState, useEffect } from 'react'
import { startLearning, getLearningStatus, LearningRequest } from '../api'

interface LearningStatusProps {
  onLearningStart: (result: any) => void
}

export default function LearningStatus({ onLearningStart }: LearningStatusProps) {
  const [startDate, setStartDate] = useState('2026-03-01')
  const [endDate, setEndDate] = useState('2026-05-06')
  const [generations, setGenerations] = useState(50)
  const [populationSize, setPopulationSize] = useState(100)
  const [mutationRate, setMutationRate] = useState(0.05)
  const [useGpu, setUseGpu] = useState(false)
  const [loading, setLoading] = useState(false)
  const [learningId, setLearningId] = useState<string | null>(null)
  const [status, setStatus] = useState<any>(null)

  useEffect(() => {
    if (!learningId) return

    const pollInterval = setInterval(async () => {
      try {
        const result = await getLearningStatus(learningId)
        setStatus(result)

        if (result.status === 'completed') {
          clearInterval(pollInterval)
        }
      } catch (error) {
        console.error('Error fetching learning status:', error)
      }
    }, 2000)

    return () => clearInterval(pollInterval)
  }, [learningId])

  const handleStartLearning = async () => {
    setLoading(true)
    try {
      const request: LearningRequest = {
        start_date: startDate,
        end_date: endDate,
        generations,
        population_size: populationSize,
        mutation_rate: mutationRate,
        use_gpu: useGpu,
      }

      const result = await startLearning(request)
      setLearningId(result.learning_id)
      setStatus({ status: 'queued', progress: 0 })
      onLearningStart(result)
    } catch (error) {
      console.error('Failed to start learning:', error)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-6">
      {/* Configuration Card */}
      <div className="bg-gray-800 rounded-lg p-6 border border-gray-700 grid grid-cols-2 gap-6">
        <div>
          <h2 className="text-xl font-bold mb-6 flex items-center gap-2">
            <span className="text-2xl">🧬</span>
            Genetic Algorithm Configuration
          </h2>

          <div className="space-y-4">
            <div>
              <label className="block text-sm font-semibold mb-2 text-gray-300">
                Start Date
              </label>
              <input
                type="date"
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
                disabled={learningId !== null}
                className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white disabled:opacity-50"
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
                disabled={learningId !== null}
                className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white disabled:opacity-50"
              />
            </div>

            <div>
              <label className="block text-sm font-semibold mb-2 text-gray-300">
                Generations
              </label>
              <input
                type="number"
                value={generations}
                onChange={(e) => setGenerations(Number(e.target.value))}
                disabled={learningId !== null}
                min="10"
                max="100"
                className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white disabled:opacity-50"
              />
            </div>

            <div>
              <label className="block text-sm font-semibold mb-2 text-gray-300">
                Population Size
              </label>
              <input
                type="number"
                value={populationSize}
                onChange={(e) => setPopulationSize(Number(e.target.value))}
                disabled={learningId !== null}
                min="20"
                max="200"
                className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white disabled:opacity-50"
              />
            </div>

            <div>
              <label className="block text-sm font-semibold mb-2 text-gray-300">
                Mutation Rate
              </label>
              <input
                type="number"
                value={mutationRate}
                onChange={(e) => setMutationRate(Number(e.target.value))}
                disabled={learningId !== null}
                min="0.01"
                max="0.1"
                step="0.01"
                className="w-full bg-gray-700 border border-gray-600 rounded px-3 py-2 text-white disabled:opacity-50"
              />
            </div>

            <label className="flex items-center gap-2 pt-2">
              <input
                type="checkbox"
                checked={useGpu}
                onChange={(e) => setUseGpu(e.target.checked)}
                disabled={learningId !== null}
                className="w-4 h-4 bg-gray-700 border-gray-600 rounded disabled:opacity-50"
              />
              <span className="text-sm text-gray-300">Enable GPU Acceleration</span>
            </label>

            {learningId === null && (
              <button
                onClick={handleStartLearning}
                disabled={loading}
                className="w-full mt-6 bg-green-600 hover:bg-green-700 disabled:bg-gray-600 text-white font-semibold py-2 px-4 rounded transition"
              >
                {loading ? 'Starting...' : '▶ Start Learning'}
              </button>
            )}
          </div>
        </div>

        {/* Progress Card */}
        <div>
          <h3 className="text-lg font-bold mb-6">Evolution Progress</h3>

          {status ? (
            <div className="space-y-4">
              <div className="bg-gray-900 rounded-lg p-4 border border-gray-600">
                <p className="text-sm text-gray-400 mb-2">Status</p>
                <p className="text-2xl font-bold">
                  {status.status === 'running' ? (
                    <span className="text-blue-400">⏳ Running</span>
                  ) : status.status === 'completed' ? (
                    <span className="text-green-400">✓ Completed</span>
                  ) : (
                    <span className="text-yellow-400">⏳ Queued</span>
                  )}
                </p>
              </div>

              <div className="bg-gray-900 rounded-lg p-4 border border-gray-600">
                <p className="text-sm text-gray-400 mb-2">Current Generation</p>
                <p className="text-2xl font-bold text-blue-400">
                  {status.current_generation || 0} / {generations}
                </p>
              </div>

              <div className="bg-gray-900 rounded-lg p-4 border border-gray-600">
                <p className="text-sm text-gray-400 mb-2">Best Fitness Score</p>
                <p className="text-2xl font-bold text-green-400">
                  {(status.best_fitness || 0).toFixed(2)}
                </p>
              </div>

              {/* Progress Bar */}
              <div className="bg-gray-900 rounded-lg p-4 border border-gray-600">
                <p className="text-sm text-gray-400 mb-2">Progress</p>
                <div className="w-full bg-gray-700 rounded-full h-3">
                  <div
                    className="bg-green-500 h-3 rounded-full transition-all duration-300"
                    style={{
                      width: `${Math.min(
                        100,
                        (status.current_generation / generations) * 100
                      )}%`,
                    }}
                  ></div>
                </div>
                <p className="text-xs text-gray-400 mt-2">
                  {Math.round((status.current_generation / generations) * 100)}%
                </p>
              </div>
            </div>
          ) : (
            <p className="text-gray-400">Configure and start the learning algorithm</p>
          )}
        </div>
      </div>

      {/* Top Configurations */}
      {status?.top_10 && status.top_10.length > 0 && (
        <div className="bg-gray-800 rounded-lg p-6 border border-gray-700">
          <h2 className="text-xl font-bold mb-4">Top 10 Configurations</h2>
          <div className="space-y-2 max-h-96 overflow-y-auto">
            {status.top_10.map((config: any, idx: number) => (
              <div key={idx} className="bg-gray-900 rounded p-3 border border-gray-600">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-gray-300">
                    #{idx + 1}: BB={config.config?.bb_period} STD=
                    {config.config?.bb_std_multiplier?.toFixed(1)} ATR=
                    {config.config?.atr_multiplier?.toFixed(1)}
                  </span>
                  <span className="text-green-400 font-bold">
                    {config.fitness?.toFixed(2)}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

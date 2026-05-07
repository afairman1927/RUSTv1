import axios from 'axios'

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

const client = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
})

export interface BacktestRequest {
  start_date: string
  end_date: string
  mode: 'single' | 'grid_search'
  tickers: string[]
  use_gpu: boolean
}

export interface BacktestResponse {
  run_id: string
  status: string
  message: string
}

export interface BacktestResultsResponse {
  status: string
  progress?: number
  message?: string
  results?: {
    config: any
    trades: any[]
    metrics: any
    summary: any
  }
}

export interface ConfigDefaults {
  vix_params: any
  chandelier_params: any
  tickers: string[]
}

export interface LearningRequest {
  start_date: string
  end_date: string
  generations: number
  population_size: number
  mutation_rate: number
  use_gpu: boolean
}

export interface LearningResponse {
  learning_id: string
  status: string
  message: string
}

export interface LearningStatus {
  status: string
  progress: number
  current_generation: number
  best_fitness: number
  evolution_history?: any[]
}

// ─────────────────────────────────────────────────────────────────────────────
// Backtest Endpoints
// ─────────────────────────────────────────────────────────────────────────────

export const runBacktest = async (
  request: BacktestRequest
): Promise<BacktestResponse> => {
  const response = await client.post('/api/run-backtest', request)
  return response.data
}

export const getBacktestResults = async (
  runId: string
): Promise<BacktestResultsResponse> => {
  const response = await client.get(`/api/results/${runId}`)
  return response.data
}

export const getConfigDefaults = async (): Promise<ConfigDefaults> => {
  const response = await client.get('/api/config-defaults')
  return response.data
}

export const getAvailableTickers = async (): Promise<{ tickers: any[] }> => {
  const response = await client.get('/api/tickers')
  return response.data
}

// ─────────────────────────────────────────────────────────────────────────────
// Learning Endpoints
// ─────────────────────────────────────────────────────────────────────────────

export const startLearning = async (
  request: LearningRequest
): Promise<LearningResponse> => {
  const response = await client.post('/api/learn', request)
  return response.data
}

export const getLearningStatus = async (
  learningId: string
): Promise<LearningStatus> => {
  const response = await client.get(`/api/learn/${learningId}`)
  return response.data
}

// ─────────────────────────────────────────────────────────────────────────────
// Health Check
// ─────────────────────────────────────────────────────────────────────────────

export const healthCheck = async (): Promise<{ status: string }> => {
  const response = await client.get('/health')
  return response.data
}

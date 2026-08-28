import { useState, useEffect, useRef, useCallback } from 'react'

export interface BrainPosition {
  side: 'PUT' | 'CALL'
  expiry: string
  strike: number
  entry_vix: number
  entry_zscore: number
  entry_premium: number
  held_min: number
  pnl_vix: number
  peak_pnl_vix: number
  entry_regime: string
}

export interface BrainParams {
  bb_period: number
  bb_std_multiplier: number
  exit_band_tol: number
  cooldown_sec: number
  max_concurrent: number
  min_entry_premium: number
  max_vvix: number
  peak_give_back_frac: number
  trend_slope_threshold: number
  trend_watch_min: number
  daily_loss_limit: number
}

export interface BrainState {
  ts: number
  connected: boolean
  trading_enabled: boolean
  vix: number
  vix_mean: number
  bb_upper: number
  bb_lower: number
  bb_std_mult: number
  z_score: number
  vvix: number
  vx_front: number
  spy: number
  contango: number
  slope: number
  box_state: string
  regime: string
  intl_regime: string
  buffer_fill: number
  buffer_cap: number
  target_expiry: string
  positions: BrainPosition[]
  session_trades: number
  session_wins: number
  daily_pnl: number
  params: BrainParams
}

export interface RegimeProfile {
  bb_std_multiplier_scale: number
  position_size_mult: number
  signal_threshold_z: number
  max_concurrent: number
  cooldown_sec: number
  allowed_sides: string[]
  enable_trading: boolean
}

export interface RegimeState {
  v: number
  seq: number
  ts: number
  regime: string
  profile: RegimeProfile
}

export interface VixHistoryPoint {
  ts: number
  t: string
  vix: number
  upper: number
  lower: number
  mean: number
  z: number
}

export interface LivePayload {
  brain: BrainState | null
  regime: RegimeState | null
  vix_history: VixHistoryPoint[]
}

const WS_URL = (import.meta.env.VITE_LIVE_API_URL || 'http://localhost:8001').replace(/^http/, 'ws') + '/ws/live'

export function useLiveSocket() {
  const [payload, setPayload] = useState<LivePayload>({ brain: null, regime: null, vix_history: [] })
  const [connected, setConnected] = useState(false)
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)

  const connect = useCallback(() => {
    if (!mountedRef.current) return
    const ws = new WebSocket(WS_URL)
    wsRef.current = ws

    ws.onopen = () => {
      if (mountedRef.current) setConnected(true)
    }

    ws.onmessage = (e) => {
      if (!mountedRef.current) return
      try {
        setPayload(JSON.parse(e.data))
      } catch { /* ignore parse errors */ }
    }

    ws.onclose = () => {
      if (!mountedRef.current) return
      setConnected(false)
      reconnectTimer.current = setTimeout(connect, 3000)
    }

    ws.onerror = () => {
      ws.close()
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    connect()
    return () => {
      mountedRef.current = false
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current)
      wsRef.current?.close()
    }
  }, [connect])

  return { payload, connected }
}

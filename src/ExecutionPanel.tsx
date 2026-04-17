/**
 * Athena Execution Panel — Displays IB connection status, live positions,
 * exit strategy state, and P&L. Communicates with the Rust backend via Tauri IPC.
 *
 * This module conditionally detects whether it's running inside Tauri or in a
 * standalone browser. When in Tauri, it uses invoke() and listen(). When in
 * a browser, it falls back to the existing Express-based API.
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';

// ─── Tauri API helpers ───────────────────────────────────────────
const isTauri = () => '__TAURI__' in window || '__TAURI_INTERNALS__' in window;

let tauriInvoke: ((cmd: string, args?: Record<string, unknown>) => Promise<unknown>) | null = null;
let tauriListen: ((event: string, handler: (e: { payload: unknown }) => void) => Promise<() => void>) | null = null;

async function initTauri() {
  if (!isTauri()) return;
  try {
    const core = await import('@tauri-apps/api/core');
    const eventMod = await import('@tauri-apps/api/event');
    tauriInvoke = core.invoke;
    tauriListen = eventMod.listen;
  } catch {
    console.warn('[ExecutionPanel] Tauri API not available — running in browser mode');
  }
}

// ─── Types ───────────────────────────────────────────────────────

type BrokerStatus = 'Disconnected' | 'Connecting' | { Connected: { broker: string; paper: boolean } } | { Error: string };

type PositionStatus = 'PendingEntry' | 'Open' | 'PendingExit' | 'Closed';

type ExitReason =
  | 'SpreadTightened'
  | 'ProfitTarget'
  | 'StopLoss'
  | 'SpreadBlowout'
  | 'EodForceClose'
  | 'MaxHoldTime'
  | 'ManualClose';

interface Position {
  id: string;
  symbol: string;
  underlying: string;
  option_type: string;
  signal_source: string;
  qty: number;
  entry_price: number;
  entry_spread: number;
  entry_bid: number;
  entry_ask: number;
  entry_time: string;
  entry_order_id: number | null;
  commission_per_contract: number;
  current_bid: number;
  current_ask: number;
  current_spread: number;
  last_quote_time: string;
  status: PositionStatus;
  exit_price: number | null;
  exit_time: string | null;
  exit_reason: ExitReason | null;
  exit_order_id: number | null;
}

interface PositionSummary {
  total_open: number;
  total_closed: number;
  total_net_pnl: number;
  total_commission: number;
  total_gross_pnl: number;
  positions: Position[];
}

interface ProcessStatus {
  [name: string]: 'Stopped' | 'Starting' | { Running: { pid: number } } | { Failed: { error: string } };
}

// ─── Utility ─────────────────────────────────────────────────────

function formatPnl(value: number): string {
  const sign = value >= 0 ? '+' : '';
  return `${sign}$${value.toFixed(2)}`;
}

function pnlColor(value: number): string {
  if (value > 0) return 'text-emerald-400';
  if (value < 0) return 'text-rose-400';
  return 'text-stone-400';
}

function statusBadge(status: BrokerStatus): { text: string; color: string; glow: string; broker: string } {
  if (typeof status === 'object' && 'Connected' in status) {
    const label = `${status.Connected.broker}${status.Connected.paper ? ' PAPER' : ' LIVE'}`;
    return { text: label, color: 'bg-emerald-500', glow: 'shadow-emerald-500/40', broker: status.Connected.broker };
  }
  if (status === 'Connecting') return { text: 'CONNECTING', color: 'bg-amber-500', glow: 'shadow-amber-500/40', broker: '' };
  if (status === 'Disconnected') return { text: 'OFFLINE', color: 'bg-stone-500', glow: '', broker: '' };
  return { text: 'ERROR', color: 'bg-rose-500', glow: 'shadow-rose-500/40', broker: '' };
}

function positionStatusText(status: PositionStatus): string {
  switch (status) {
    case 'PendingEntry': return 'PENDING';
    case 'Open': return 'LIVE';
    case 'PendingExit': return 'CLOSING';
    case 'Closed': return 'CLOSED';
    default: return status;
  }
}

function spreadCompressionPct(entry_spread: number, current_spread: number): string {
  if (entry_spread <= 0) return '0%';
  const compression = (1.0 - current_spread / entry_spread) * 100;
  return `${compression.toFixed(1)}%`;
}

function calcNetPnl(pos: Position): number {
  const exitOrCurrent = pos.exit_price ?? pos.current_bid;
  const gross = (exitOrCurrent - pos.entry_price) * 100 * pos.qty;
  const commission = 2 * pos.commission_per_contract * pos.qty;
  return gross - commission;
}

// ─── Component ───────────────────────────────────────────────────

export default function ExecutionPanel() {
  const [ibStatus, setIbStatus] = useState<BrokerStatus>('Disconnected');
  const [positions, setPositions] = useState<PositionSummary | null>(null);
  const [processes, setProcesses] = useState<ProcessStatus>({});
  const [signals, setSignals] = useState<Array<{ time: string; symbol: string; action: string; price: number }>>([]);
  const [logs, setLogs] = useState<string[]>([]);
  const [connecting, setConnecting] = useState(false);
  const [tauriReady, setTauriReady] = useState(false);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  // Init Tauri on mount
  useEffect(() => {
    initTauri().then(() => {
      setTauriReady(isTauri() && !!tauriInvoke);
    });
  }, []);

  // Set up Tauri event listeners
  useEffect(() => {
    if (!tauriReady || !tauriListen) return;

    const unlisteners: Array<() => void> = [];

    const setupListeners = async () => {
      if (!tauriListen) return;

      unlisteners.push(
        await tauriListen('ib_status', (e) => {
          const payload = e.payload as { status: BrokerStatus };
          setIbStatus(payload.status);
        })
      );

      unlisteners.push(
        await tauriListen('position_opened', () => {
          refreshPositions();
        })
      );

      unlisteners.push(
        await tauriListen('position_closed', () => {
          refreshPositions();
        })
      );

      unlisteners.push(
        await tauriListen('signal_accepted', (e) => {
          const payload = e.payload as { symbol: string; limit_price: number };
          setSignals((prev) => [
            { time: new Date().toLocaleTimeString(), symbol: payload.symbol, action: 'BUY', price: payload.limit_price },
            ...prev.slice(0, 49),
          ]);
        })
      );

      unlisteners.push(
        await tauriListen('signal_rejected', (e) => {
          const payload = e.payload as { symbol: string; reason: string };
          setLogs((prev) => [`[REJECTED] ${payload.symbol}: ${payload.reason}`, ...prev.slice(0, 99)]);
        })
      );

      unlisteners.push(
        await tauriListen('process_log', (e) => {
          const payload = e.payload as { name: string; line: string };
          setLogs((prev) => [`[${payload.name.toUpperCase()}] ${payload.line}`, ...prev.slice(0, 99)]);
        })
      );

      unlisteners.push(
        await tauriListen('process_status', (e) => {
          const payload = e.payload as { name: string; status: ProcessStatus[string] };
          setProcesses((prev) => ({ ...prev, [payload.name]: payload.status }));
        })
      );

      unlisteners.push(
        await tauriListen('position_updated', () => {
          refreshPositions();
        })
      );

      unlisteners.push(
        await tauriListen('engine_error', (e) => {
          const payload = e.payload as { message: string };
          setLogs((prev) => [`[ENGINE ERROR] ${payload.message}`, ...prev.slice(0, 99)]);
        })
      );
    };

    setupListeners();
    return () => unlisteners.forEach((fn) => fn());
  }, [tauriReady]);

  // Poll positions every second
  useEffect(() => {
    if (!tauriReady) return;
    refreshPositions();
    pollRef.current = setInterval(refreshPositions, 1000);
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, [tauriReady]);

  const refreshPositions = useCallback(async () => {
    if (!tauriInvoke) return;
    try {
      const summary = (await tauriInvoke('get_positions')) as PositionSummary;
      setPositions(summary);
    } catch (err) {
      console.error('Failed to fetch positions:', err);
    }
  }, []);

  const handleConnectIb = async () => {
    if (!tauriInvoke) return;
    setConnecting(true);
    try {
      await tauriInvoke('connect_ib');
    } catch (err: any) {
      setLogs((prev) => [`[ERROR] IB connect failed: ${err?.message || err}`, ...prev.slice(0, 99)]);
    } finally {
      setConnecting(false);
    }
  };

  const handleDisconnectIb = async () => {
    if (!tauriInvoke) return;
    await tauriInvoke('disconnect_ib');
  };

  const handleForceExit = async (positionId: string) => {
    if (!tauriInvoke) return;
    if (!window.confirm('Force close this position?')) return;
    await tauriInvoke('force_exit', { positionId });
    refreshPositions();
  };

  const handleLiquidateAll = async () => {
    if (!tauriInvoke) return;
    if (!window.confirm('EMERGENCY LIQUIDATE ALL POSITIONS?')) return;
    await tauriInvoke('force_exit_all');
    refreshPositions();
  };

  const handleStartBrain = async () => {
    if (!tauriInvoke) return;
    try {
      await tauriInvoke('start_brain');
    } catch (err: any) {
      setLogs((prev) => [`[ERROR] Brain start failed: ${err?.message || err}`, ...prev.slice(0, 99)]);
    }
  };

  const handleStartScreener = async () => {
    if (!tauriInvoke) return;
    try {
      await tauriInvoke('start_screener');
    } catch (err: any) {
      setLogs((prev) => [`[ERROR] Screener start failed: ${err?.message || err}`, ...prev.slice(0, 99)]);
    }
  };

  const handleStopProcess = async (name: string) => {
    if (!tauriInvoke) return;
    await tauriInvoke('stop_process', { name });
  };

  // ── Non-Tauri fallback ──
  if (!tauriReady) {
    return (
      <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 p-8 text-center">
        <div className="mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-full bg-amber-400/10">
          <svg className="h-8 w-8 text-amber-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z" />
          </svg>
        </div>
        <h3 className="text-xl font-semibold text-stone-100">Execution Engine</h3>
        <p className="mt-2 text-sm text-stone-400">
          The IB execution engine requires the Tauri desktop app.
          <br />
          Run <code className="rounded bg-stone-800 px-2 py-0.5 text-amber-300">npm run tauri:dev</code> to launch.
        </p>
      </div>
    );
  }

  const ibBadge = statusBadge(ibStatus);
  const openPositions = positions?.positions.filter((p) => p.status === 'Open' || p.status === 'PendingEntry') ?? [];
  const closedPositions = positions?.positions.filter((p) => p.status === 'Closed') ?? [];

  return (
    <div className="space-y-6">
      {/* ── IB Connection + P&L Header ── */}
      <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 shadow-[0_22px_80px_rgba(0,0,0,0.35)] backdrop-blur">
        <div className="flex items-center justify-between border-b border-stone-800/80 px-6 py-5">
          <div className="flex items-center gap-4">
            <div className={`h-3 w-3 rounded-full ${ibBadge.color} shadow-lg ${ibBadge.glow}`} />
            <div>
              <h2 className="text-lg font-semibold text-stone-100">Execution Engine</h2>
              <p className="text-xs uppercase tracking-[0.2em] text-stone-500">{ibBadge.text}</p>
            </div>
          </div>
          <div className="flex items-center gap-3">
            {ibStatus === 'Disconnected' ? (
              <button
                onClick={handleConnectIb}
                disabled={connecting}
                className="rounded-2xl border border-emerald-500/40 bg-emerald-500/10 px-5 py-2.5 text-sm font-medium text-emerald-300 transition hover:bg-emerald-500/20 disabled:opacity-50"
              >
                {connecting ? 'Connecting...' : 'Connect Broker'}
              </button>
            ) : typeof ibStatus === 'object' && 'Connected' in ibStatus ? (
              <button
                onClick={handleDisconnectIb}
                className="rounded-2xl border border-stone-700 bg-stone-900 px-5 py-2.5 text-sm font-medium text-stone-400 transition hover:border-rose-400/40 hover:text-rose-300"
              >
                Disconnect
              </button>
            ) : null}
          </div>
        </div>

        {/* P&L Stats */}
        <div className="grid grid-cols-2 gap-4 p-6 md:grid-cols-5">
          <div className="rounded-2xl border border-stone-800 bg-stone-900/40 p-4">
            <p className="text-xs uppercase tracking-[0.2em] text-stone-500">Open</p>
            <p className="mt-1 text-2xl font-semibold text-stone-100">{positions?.total_open ?? 0}</p>
          </div>
          <div className="rounded-2xl border border-stone-800 bg-stone-900/40 p-4">
            <p className="text-xs uppercase tracking-[0.2em] text-stone-500">Closed</p>
            <p className="mt-1 text-2xl font-semibold text-stone-100">{positions?.total_closed ?? 0}</p>
          </div>
          <div className="rounded-2xl border border-stone-800 bg-stone-900/40 p-4">
            <p className="text-xs uppercase tracking-[0.2em] text-stone-500">Net P&L</p>
            <p className={`mt-1 text-2xl font-semibold ${pnlColor(positions?.total_net_pnl ?? 0)}`}>
              {formatPnl(positions?.total_net_pnl ?? 0)}
            </p>
          </div>
          <div className="rounded-2xl border border-stone-800 bg-stone-900/40 p-4">
            <p className="text-xs uppercase tracking-[0.2em] text-stone-500">Gross P&L</p>
            <p className={`mt-1 text-2xl font-semibold ${pnlColor(positions?.total_gross_pnl ?? 0)}`}>
              {formatPnl(positions?.total_gross_pnl ?? 0)}
            </p>
          </div>
          <div className="rounded-2xl border border-stone-800 bg-stone-900/40 p-4">
            <p className="text-xs uppercase tracking-[0.2em] text-stone-500">Commission</p>
            <p className="mt-1 text-2xl font-semibold text-rose-400">
              -${(positions?.total_commission ?? 0).toFixed(2)}
            </p>
          </div>
        </div>
      </div>

      {/* ── Open Positions ── */}
      {openPositions.length > 0 && (
        <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 shadow-[0_22px_80px_rgba(0,0,0,0.35)] backdrop-blur">
          <div className="flex items-center justify-between border-b border-stone-800/80 px-6 py-5">
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-emerald-400/10 text-emerald-300">
                <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <circle cx="12" cy="12" r="10" />
                  <path d="M12 6v6l4 2" />
                </svg>
              </div>
              <h2 className="text-lg font-semibold text-stone-100">Open Positions</h2>
            </div>
            <button
              onClick={handleLiquidateAll}
              className="rounded-2xl border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-sm font-medium text-rose-300 transition hover:bg-rose-500/20"
            >
              Liquidate All
            </button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-stone-800/80 text-left text-xs uppercase tracking-[0.2em] text-stone-500">
                  <th className="px-6 py-3">Symbol</th>
                  <th className="px-4 py-3">Type</th>
                  <th className="px-4 py-3 text-right">Entry</th>
                  <th className="px-4 py-3 text-right">Bid</th>
                  <th className="px-4 py-3 text-right">Ask</th>
                  <th className="px-4 py-3 text-right">Spread</th>
                  <th className="px-4 py-3 text-right">Compression</th>
                  <th className="px-4 py-3 text-right">Net P&L</th>
                  <th className="px-4 py-3">Status</th>
                  <th className="px-4 py-3" />
                </tr>
              </thead>
              <tbody>
                {openPositions.map((pos) => {
                  const netPnl = calcNetPnl(pos);
                  return (
                    <tr key={pos.id} className="border-b border-stone-800/40 hover:bg-stone-900/40">
                      <td className="px-6 py-4 font-medium text-stone-100">{pos.underlying}</td>
                      <td className="px-4 py-4">
                        <span
                          className={`rounded-lg px-2 py-1 text-xs font-medium ${
                            pos.option_type === 'C'
                              ? 'bg-emerald-500/10 text-emerald-300'
                              : 'bg-rose-500/10 text-rose-300'
                          }`}
                        >
                          {pos.option_type === 'C' ? 'CALL' : 'PUT'}
                        </span>
                      </td>
                      <td className="px-4 py-4 text-right text-stone-300">${pos.entry_price.toFixed(2)}</td>
                      <td className="px-4 py-4 text-right text-stone-300">${pos.current_bid.toFixed(2)}</td>
                      <td className="px-4 py-4 text-right text-stone-300">${pos.current_ask.toFixed(2)}</td>
                      <td className="px-4 py-4 text-right text-stone-300">${pos.current_spread.toFixed(2)}</td>
                      <td className="px-4 py-4 text-right text-amber-300">
                        {spreadCompressionPct(pos.entry_spread, pos.current_spread)}
                      </td>
                      <td className={`px-4 py-4 text-right font-medium ${pnlColor(netPnl)}`}>{formatPnl(netPnl)}</td>
                      <td className="px-4 py-4">
                        <span className="rounded-lg bg-emerald-500/10 px-2 py-1 text-xs font-medium text-emerald-300">
                          {positionStatusText(pos.status)}
                        </span>
                      </td>
                      <td className="px-4 py-4">
                        <button
                          onClick={() => handleForceExit(pos.id)}
                          className="rounded-xl border border-stone-700 px-3 py-1.5 text-xs text-stone-400 transition hover:border-rose-400/40 hover:text-rose-300"
                        >
                          Close
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ── Closed Positions ── */}
      {closedPositions.length > 0 && (
        <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 shadow-[0_22px_80px_rgba(0,0,0,0.35)] backdrop-blur">
          <div className="flex items-center gap-3 border-b border-stone-800/80 px-6 py-5">
            <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-stone-800/60 text-stone-400">
              <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M9 11l3 3L22 4" />
                <path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11" />
              </svg>
            </div>
            <h2 className="text-lg font-semibold text-stone-100">Trade History</h2>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-stone-800/80 text-left text-xs uppercase tracking-[0.2em] text-stone-500">
                  <th className="px-6 py-3">Symbol</th>
                  <th className="px-4 py-3">Type</th>
                  <th className="px-4 py-3 text-right">Entry</th>
                  <th className="px-4 py-3 text-right">Exit</th>
                  <th className="px-4 py-3 text-right">Net P&L</th>
                  <th className="px-4 py-3">Exit Reason</th>
                </tr>
              </thead>
              <tbody>
                {closedPositions.slice(0, 20).map((pos) => {
                  const netPnl = calcNetPnl(pos);
                  return (
                    <tr key={pos.id} className="border-b border-stone-800/40">
                      <td className="px-6 py-3 font-medium text-stone-300">{pos.underlying}</td>
                      <td className="px-4 py-3">
                        <span
                          className={`rounded-lg px-2 py-1 text-xs ${
                            pos.option_type === 'C'
                              ? 'bg-emerald-500/10 text-emerald-400'
                              : 'bg-rose-500/10 text-rose-400'
                          }`}
                        >
                          {pos.option_type === 'C' ? 'C' : 'P'}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right text-stone-400">${pos.entry_price.toFixed(2)}</td>
                      <td className="px-4 py-3 text-right text-stone-400">${(pos.exit_price ?? 0).toFixed(2)}</td>
                      <td className={`px-4 py-3 text-right font-medium ${pnlColor(netPnl)}`}>{formatPnl(netPnl)}</td>
                      <td className="px-4 py-3 text-xs text-stone-500">{pos.exit_reason?.replace(/([A-Z])/g, ' $1').trim()}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ── Process Control + Signal Log ── */}
      <div className="grid gap-6 lg:grid-cols-2">
        {/* Process Control */}
        <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 shadow-[0_22px_80px_rgba(0,0,0,0.35)] backdrop-blur">
          <div className="flex items-center gap-3 border-b border-stone-800/80 px-6 py-5">
            <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-sky-400/10 text-sky-300">
              <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <rect x="2" y="3" width="20" height="14" rx="2" ry="2" />
                <path d="M8 21h8M12 17v4" />
              </svg>
            </div>
            <h2 className="text-lg font-semibold text-stone-100">Process Control</h2>
          </div>
          <div className="space-y-3 p-6">
            {/* Brain */}
            <div className="flex items-center justify-between rounded-2xl border border-stone-800 bg-stone-900/40 px-4 py-3">
              <div className="flex items-center gap-3">
                <div
                  className={`h-2.5 w-2.5 rounded-full ${
                    processes.brain && typeof processes.brain === 'object' && 'Running' in processes.brain
                      ? 'bg-emerald-400'
                      : 'bg-stone-600'
                  }`}
                />
                <span className="text-sm font-medium text-stone-200">Brain Engine</span>
              </div>
              {processes.brain && typeof processes.brain === 'object' && 'Running' in processes.brain ? (
                <button
                  onClick={() => handleStopProcess('brain')}
                  className="rounded-xl border border-rose-500/30 px-3 py-1.5 text-xs text-rose-300 transition hover:bg-rose-500/10"
                >
                  Stop
                </button>
              ) : (
                <button
                  onClick={handleStartBrain}
                  className="rounded-xl border border-emerald-500/30 px-3 py-1.5 text-xs text-emerald-300 transition hover:bg-emerald-500/10"
                >
                  Start
                </button>
              )}
            </div>

            {/* Screener */}
            <div className="flex items-center justify-between rounded-2xl border border-stone-800 bg-stone-900/40 px-4 py-3">
              <div className="flex items-center gap-3">
                <div
                  className={`h-2.5 w-2.5 rounded-full ${
                    processes.screener && typeof processes.screener === 'object' && 'Running' in processes.screener
                      ? 'bg-emerald-400'
                      : 'bg-stone-600'
                  }`}
                />
                <span className="text-sm font-medium text-stone-200">Screener</span>
              </div>
              {processes.screener && typeof processes.screener === 'object' && 'Running' in processes.screener ? (
                <button
                  onClick={() => handleStopProcess('screener')}
                  className="rounded-xl border border-rose-500/30 px-3 py-1.5 text-xs text-rose-300 transition hover:bg-rose-500/10"
                >
                  Stop
                </button>
              ) : (
                <button
                  onClick={handleStartScreener}
                  className="rounded-xl border border-emerald-500/30 px-3 py-1.5 text-xs text-emerald-300 transition hover:bg-emerald-500/10"
                >
                  Start
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Signal Log */}
        <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 shadow-[0_22px_80px_rgba(0,0,0,0.35)] backdrop-blur">
          <div className="flex items-center gap-3 border-b border-stone-800/80 px-6 py-5">
            <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-amber-400/10 text-amber-300">
              <svg className="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z" />
                <polyline points="22,6 12,13 2,6" />
              </svg>
            </div>
            <h2 className="text-lg font-semibold text-stone-100">Signal Feed</h2>
          </div>
          <div className="h-64 overflow-y-auto p-4 font-mono text-xs">
            {signals.length === 0 && logs.length === 0 && (
              <p className="text-stone-500">Waiting for signals from the brain...</p>
            )}
            {signals.map((sig, i) => (
              <div key={`sig-${i}`} className="flex gap-2 py-0.5">
                <span className="text-stone-500">{sig.time}</span>
                <span className="text-emerald-400">{sig.action}</span>
                <span className="text-amber-300">{sig.symbol}</span>
                <span className="text-stone-400">@ ${sig.price.toFixed(2)}</span>
              </div>
            ))}
            {logs.map((line, i) => (
              <div key={`log-${i}`} className="py-0.5 text-stone-500">
                {line}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

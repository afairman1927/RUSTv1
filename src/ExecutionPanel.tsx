/**
 * Athena Execution Panel — REDUX
 * ──────────────────────────────
 * Full visual overhaul with:
 *  - Glassmorphic dark cyberpunk aesthetic
 *  - Signal acquisition animation (targeting reticle + scan effect)
 *  - "Rocket launch" contract-to-queue animation using Framer Motion
 *  - Live position cards with glow pulse on P&L changes
 *  - Animated signal feed with particle trail effect
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'motion/react';

// ── Tauri API helpers ─────────────────────────────────────────────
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

// ── Types ─────────────────────────────────────────────────────────

type BrokerStatus = 'Disconnected' | 'Connecting' | { Connected: { broker: string; paper: boolean } } | { Error: string };
type PositionStatus = 'PendingEntry' | 'Open' | 'PendingExit' | 'Closed';
type ExitReason = 'SpreadTightened' | 'ProfitTarget' | 'StopLoss' | 'SpreadBlowout' | 'EodForceClose' | 'MaxHoldTime' | 'ManualClose';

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

interface LiveSignal {
  id: string;
  time: string;
  symbol: string;
  action: string;
  price: number;
  ts: number;
}

// ── Utility ───────────────────────────────────────────────────────

function formatPnl(value: number): string {
  const sign = value >= 0 ? '+' : '';
  return `${sign}$${value.toFixed(2)}`;
}

function pnlColor(value: number): string {
  if (value > 0) return 'text-emerald-400';
  if (value < 0) return 'text-rose-400';
  return 'text-slate-400';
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

function statusBadge(status: BrokerStatus) {
  if (typeof status === 'object' && 'Connected' in status) {
    const label = `${status.Connected.broker}${status.Connected.paper ? ' · PAPER' : ' · LIVE'}`;
    return { text: label, dot: 'bg-emerald-400', glow: 'shadow-emerald-400/60', ring: 'ring-emerald-400/30' };
  }
  if (status === 'Connecting') return { text: 'CONNECTING', dot: 'bg-amber-400', glow: 'shadow-amber-400/60', ring: 'ring-amber-400/30' };
  if (status === 'Disconnected') return { text: 'OFFLINE', dot: 'bg-slate-500', glow: '', ring: 'ring-slate-600/30' };
  return { text: 'ERROR', dot: 'bg-rose-500', glow: 'shadow-rose-500/60', ring: 'ring-rose-500/30' };
}

function isProcessRunning(proc: ProcessStatus[string]): boolean {
  return !!(proc && typeof proc === 'object' && 'Running' in proc);
}

// ── Subcomponents ─────────────────────────────────────────────────

/** Animated scanning reticle that plays when a signal is acquired */
function AcquisitionReticle({ active }: { active: boolean; key?: React.Key }) {
  return (
    <AnimatePresence>
      {active && (
        <motion.div
          className="pointer-events-none absolute inset-0 z-10"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0, transition: { duration: 0.4 } }}
        >
          {/* Corner brackets */}
          {['top-0 left-0', 'top-0 right-0', 'bottom-0 left-0', 'bottom-0 right-0'].map((pos, i) => (
            <motion.div
              key={i}
              className={`absolute ${pos} h-5 w-5`}
              initial={{ scale: 1.5, opacity: 0 }}
              animate={{ scale: 1, opacity: 1 }}
              transition={{ delay: i * 0.04, type: 'spring', stiffness: 400 }}
            >
              <svg viewBox="0 0 20 20" className="h-full w-full text-cyan-400">
                {i === 0 && <><line x1="0" y1="8" x2="0" y2="0" stroke="currentColor" strokeWidth="2"/><line x1="0" y1="0" x2="8" y2="0" stroke="currentColor" strokeWidth="2"/></>}
                {i === 1 && <><line x1="20" y1="8" x2="20" y2="0" stroke="currentColor" strokeWidth="2"/><line x1="20" y1="0" x2="12" y2="0" stroke="currentColor" strokeWidth="2"/></>}
                {i === 2 && <><line x1="0" y1="12" x2="0" y2="20" stroke="currentColor" strokeWidth="2"/><line x1="0" y1="20" x2="8" y2="20" stroke="currentColor" strokeWidth="2"/></>}
                {i === 3 && <><line x1="20" y1="12" x2="20" y2="20" stroke="currentColor" strokeWidth="2"/><line x1="20" y1="20" x2="12" y2="20" stroke="currentColor" strokeWidth="2"/></>}
              </svg>
            </motion.div>
          ))}
          {/* Horizontal scan line */}
          <motion.div
            className="absolute left-0 right-0 h-px bg-cyan-400/60"
            style={{ boxShadow: '0 0 8px 1px rgba(34,211,238,0.5)' }}
            animate={{ top: ['0%', '100%', '0%'] }}
            transition={{ duration: 0.8, ease: 'linear', repeat: Infinity }}
          />
          {/* Border glow */}
          <div className="absolute inset-0 rounded-2xl ring-1 ring-cyan-400/50" style={{ boxShadow: '0 0 20px rgba(34,211,238,0.25) inset' }} />
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/** Particle trail that fires off when a signal launches */
function RocketParticles({ firing }: { firing: boolean }) {
  const particles = Array.from({ length: 8 });
  return (
    <AnimatePresence>
      {firing && (
        <div className="pointer-events-none absolute inset-0 overflow-hidden">
          {particles.map((_, i) => (
            <motion.div
              key={i}
              className="absolute rounded-full bg-cyan-400"
              style={{
                width: Math.random() * 4 + 2,
                height: Math.random() * 4 + 2,
                left: `${30 + Math.random() * 40}%`,
                top: '50%',
              }}
              initial={{ opacity: 1, x: 0, y: 0, scale: 1 }}
              animate={{
                opacity: 0,
                x: (Math.random() - 0.5) * 80,
                y: (Math.random() - 0.5) * 40 - 20,
                scale: 0,
              }}
              transition={{ duration: 0.5 + Math.random() * 0.3, delay: i * 0.03 }}
            />
          ))}
        </div>
      )}
    </AnimatePresence>
  );
}

/** A single animated signal item that slides in from the right */
function SignalRow({ signal }: { signal: LiveSignal; key?: React.Key }) {
  return (
    <motion.div
      layout
      initial={{ x: 60, opacity: 0, scale: 0.95 }}
      animate={{ x: 0, opacity: 1, scale: 1 }}
      exit={{ x: -20, opacity: 0, height: 0, marginBottom: 0 }}
      transition={{ type: 'spring', stiffness: 500, damping: 30 }}
      className="flex items-center gap-3 rounded-xl border border-cyan-500/20 bg-cyan-500/5 px-3 py-2 font-mono text-xs"
    >
      <span className="text-slate-500">{signal.time}</span>
      <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 font-bold text-emerald-400">{signal.action}</span>
      <span className="font-bold text-cyan-300">{signal.symbol}</span>
      <span className="ml-auto text-amber-300">@&nbsp;${signal.price.toFixed(2)}</span>
      <motion.div
        className="h-1.5 w-1.5 rounded-full bg-cyan-400"
        animate={{ opacity: [1, 0.2, 1], scale: [1, 0.7, 1] }}
        transition={{ duration: 1.2, repeat: 3 }}
      />
    </motion.div>
  );
}

/** Position card with P&L glow pulse */
function PositionCard({ pos, onClose }: { pos: Position; onClose: () => void; key?: React.Key }) {
  const netPnl = calcNetPnl(pos);
  const prevPnl = useRef(netPnl);
  const [flashing, setFlashing] = useState(false);

  useEffect(() => {
    if (Math.abs(netPnl - prevPnl.current) > 0.01) {
      setFlashing(true);
      setTimeout(() => setFlashing(false), 600);
      prevPnl.current = netPnl;
    }
  }, [netPnl]);

  const isCall = pos.option_type === 'C';
  const glowColor = netPnl > 0 ? 'shadow-emerald-500/30' : netPnl < 0 ? 'shadow-rose-500/30' : 'shadow-transparent';

  return (
    <motion.div
      layout
      initial={{ y: -16, opacity: 0, scale: 0.97 }}
      animate={{ y: 0, opacity: 1, scale: 1 }}
      exit={{ y: 16, opacity: 0, scale: 0.95 }}
      transition={{ type: 'spring', stiffness: 380, damping: 28 }}
      className={`relative overflow-hidden rounded-2xl border border-slate-700/60 bg-slate-900/60 p-4 shadow-xl backdrop-blur transition-shadow duration-500 ${glowColor}`}
      style={{ boxShadow: flashing ? (netPnl > 0 ? '0 0 30px rgba(16,185,129,0.4)' : '0 0 30px rgba(244,63,94,0.4)') : undefined }}
    >
      {/* Background grid lines */}
      <div className="pointer-events-none absolute inset-0 opacity-[0.03]"
        style={{ backgroundImage: 'linear-gradient(rgba(255,255,255,0.5) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.5) 1px, transparent 1px)', backgroundSize: '20px 20px' }}
      />

      <div className="relative flex items-center justify-between">
        <div className="flex items-center gap-3">
          {/* Live pulse indicator */}
          <div className="relative flex h-3 w-3">
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-40" />
            <span className="relative inline-flex h-3 w-3 rounded-full bg-emerald-400" />
          </div>
          <div>
            <p className="font-mono text-sm font-bold tracking-wide text-slate-100">{pos.underlying}</p>
            <p className="text-xs text-slate-500">{pos.symbol}</p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <span className={`rounded-lg px-2 py-0.5 text-xs font-bold ${isCall ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-300'}`}>
            {isCall ? 'CALL' : 'PUT'}
          </span>
          <motion.span
            key={netPnl.toFixed(2)}
            initial={{ scale: 1.15 }}
            animate={{ scale: 1 }}
            className={`font-mono text-sm font-bold ${pnlColor(netPnl)}`}
          >
            {formatPnl(netPnl)}
          </motion.span>
          <button
            onClick={onClose}
            className="rounded-lg border border-slate-700 px-2 py-1 text-xs text-slate-400 transition hover:border-rose-400/50 hover:text-rose-300"
          >
            ✕
          </button>
        </div>
      </div>

      {/* Stats row */}
      <div className="mt-3 grid grid-cols-4 gap-2 text-center font-mono">
        {[
          { label: 'Entry', val: `$${pos.entry_price.toFixed(2)}` },
          { label: 'Bid', val: `$${pos.current_bid.toFixed(2)}` },
          { label: 'Ask', val: `$${pos.current_ask.toFixed(2)}` },
          { label: 'Compression', val: spreadCompressionPct(pos.entry_spread, pos.current_spread), accent: true },
        ].map(({ label, val, accent }) => (
          <div key={label} className="rounded-lg bg-slate-800/60 px-2 py-1.5">
            <p className="text-[9px] uppercase tracking-widest text-slate-600">{label}</p>
            <p className={`text-xs font-semibold ${accent ? 'text-amber-300' : 'text-slate-300'}`}>{val}</p>
          </div>
        ))}
      </div>
    </motion.div>
  );
}

/** Animated stat tile */
function StatTile({ label, value, accent = 'neutral' }: { label: string; value: string; accent?: 'positive' | 'negative' | 'neutral' | 'warn' }) {
  const colors = {
    positive: 'text-emerald-400 border-emerald-500/20 bg-emerald-500/5',
    negative: 'text-rose-400 border-rose-500/20 bg-rose-500/5',
    neutral: 'text-slate-200 border-slate-700/50 bg-slate-800/40',
    warn: 'text-amber-300 border-amber-500/20 bg-amber-500/5',
  };
  return (
    <div className={`rounded-xl border px-4 py-3 ${colors[accent]}`}>
      <p className="text-[10px] uppercase tracking-[0.22em] text-slate-500">{label}</p>
      <motion.p
        key={value}
        initial={{ y: -4, opacity: 0 }}
        animate={{ y: 0, opacity: 1 }}
        className={`mt-1 font-mono text-xl font-bold ${colors[accent].split(' ')[0]}`}
      >
        {value}
      </motion.p>
    </div>
  );
}

/** Process status pill */
function ProcessPill({
  label, icon, running, onStart, onStop,
}: {
  label: string; icon: React.ReactNode; running: boolean; onStart: () => void; onStop: () => void;
}) {
  return (
    <div className={`flex items-center justify-between rounded-xl border px-4 py-3 transition-all duration-300 ${
      running ? 'border-emerald-500/30 bg-emerald-500/5' : 'border-slate-700/50 bg-slate-800/30'
    }`}>
      <div className="flex items-center gap-3">
        <div className="relative flex h-2.5 w-2.5">
          {running && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-50" />}
          <span className={`relative inline-flex h-2.5 w-2.5 rounded-full transition-colors ${running ? 'bg-emerald-400' : 'bg-slate-600'}`} />
        </div>
        <span className="text-sm text-slate-300">{icon}</span>
        <span className="text-sm font-medium text-slate-200">{label}</span>
      </div>
      {running ? (
        <button onClick={onStop} className="rounded-lg border border-rose-500/30 px-3 py-1 text-xs font-medium text-rose-400 transition hover:bg-rose-500/10">
          Stop
        </button>
      ) : (
        <button onClick={onStart} className="rounded-lg border border-emerald-500/30 px-3 py-1 text-xs font-medium text-emerald-400 transition hover:bg-emerald-500/10">
          Start
        </button>
      )}
    </div>
  );
}

// ── Main Component ────────────────────────────────────────────────

export default function ExecutionPanel() {
  const [ibStatus, setIbStatus] = useState<BrokerStatus>('Disconnected');
  const [positions, setPositions] = useState<PositionSummary | null>(null);
  const [processes, setProcesses] = useState<ProcessStatus>({});
  const [signals, setSignals] = useState<LiveSignal[]>([]);
  const [logs, setLogs] = useState<string[]>([]);
  const [connecting, setConnecting] = useState(false);
  const [tauriReady, setTauriReady] = useState(false);
  const [lastSignalFiring, setLastSignalFiring] = useState(false);
  const [acquiringSymbol, setAcquiringSymbol] = useState<string | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const signalIdCounter = useRef(0);

  useEffect(() => {
    initTauri().then(() => setTauriReady(isTauri() && !!tauriInvoke));
  }, []);

  const refreshPositions = useCallback(async () => {
    if (!tauriInvoke) return;
    try {
      const summary = (await tauriInvoke('get_positions')) as PositionSummary;
      setPositions(summary);
    } catch (err) {
      console.error('Failed to fetch positions:', err);
    }
  }, []);

  useEffect(() => {
    if (!tauriReady || !tauriListen) return;
    const unlisteners: Array<() => void> = [];

    const setup = async () => {
      if (!tauriListen) return;

      unlisteners.push(await tauriListen('ib_status', (e) => {
        setIbStatus((e.payload as { status: BrokerStatus }).status);
      }));
      unlisteners.push(await tauriListen('position_opened', () => refreshPositions()));
      unlisteners.push(await tauriListen('position_closed', () => refreshPositions()));
      unlisteners.push(await tauriListen('position_updated', () => refreshPositions()));

      unlisteners.push(await tauriListen('signal_accepted', (e) => {
        const payload = e.payload as { symbol: string; limit_price: number };
        const id = `sig-${++signalIdCounter.current}`;

        // Acquisition animation
        setAcquiringSymbol(payload.symbol);
        setTimeout(() => {
          setAcquiringSymbol(null);
          setLastSignalFiring(true);
          setTimeout(() => setLastSignalFiring(false), 600);
        }, 700);

        setSignals((prev: LiveSignal[]) => [
          {
            id,
            time: new Date().toLocaleTimeString('en-US', { hour12: false }),
            symbol: payload.symbol,
            action: 'BUY',
            price: payload.limit_price,
            ts: Date.now(),
          },
          ...prev.slice(0, 29),
        ]);
      }));

      unlisteners.push(await tauriListen('signal_rejected', (e) => {
        const payload = e.payload as { symbol: string; reason: string };
        setLogs((prev: string[]) => [`[REJECTED] ${payload.symbol}: ${payload.reason}`, ...prev.slice(0, 49)]);
      }));

      unlisteners.push(await tauriListen('process_log', (e) => {
        const payload = e.payload as { name: string; line: string };
        setLogs((prev: string[]) => [`[${payload.name.toUpperCase()}] ${payload.line}`, ...prev.slice(0, 49)]);
      }));

      unlisteners.push(await tauriListen('process_status', (e) => {
        const payload = e.payload as { name: string; status: ProcessStatus[string] };
        setProcesses((prev: ProcessStatus) => ({ ...prev, [payload.name]: payload.status }));
      }));

      unlisteners.push(await tauriListen('engine_error', (e) => {
        const payload = e.payload as { message: string };
        setLogs((prev: string[]) => [`[ENGINE ERROR] ${payload.message}`, ...prev.slice(0, 49)]);
      }));
    };

    setup();
    return () => unlisteners.forEach((fn) => fn());
  }, [tauriReady, refreshPositions]);

  useEffect(() => {
    if (!tauriReady) return;
    refreshPositions();
    pollRef.current = setInterval(refreshPositions, 1000);
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, [tauriReady, refreshPositions]);

  const handleConnectIb = async () => {
    if (!tauriInvoke) return;
    setConnecting(true);
    try { await tauriInvoke('connect_ib'); }
    catch (err: unknown) { 
      const msg = err instanceof Error ? err.message : String(err);
      setLogs((p: string[]) => [`[ERROR] IB connect failed: ${msg}`, ...p.slice(0, 49)]); 
    }
    finally { setConnecting(false); }
  };

  const handleForceExit = async (positionId: string) => {
    if (!tauriInvoke || !window.confirm('Force close this position?')) return;
    await tauriInvoke('force_exit', { positionId });
    refreshPositions();
  };

  const handleLiquidateAll = async () => {
    if (!tauriInvoke || !window.confirm('EMERGENCY LIQUIDATE ALL?')) return;
    await tauriInvoke('force_exit_all');
    refreshPositions();
  };

  // ── Non-Tauri fallback ──
  if (!tauriReady) {
    return (
      <div className="relative overflow-hidden rounded-3xl border border-slate-700/50 bg-slate-950 p-10 text-center shadow-2xl">
        <div className="pointer-events-none absolute inset-0 opacity-5"
          style={{ backgroundImage: 'linear-gradient(rgba(34,211,238,0.4) 1px, transparent 1px), linear-gradient(90deg, rgba(34,211,238,0.4) 1px, transparent 1px)', backgroundSize: '32px 32px' }} />
        <div className="relative z-10">
          <motion.div
            animate={{ rotate: 360 }}
            transition={{ duration: 8, repeat: Infinity, ease: 'linear' }}
            className="mx-auto mb-6 flex h-16 w-16 items-center justify-center rounded-full border border-cyan-500/30 bg-cyan-500/5"
          >
            <svg className="h-8 w-8 text-cyan-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
              <path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z" />
            </svg>
          </motion.div>
          <h3 className="text-xl font-bold text-slate-100">Execution Engine</h3>
          <p className="mt-2 text-sm text-slate-500">
            Requires the Tauri desktop environment.<br />
            Run <code className="rounded bg-slate-800 px-2 py-0.5 font-mono text-cyan-300">npm run tauri:dev</code> to launch.
          </p>
        </div>
      </div>
    );
  }

  const badge = statusBadge(ibStatus);
  const openPositions = positions?.positions.filter((p) => p.status === 'Open' || p.status === 'PendingEntry') ?? [];
  const closedPositions = positions?.positions.filter((p) => p.status === 'Closed') ?? [];
  const netPnl = positions?.total_net_pnl ?? 0;

  return (
    <div className="space-y-5 font-sans">

      {/* ══ Header: Connection + PnL Stats ══════════════════════════ */}
      <div className="relative overflow-hidden rounded-3xl border border-slate-700/50 bg-slate-950/90 shadow-2xl backdrop-blur-xl">
        {/* Ambient grid */}
        <div className="pointer-events-none absolute inset-0 opacity-[0.035]"
          style={{ backgroundImage: 'linear-gradient(rgba(34,211,238,0.8) 1px, transparent 1px), linear-gradient(90deg, rgba(34,211,238,0.8) 1px, transparent 1px)', backgroundSize: '28px 28px' }} />

        {/* Top bar */}
        <div className="relative flex items-center justify-between border-b border-slate-800/80 px-6 py-4">
          <div className="flex items-center gap-4">
            {/* Animated status dot */}
            <div className="relative flex h-3 w-3">
              {badge.dot !== 'bg-slate-500' && (
                <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${badge.dot}`} />
              )}
              <span className={`relative inline-flex h-3 w-3 rounded-full shadow-lg ${badge.dot} ${badge.glow}`} />
            </div>
            <div>
              <h2 className="text-sm font-bold tracking-widest text-slate-100 uppercase">Athena Execution Engine</h2>
              <p className="font-mono text-[10px] tracking-[0.25em] text-slate-500">{badge.text}</p>
            </div>
          </div>

          <div className="flex items-center gap-3">
            {ibStatus === 'Disconnected' && (
              <motion.button
                whileHover={{ scale: 1.03 }}
                whileTap={{ scale: 0.97 }}
                onClick={handleConnectIb}
                disabled={connecting}
                className="rounded-xl border border-cyan-500/40 bg-cyan-500/10 px-5 py-2 text-xs font-bold tracking-widest text-cyan-300 uppercase transition hover:bg-cyan-500/20 disabled:opacity-50"
              >
                {connecting ? 'Connecting...' : 'Connect Broker'}
              </motion.button>
            )}
            {typeof ibStatus === 'object' && 'Connected' in ibStatus && (
              <>
                <motion.button
                  whileHover={{ scale: 1.03 }}
                  whileTap={{ scale: 0.97 }}
                  onClick={handleLiquidateAll}
                  className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs font-bold tracking-widest text-rose-400 uppercase transition hover:bg-rose-500/20"
                >
                  ⚡ Flatten All
                </motion.button>
                <button
                  onClick={() => tauriInvoke?.('disconnect_ib')}
                  className="rounded-xl border border-slate-700 px-4 py-2 text-xs font-medium text-slate-500 transition hover:border-slate-600 hover:text-slate-300"
                >
                  Disconnect
                </button>
              </>
            )}
          </div>
        </div>

        {/* PnL stat tiles */}
        <div className="relative grid grid-cols-2 gap-3 p-5 md:grid-cols-5">
          <StatTile label="Open" value={String(positions?.total_open ?? 0)} accent="neutral" />
          <StatTile label="Closed" value={String(positions?.total_closed ?? 0)} accent="neutral" />
          <StatTile label="Net P&L" value={formatPnl(netPnl)} accent={netPnl > 0 ? 'positive' : netPnl < 0 ? 'negative' : 'neutral'} />
          <StatTile label="Gross P&L" value={formatPnl(positions?.total_gross_pnl ?? 0)} accent={(positions?.total_gross_pnl ?? 0) > 0 ? 'positive' : 'neutral'} />
          <StatTile label="Commission" value={`-$${(positions?.total_commission ?? 0).toFixed(2)}`} accent="warn" />
        </div>
      </div>

      {/* ══ Live Positions ══════════════════════════════════════════ */}
      <AnimatePresence>
        {openPositions.length > 0 && (
          <motion.div
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 12 }}
            className="space-y-3"
          >
            <div className="flex items-center gap-3 px-1">
              <div className="h-px flex-1 bg-gradient-to-r from-transparent via-slate-700 to-transparent" />
              <span className="font-mono text-[10px] tracking-[0.3em] text-slate-500 uppercase">Live Positions</span>
              <div className="h-px flex-1 bg-gradient-to-r from-transparent via-slate-700 to-transparent" />
            </div>
            <AnimatePresence mode="popLayout">
              {openPositions.map((pos: Position) => (
                <PositionCard key={pos.id} pos={pos} onClose={() => void handleForceExit(pos.id)} />
              ))}
            </AnimatePresence>
          </motion.div>
        )}
      </AnimatePresence>

      {/* ══ Signal Acquisition + Feed + Process Control ═════════════ */}
      <div className="grid gap-5 lg:grid-cols-5">

        {/* Signal Feed — 3 cols */}
        <div className="lg:col-span-3">
          <div className="relative overflow-hidden rounded-3xl border border-slate-700/50 bg-slate-950/90 shadow-2xl backdrop-blur-xl">
            <div className="pointer-events-none absolute inset-0 opacity-[0.025]"
              style={{ backgroundImage: 'linear-gradient(rgba(34,211,238,0.8) 1px, transparent 1px), linear-gradient(90deg, rgba(34,211,238,0.8) 1px, transparent 1px)', backgroundSize: '28px 28px' }} />

            {/* Signal acquisition panel */}
            <div className="relative border-b border-slate-800/80 p-5">
              <div className="mb-3 flex items-center gap-2">
                <motion.div
                  animate={acquiringSymbol ? { scale: [1, 1.2, 1], opacity: [0.6, 1, 0.6] } : {}}
                  transition={{ duration: 0.4, repeat: acquiringSymbol ? Infinity : 0 }}
                  className="h-2 w-2 rounded-full bg-cyan-400"
                />
                <span className="font-mono text-[10px] tracking-[0.3em] text-slate-500 uppercase">Signal Acquisition</span>
                {acquiringSymbol && (
                  <motion.span
                    initial={{ opacity: 0, x: 8 }}
                    animate={{ opacity: 1, x: 0 }}
                    className="font-mono text-xs font-bold text-cyan-300"
                  >
                    {acquiringSymbol}
                  </motion.span>
                )}
              </div>

              {/* Acquisition animation box */}
              <div className="relative flex h-24 items-center justify-center overflow-hidden rounded-2xl border border-slate-800/60 bg-slate-900/50">
                <AcquisitionReticle active={!!acquiringSymbol} />
                <RocketParticles firing={lastSignalFiring} />

                <AnimatePresence mode="wait">
                  {acquiringSymbol ? (
                    <motion.div
                      key="acquiring"
                      initial={{ scale: 0.8, opacity: 0 }}
                      animate={{ scale: 1, opacity: 1 }}
                      exit={{ 
                        scale: 1.3, 
                        x: 120, 
                        opacity: 0,
                        transition: { type: 'spring', stiffness: 600, damping: 20 }
                      }}
                      className="relative z-20 text-center"
                    >
                      <p className="font-mono text-xl font-black tracking-wider text-cyan-300">{acquiringSymbol}</p>
                      <p className="font-mono text-[10px] tracking-[0.4em] text-cyan-600 uppercase">Locking Target</p>
                    </motion.div>
                  ) : signals.length === 0 ? (
                    <motion.p
                      key="idle"
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      className="font-mono text-xs tracking-widest text-slate-700 uppercase"
                    >
                      Scanning...
                    </motion.p>
                  ) : (
                    <motion.div
                      key="last"
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      className="text-center"
                    >
                      <p className="font-mono text-[10px] text-slate-600 uppercase tracking-widest">Last Signal</p>
                      <p className="font-mono text-lg font-bold text-slate-400">{signals[0]?.symbol}</p>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            </div>

            {/* Signal list */}
            <div className="relative max-h-64 space-y-1.5 overflow-y-auto p-4">
              {signals.length === 0 && (
                <p className="py-4 text-center font-mono text-xs tracking-widest text-slate-700 uppercase">Awaiting signals from brain...</p>
              )}
              <AnimatePresence mode="popLayout">
                {signals.map((sig: LiveSignal) => (
                  <SignalRow key={sig.id} signal={sig} />
                ))}
              </AnimatePresence>
            </div>

            {/* Log console */}
            {logs.length > 0 && (
              <div className="relative border-t border-slate-800/60 p-4">
                <p className="mb-2 font-mono text-[9px] tracking-[0.3em] text-slate-600 uppercase">System Log</p>
                <div className="max-h-32 space-y-0.5 overflow-y-auto font-mono text-[10px] text-slate-600">
                  {logs.map((line: string, i: number) => (
                    <div key={i} className={`leading-relaxed ${line.startsWith('[REJECTED]') ? 'text-rose-700' : line.startsWith('[ENGINE ERROR]') ? 'text-rose-600' : ''}`}>
                      {line}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Process Control — 2 cols */}
        <div className="lg:col-span-2">
          <div className="relative overflow-hidden rounded-3xl border border-slate-700/50 bg-slate-950/90 shadow-2xl backdrop-blur-xl">
            <div className="border-b border-slate-800/80 px-6 py-4">
              <div className="flex items-center gap-2">
                <svg className="h-4 w-4 text-slate-500" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <rect x="2" y="3" width="20" height="14" rx="2" /><path d="M8 21h8M12 17v4" />
                </svg>
                <span className="font-mono text-[10px] tracking-[0.3em] text-slate-500 uppercase">Process Control</span>
              </div>
            </div>

            <div className="space-y-3 p-5">
              <ProcessPill
                label="Brain Engine"
                icon={<svg className="inline h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M9.5 2A2.5 2.5 0 0112 4.5v15a2.5 2.5 0 01-5 0V4.5A2.5 2.5 0 019.5 2z"/></svg>}
                running={isProcessRunning(processes.brain)}
                onStart={() => tauriInvoke?.('start_brain').catch(e => console.warn(e))}
                onStop={() => tauriInvoke?.('stop_process', { name: 'brain' }).catch(e => console.warn(e))}
              />
              <ProcessPill
                label="Screener"
                icon={<svg className="inline h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>}
                running={isProcessRunning(processes.screener)}
                onStart={() => tauriInvoke?.('start_screener').catch(e => console.warn(e))}
                onStop={() => tauriInvoke?.('stop_process', { name: 'screener' }).catch(e => console.warn(e))}
              />
            </div>

            {/* System latency indicator */}
            <div className="border-t border-slate-800/60 p-5">
              <p className="mb-3 font-mono text-[9px] tracking-[0.3em] text-slate-600 uppercase">Signal Path</p>
              <div className="space-y-2 font-mono text-[10px]">
                {[
                  { label: 'Brain → UDP', value: '< 0.1ms', color: 'text-emerald-400' },
                  { label: 'UDP → Rust', value: '< 0.1ms', color: 'text-emerald-400' },
                  { label: 'Rust → IB GW', value: '~local', color: 'text-cyan-400' },
                  { label: 'IB GW → Exchange', value: '~network', color: 'text-amber-400' },
                ].map(({ label, value, color }) => (
                  <div key={label} className="flex justify-between">
                    <span className="text-slate-600">{label}</span>
                    <span className={`font-bold ${color}`}>{value}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* ══ Trade History ══════════════════════════════════════════ */}
      <AnimatePresence>
        {closedPositions.length > 0 && (
          <motion.div
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            className="relative overflow-hidden rounded-3xl border border-slate-700/50 bg-slate-950/90 shadow-2xl backdrop-blur-xl"
          >
            <div className="border-b border-slate-800/80 px-6 py-4">
              <span className="font-mono text-[10px] tracking-[0.3em] text-slate-500 uppercase">Trade History</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-slate-800/60 text-left font-mono">
                    {['Symbol', 'Type', 'Entry', 'Exit', 'Net P&L', 'Reason'].map((h) => (
                      <th key={h} className="px-5 py-3 text-[9px] uppercase tracking-[0.25em] text-slate-600">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {closedPositions.slice(0, 15).map((pos: Position) => {
                    const netPnl = calcNetPnl(pos);
                    return (
                      <tr key={pos.id} className="border-b border-slate-800/30 transition hover:bg-slate-800/20">
                        <td className="px-5 py-3 font-mono font-semibold text-slate-300">{pos.underlying}</td>
                        <td className="px-5 py-3">
                          <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${pos.option_type === 'C' ? 'bg-emerald-500/10 text-emerald-400' : 'bg-rose-500/10 text-rose-400'}`}>
                            {pos.option_type === 'C' ? 'CALL' : 'PUT'}
                          </span>
                        </td>
                        <td className="px-5 py-3 font-mono text-slate-400">${pos.entry_price.toFixed(2)}</td>
                        <td className="px-5 py-3 font-mono text-slate-400">${(pos.exit_price ?? 0).toFixed(2)}</td>
                        <td className={`px-5 py-3 font-mono font-bold ${pnlColor(netPnl)}`}>{formatPnl(netPnl)}</td>
                        <td className="px-5 py-3 text-slate-600">{pos.exit_reason?.replace(/([A-Z])/g, ' $1').trim()}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Brain,
  CheckCircle2,
  Circle,
  Cpu,
  Gauge,
  Minus,
  Radio,
  ShieldAlert,
  Siren,
  Target,
  TrendingDown,
  TrendingUp,
  Waves,
  Zap,
} from 'lucide-react';

// ── Types ─────────────────────────────────────────────────────────────────────

type TickerQuote = {
  symbol: string;
  price: number;
  prev_close: number;
  change: number;
  change_pct: number;
  high: number;
  low: number;
};

type ActiveSignal = {
  signal_key: string;
  signal_type: string;
  entry_time: number;
  limit_price: number;
  trigger_vix: number;
  peak_vix: number;
  phase: number;
  active: boolean;
};

type SessionMode = 'SPIKE' | 'SLINGSHOT' | 'BOTH' | 'NEUTRAL';

type BrainStatus = {
  connected: boolean;
  session_mode: SessionMode;
  vix_now: number;
  prior_day_low: number;
  prior_day_close: number;
  morning_spike_fired: boolean;
  afternoon_spike_fired: boolean;
  eod_put_fired: boolean;
  active_signals: ActiveSignal[];
  signal_log: string[];
};

type SynthVixStatus = {
  synthetic_vix: number;
  real_vix: number;
  delta: number;
  strikes_t1: number;
  strikes_t2: number;
  gpu_us: number;
  last_update: number;
};

type WarRoomData = {
  tickers: TickerQuote[];
  brain: BrainStatus;
  synth: SynthVixStatus;
  timestamp: number;
};

// ── Helpers ───────────────────────────────────────────────────────────────────

function pctColor(pct: number, inverse = false): string {
  const up = inverse ? pct < 0 : pct > 0;
  const dn = inverse ? pct > 0 : pct < 0;
  if (up) return 'text-emerald-400';
  if (dn) return 'text-rose-400';
  return 'text-stone-400';
}

function pctBg(pct: number, inverse = false): string {
  const up = inverse ? pct < 0 : pct > 0;
  const dn = inverse ? pct > 0 : pct < 0;
  if (up) return 'bg-emerald-500/10 border-emerald-500/20';
  if (dn) return 'bg-rose-500/10 border-rose-500/20';
  return 'bg-stone-900/60 border-stone-700/40';
}

function signalColor(type: string): string {
  if (type.includes('CALL')) return 'text-sky-300';
  if (type.includes('PUT')) return 'text-rose-300';
  return 'text-amber-300';
}

function signalBg(type: string): string {
  if (type.includes('CALL')) return 'bg-sky-500/10 border-sky-500/25';
  if (type.includes('PUT')) return 'bg-rose-500/10 border-rose-500/25';
  return 'bg-amber-500/10 border-amber-500/25';
}

function modeColor(mode: SessionMode): string {
  switch (mode) {
    case 'SPIKE': return 'text-rose-300 bg-rose-500/10 border-rose-500/25';
    case 'SLINGSHOT': return 'text-sky-300 bg-sky-500/10 border-sky-500/25';
    case 'BOTH': return 'text-amber-300 bg-amber-500/10 border-amber-500/25';
    case 'NEUTRAL': return 'text-stone-300 bg-stone-500/10 border-stone-500/25';
  }
}

function elapsed(epochSec: number): string {
  const s = Math.floor(Date.now() / 1000 - epochSec);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

function fmt2(n: number) { return n.toFixed(2); }
function fmt0(n: number) { return n.toFixed(0); }

// ── Ticker tile ───────────────────────────────────────────────────────────────

function TickerTile({
  quote,
  isVix = false,
}: {
  quote: TickerQuote;
  isVix?: boolean;
}) {
  // For VIX: up = fear = bad for equities, color inversely
  const pct = quote.change_pct;
  const cls = isVix ? pctColor(pct, true) : pctColor(pct);
  const bg  = isVix ? pctBg(pct, true)   : pctBg(pct);
  const Icon = pct > 0 ? TrendingUp : pct < 0 ? TrendingDown : Minus;

  return (
    <div
      className={`relative rounded-3xl border p-5 transition-all duration-300 ${bg}`}
    >
      {/* Pulse dot when data is fresh */}
      <span className="absolute right-4 top-4 flex h-2 w-2">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-40" />
        <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-400" />
      </span>

      <p className="text-xs font-bold uppercase tracking-[0.3em] text-stone-500">{quote.symbol}</p>

      <p className="mt-2 text-3xl font-semibold tracking-tight text-stone-100">
        {isVix ? fmt2(quote.price) : quote.price >= 1000 ? fmt0(quote.price) : fmt2(quote.price)}
      </p>

      <div className={`mt-2 flex items-center gap-1.5 text-sm font-medium ${cls}`}>
        <Icon className="h-4 w-4" />
        <span>{pct >= 0 ? '+' : ''}{pct.toFixed(2)}%</span>
        <span className="text-stone-500 font-normal">
          {quote.change >= 0 ? '+' : ''}{fmt2(quote.change)}
        </span>
      </div>

      <div className="mt-3 flex gap-3 text-xs text-stone-500">
        <span>H {isVix || quote.high < 100 ? fmt2(quote.high) : fmt0(quote.high)}</span>
        <span className="text-stone-700">|</span>
        <span>L {isVix || quote.low < 100 ? fmt2(quote.low) : fmt0(quote.low)}</span>
      </div>
    </div>
  );
}

// ── Synthetic VIX gauge ───────────────────────────────────────────────────────

function SynthVixGauge({ synth }: { synth: SynthVixStatus }) {
  const delta     = synth.delta;
  const absDelta  = Math.abs(delta);
  const maxDelta  = 1.0;
  const fillPct   = Math.min(absDelta / maxDelta * 100, 100);
  const isLeading = delta > 0;
  const isBehind  = delta < 0;
  const stale     = Date.now() / 1000 - synth.last_update > 60;

  return (
    <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 p-5 backdrop-blur">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Cpu className="h-4 w-4 text-violet-400" />
          <p className="text-xs font-bold uppercase tracking-[0.25em] text-stone-500">Synthetic VIX</p>
        </div>
        <span className={`text-xs px-2 py-0.5 rounded-lg font-mono ${stale ? 'bg-stone-800 text-stone-500' : 'bg-violet-500/10 text-violet-300'}`}>
          {stale ? 'STALE' : `${fmt0(synth.gpu_us)}μs GPU`}
        </span>
      </div>

      <div className="mt-4 grid grid-cols-2 gap-4">
        <div>
          <p className="text-xs text-stone-500">Synthetic</p>
          <p className="text-2xl font-semibold text-violet-300">{fmt2(synth.synthetic_vix)}</p>
        </div>
        <div>
          <p className="text-xs text-stone-500">Real CBOE</p>
          <p className="text-2xl font-semibold text-stone-200">{fmt2(synth.real_vix)}</p>
        </div>
      </div>

      {/* Delta bar */}
      <div className="mt-4">
        <div className="flex justify-between text-xs text-stone-500 mb-1.5">
          <span>Delta (Synth − Real)</span>
          <span className={delta > 0.15 ? 'text-rose-400' : delta < -0.15 ? 'text-emerald-400' : 'text-stone-400'}>
            {delta >= 0 ? '+' : ''}{delta.toFixed(3)}
          </span>
        </div>
        <div className="h-2 w-full rounded-full bg-stone-800 overflow-hidden">
          <div
            className={`h-full rounded-full transition-all duration-500 ${
              isLeading && absDelta > 0.15 ? 'bg-rose-500' :
              isBehind  && absDelta > 0.15 ? 'bg-emerald-500' :
              'bg-stone-600'
            }`}
            style={{ width: `${fillPct}%` }}
          />
        </div>
        <p className="mt-1.5 text-xs text-stone-600">
          {absDelta > 0.15 && isLeading ? '⚠ VIX leading UP — SPX about to drop' :
           absDelta > 0.15 && isBehind  ? '✓ VIX leading DOWN — SPX rallying' :
           'Delta within noise band (< 0.15)'}
        </p>
      </div>

      <div className="mt-3 flex gap-4 text-xs text-stone-600">
        <span>T1 strikes: {synth.strikes_t1}</span>
        <span>T2 strikes: {synth.strikes_t2}</span>
      </div>
    </div>
  );
}

// ── Active signal card ────────────────────────────────────────────────────────

function SignalCard({ signal }: { signal: ActiveSignal; key?: React.Key }) {
  const age = elapsed(signal.entry_time);
  const col = signalColor(signal.signal_type);
  const bg  = signalBg(signal.signal_type);
  const isCall = signal.signal_type.includes('CALL');

  return (
    <div className={`rounded-2xl border p-4 ${bg}`}>
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          {isCall
            ? <TrendingUp className={`h-4 w-4 ${col}`} />
            : <TrendingDown className={`h-4 w-4 ${col}`} />}
          <p className={`text-sm font-bold ${col}`}>{signal.signal_type}</p>
          {signal.phase === 2 && (
            <span className="rounded-md bg-amber-500/20 px-1.5 py-0.5 text-xs text-amber-300">
              Phase 2
            </span>
          )}
        </div>
        <span className="text-xs text-stone-500">{age} ago</span>
      </div>

      <div className="mt-3 grid grid-cols-3 gap-2 text-xs text-stone-400">
        <div>
          <p className="text-stone-600">Entry</p>
          <p className="text-stone-200 font-mono">${fmt2(signal.limit_price)}</p>
        </div>
        <div>
          <p className="text-stone-600">Trigger VIX</p>
          <p className="text-stone-200 font-mono">{fmt2(signal.trigger_vix)}</p>
        </div>
        {signal.peak_vix > 0 && (
          <div>
            <p className="text-stone-600">Peak VIX</p>
            <p className="text-stone-200 font-mono">{fmt2(signal.peak_vix)}</p>
          </div>
        )}
      </div>

      <p className="mt-2 truncate font-mono text-xs text-stone-600">{signal.signal_key}</p>
    </div>
  );
}

// ── Brain status panel ────────────────────────────────────────────────────────

function BrainStatusPanel({ brain }: { brain: BrainStatus }) {
  const modeStyle = modeColor(brain.session_mode);
  const flags = [
    { label: 'Morning PUT', fired: brain.morning_spike_fired },
    { label: 'Afternoon PUT', fired: brain.afternoon_spike_fired },
    { label: 'EOD PUT', fired: brain.eod_put_fired },
  ];

  return (
    <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 p-5 backdrop-blur space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Brain className="h-4 w-4 text-amber-400" />
          <p className="text-xs font-bold uppercase tracking-[0.25em] text-stone-500">Brain Status</p>
        </div>
        <div className={`flex items-center gap-1.5 rounded-xl border px-2.5 py-1 text-xs font-bold ${
          brain.connected ? 'bg-emerald-500/10 border-emerald-500/25 text-emerald-300'
                          : 'bg-rose-500/10 border-rose-500/25 text-rose-400'
        }`}>
          {brain.connected
            ? <><CheckCircle2 className="h-3 w-3" /> Connected</>
            : <><ShieldAlert className="h-3 w-3" /> Offline</>}
        </div>
      </div>

      {/* Session mode */}
      <div className={`rounded-2xl border px-4 py-3 ${modeStyle}`}>
        <p className="text-xs uppercase tracking-widest opacity-60">Session Mode</p>
        <p className="text-xl font-bold">{brain.session_mode}</p>
        <p className="text-xs opacity-50 mt-0.5">
          {brain.session_mode === 'SPIKE'     ? 'Bias puts on 10am+2pm spikes' :
           brain.session_mode === 'SLINGSHOT' ? 'Bias calls on prior low breaks' :
           brain.session_mode === 'BOTH'      ? 'All 7 signals active' :
                                               'VIX quiet → SPX directional only'}
        </p>
      </div>

      {/* VIX levels */}
      <div className="grid grid-cols-3 gap-3 text-center">
        <div className="rounded-2xl bg-stone-900/60 p-3">
          <p className="text-xs text-stone-500">VIX Now</p>
          <p className="text-lg font-semibold text-stone-100">{fmt2(brain.vix_now)}</p>
        </div>
        <div className="rounded-2xl bg-stone-900/60 p-3">
          <p className="text-xs text-stone-500">Prior Low</p>
          <p className="text-lg font-semibold text-stone-100">{fmt2(brain.prior_day_low)}</p>
        </div>
        <div className="rounded-2xl bg-stone-900/60 p-3">
          <p className="text-xs text-stone-500">Prior Close</p>
          <p className="text-lg font-semibold text-stone-100">{fmt2(brain.prior_day_close)}</p>
        </div>
      </div>

      {/* Signal flags */}
      <div className="space-y-2">
        {flags.map(f => (
          <div key={f.label} className="flex items-center justify-between">
            <span className="text-xs text-stone-500">{f.label}</span>
            <span className={`flex items-center gap-1 text-xs ${f.fired ? 'text-amber-300' : 'text-stone-600'}`}>
              {f.fired
                ? <><CheckCircle2 className="h-3 w-3" /> Fired</>
                : <><Circle className="h-3 w-3" /> Waiting</>}
            </span>
          </div>
        ))}
      </div>

      {/* Signal log */}
      {brain.signal_log.length > 0 && (
        <div>
          <p className="text-xs uppercase tracking-widest text-stone-600 mb-2">Log</p>
          <div className="space-y-1 max-h-32 overflow-y-auto">
            {[...brain.signal_log].reverse().slice(0, 8).map((line, i) => (
              <p key={i} className="truncate font-mono text-xs text-stone-500">{line}</p>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ── Mock data (shown when brain is not connected) ─────────────────────────────

function makeMockData(): WarRoomData {
  return {
    tickers: [
      { symbol: 'VIX',  price: 0,    prev_close: 0,    change: 0,    change_pct: 0,    high: 0,    low: 0 },
      { symbol: 'SPX',  price: 0,    prev_close: 0,    change: 0,    change_pct: 0,    high: 0,    low: 0 },
      { symbol: 'SPY',  price: 0,    prev_close: 0,    change: 0,    change_pct: 0,    high: 0,    low: 0 },
      { symbol: 'TQQQ', price: 0,    prev_close: 0,    change: 0,    change_pct: 0,    high: 0,    low: 0 },
      { symbol: '/ES',  price: 0,    prev_close: 0,    change: 0,    change_pct: 0,    high: 0,    low: 0 },
    ],
    brain: {
      connected: false,
      session_mode: 'BOTH',
      vix_now: 0,
      prior_day_low: 0,
      prior_day_close: 0,
      morning_spike_fired: false,
      afternoon_spike_fired: false,
      eod_put_fired: false,
      active_signals: [],
      signal_log: ['Brain not connected — start vix_brain.py'],
    },
    synth: {
      synthetic_vix: 0,
      real_vix: 0,
      delta: 0,
      strikes_t1: 0,
      strikes_t2: 0,
      gpu_us: 0,
      last_update: 0,
    },
    timestamp: Date.now() / 1000,
  };
}

// ── Main WarRoom component ────────────────────────────────────────────────────

export default function WarRoom() {
  const [data, setData] = useState<WarRoomData>(makeMockData());
  const [lastPoll, setLastPoll] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);
  const intervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const poll = async () => {
    try {
      const res = await fetch('/api/warroom', { signal: AbortSignal.timeout(3000) });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload: WarRoomData = await res.json();
      setData(payload);
      setLastPoll(new Date());
      setError(null);
    } catch (e: any) {
      // If endpoint not wired yet, stay on mock but note the error
      setError(e.message || 'Connection failed');
    }
  };

  useEffect(() => {
    void poll();
    intervalRef.current = setInterval(poll, 2000);
    return () => { if (intervalRef.current) clearInterval(intervalRef.current); };
  }, []);

  const vixQuote  = data.tickers.find(t => t.symbol === 'VIX');
  const spxQuote  = data.tickers.find(t => t.symbol === 'SPX');
  const spyQuote  = data.tickers.find(t => t.symbol === 'SPY');
  const tqqqQuote = data.tickers.find(t => t.symbol === 'TQQQ');
  const esQuote   = data.tickers.find(t => t.symbol === '/ES');

  const activeSignals = data.brain.active_signals.filter(s => s.active);

  return (
    <div className="space-y-6">

      {/* Status bar */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-2xl bg-amber-400/10">
            <Siren className="h-5 w-5 text-amber-300" />
          </div>
          <div>
            <h1 className="text-lg font-semibold text-stone-100">War Room</h1>
            <p className="text-xs text-stone-500">
              {lastPoll ? `Updated ${lastPoll.toLocaleTimeString()}` : 'Waiting for data...'}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-3">
          {error && (
            <div className="flex items-center gap-1.5 rounded-xl bg-amber-500/10 border border-amber-500/20 px-3 py-1.5 text-xs text-amber-300">
              <AlertTriangle className="h-3.5 w-3.5" />
              <span>API not connected — start vix_brain.py</span>
            </div>
          )}
          <div className="flex items-center gap-1.5 rounded-xl bg-stone-900 border border-stone-800 px-3 py-1.5">
            <Radio className="h-3.5 w-3.5 text-emerald-400 animate-pulse" />
            <span className="text-xs text-stone-400">Live · 2s</span>
          </div>
        </div>
      </div>

      {/* Ticker strip */}
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-5">
        {vixQuote  && <TickerTile quote={vixQuote}  isVix />}
        {spxQuote  && <TickerTile quote={spxQuote}  />}
        {spyQuote  && <TickerTile quote={spyQuote}  />}
        {tqqqQuote && <TickerTile quote={tqqqQuote} />}
        {esQuote   && <TickerTile quote={esQuote}   />}
      </div>

      {/* Main grid: Synthetic VIX + Brain Status */}
      <div className="grid gap-4 lg:grid-cols-2">
        <SynthVixGauge synth={data.synth} />
        <BrainStatusPanel brain={data.brain} />
      </div>

      {/* Active signals */}
      <div className="rounded-3xl border border-stone-800/80 bg-stone-950/75 shadow-[0_22px_80px_rgba(0,0,0,0.35)] backdrop-blur">
        <div className="flex items-center justify-between border-b border-stone-800/80 px-6 py-5">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-amber-400/10 text-amber-300">
              <Zap className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-lg font-semibold text-stone-100">Active Signals</h2>
              <p className="text-xs text-stone-500">{activeSignals.length} live position{activeSignals.length !== 1 ? 's' : ''}</p>
            </div>
          </div>
          {activeSignals.length > 0 && (
            <span className="flex items-center gap-1.5 rounded-xl bg-amber-500/10 border border-amber-500/20 px-3 py-1 text-xs font-medium text-amber-300">
              <Activity className="h-3.5 w-3.5" />
              {activeSignals.length} active
            </span>
          )}
        </div>

        <div className="p-6">
          {activeSignals.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-stone-800 bg-stone-900/30 px-6 py-10 text-center">
              <Target className="mx-auto h-8 w-8 text-stone-700 mb-3" />
              <p className="text-stone-500 text-sm">No active signals</p>
              <p className="text-stone-700 text-xs mt-1">
                {data.brain.connected ? 'Watching for entries...' : 'Start vix_brain.py to enable signals'}
              </p>
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {activeSignals.map(s => (
                <SignalCard key={s.signal_key} signal={s} />
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Quick-reference legend */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 xl:grid-cols-7">
        {[
          { label: '1  Morning PUT',   color: 'rose',    desc: '10am spike >10%' },
          { label: '2  Slingshot CALL',color: 'sky',     desc: 'Prior low break' },
          { label: '3  Slingshot PUT', color: 'rose',    desc: 'Phase 2 peak' },
          { label: '4  Afternoon PUT', color: 'rose',    desc: '2pm spike >5%' },
          { label: '5  EOD PUT',       color: 'rose',    desc: '3:55pm dehedge' },
          { label: '6  SPX CALL',      color: 'sky',     desc: 'Synth VIX low' },
          { label: '7  SPX PUT',       color: 'rose',    desc: 'Synth VIX high' },
        ].map(s => {
          const styles: Record<string, string> = {
            rose: 'border-rose-500/20 bg-rose-500/5 text-rose-300',
            sky:  'border-sky-500/20 bg-sky-500/5 text-sky-300',
          };
          return (
            <div key={s.label} className={`rounded-2xl border px-3 py-2 ${styles[s.color]}`}>
              <p className="text-xs font-bold">{s.label}</p>
              <p className="text-xs opacity-60">{s.desc}</p>
            </div>
          );
        })}
      </div>

    </div>
  );
}

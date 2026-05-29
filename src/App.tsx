import React, { useCallback, useEffect, useRef, useState } from 'react';
import ExecutionPanel from './ExecutionPanel';
import WarRoom from './WarRoom';
import PortaPotty from './PortaPotty';
import {
  ResponsiveContainer,
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Clock3,
  DollarSign,
  GripVertical,
  Layers3,
  ListOrdered,
  Power,
  Plus,
  Radio,
  RefreshCcw,
  ScanSearch,
  Settings2,
  ShieldCheck,
  Target,
  TrendingUp,
  Waves,
  X,
  Zap,
} from 'lucide-react';
import { format, parseISO } from 'date-fns';

type Mode = 'screener' | 'backtest' | 'live' | 'execution' | 'warroom' | 'portapotty';

type ScreenerSettings = {
  topSectors: number;
  lookbackDays: number;
  minRelativeVolume: number;
  minMarketCapMillions: number;
  maxSymbols: number;
  topN: number;
};

type SectorScore = {
  sector_key: string;
  sector_name: string;
  sector_symbol: string;
  volatility: number;
};

type ScreenerCandidate = {
  symbol: string;
  sector_key: string;
  sector_name: string;
  volatility: number;
  relative_volume: number;
  market_cap: number;
  last_price: number;
  last_volume: number;
  average_volume: number;
  exchange: string;
};

type SectorCandidateGroup = {
  sector: SectorScore;
  candidate_count: number;
  candidates: ScreenerCandidate[];
};

type OverrideLane = 'override' | 'vix';
type OverrideSideBias = 'neutral' | 'call' | 'put' | 'both';
type QueueSource = 'system' | 'override' | 'vix';

type OperatorOverride = {
  id: string;
  ticker: string;
  side_bias: OverrideSideBias;
  expiry: string;
  thesis: string;
  priority: number;
  pinned: boolean;
  lane: OverrideLane;
};

type SubscriptionQueueItem = {
  symbol: string;
  source: QueueSource;
  pinned: boolean;
  side_bias: OverrideSideBias;
  expiry: string;
  thesis: string;
  priority: number;
};

type ScreenerResult = {
  selected_sector: SectorScore;
  selected_sectors: SectorScore[];
  sector_rankings: SectorScore[];
  sector_candidates: SectorCandidateGroup[];
  candidates: ScreenerCandidate[];
  qualified_candidate_count: number;
  operator_overrides?: OperatorOverride[];
  system_queue?: SubscriptionQueueItem[];
  override_queue?: OperatorOverride[];
  vix_queue?: OperatorOverride[];
  subscription_queue?: SubscriptionQueueItem[];
  settings: {
    lookback_days: number;
    min_relative_volume: number;
    min_market_cap: number;
    max_symbols: number;
    top_n: number;
    top_sectors: number;
  };
};

type OperatorOverridesResponse = {
  overrides: OperatorOverride[];
};

type OverrideDraft = {
  ticker: string;
  side_bias: OverrideSideBias;
  expiry: string;
  thesis: string;
  priority: number;
  pinned: boolean;
  lane: OverrideLane;
};

type BacktestResult = {
  trades: Array<{
    entryDate: string;
    exitDate: string;
    ticker: string;
    type: string;
    exitReason: string;
    entryPrice: number;
    exitPrice: number;
    pnl: number;
    roi: number;
  }>;
  equityCurve: Array<{
    date: string;
    equity: number;
    settled: number;
  }>;
  finalBalance: number;
  totalTrades: number;
  wins: number;
  losses: number;
};

const defaultScreenerSettings: ScreenerSettings = {
  topSectors: 3,
  lookbackDays: 20,
  minRelativeVolume: 1.5,
  minMarketCapMillions: 200,
  maxSymbols: 250,
  topN: 18,
};

function formatCurrency(value: number) {
  return value.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function formatMarketCap(value: number) {
  if (value >= 1_000_000_000) {
    return `$${(value / 1_000_000_000).toFixed(2)}B`;
  }
  return `$${(value / 1_000_000).toFixed(0)}M`;
}

async function readApiPayload(response: Response, staleMessage: string) {
  const text = await response.text();
  const trimmed = text.trim();
  const contentType = response.headers.get('content-type') || '';

  if (!contentType.includes('application/json')) {
    if (trimmed.startsWith('<!doctype') || trimmed.startsWith('<html')) {
      throw new Error(staleMessage);
    }
    throw new Error(trimmed || 'Unexpected non-JSON server response');
  }

  try {
    return trimmed ? JSON.parse(trimmed) : {};
  } catch {
    if (trimmed.startsWith('<!doctype') || trimmed.startsWith('<html')) {
      throw new Error(staleMessage);
    }
    throw new Error('Failed to parse server response');
  }
}

function sanitizeTicker(value: string) {
  return value.trim().toUpperCase().replace(/[^A-Z.^-]/g, '');
}

function createOverrideId() {
  return `override-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function sortOverrides(overrides: OperatorOverride[]) {
  return [...overrides].sort((left, right) => {
    if (left.lane !== right.lane) {
      return left.lane === 'override' ? -1 : 1;
    }
    if (left.pinned !== right.pinned) {
      return left.pinned ? -1 : 1;
    }
    if (left.priority !== right.priority) {
      return right.priority - left.priority;
    }
    return left.ticker.localeCompare(right.ticker);
  });
}

function buildSubscriptionQueue(
  systemQueue: SubscriptionQueueItem[],
  overrides: OperatorOverride[],
) {
  const combined: SubscriptionQueueItem[] = [];
  const seen = new Set<string>();

  for (const item of systemQueue) {
    const symbol = sanitizeTicker(item.symbol);
    if (!symbol || seen.has(symbol)) {
      continue;
    }

    seen.add(symbol);
    combined.push({ ...item, symbol });
  }

  for (const override of sortOverrides(overrides).filter((item) => item.pinned)) {
    const symbol = sanitizeTicker(override.ticker);
    if (!symbol || seen.has(symbol)) {
      continue;
    }

    seen.add(symbol);
    combined.push({
      symbol,
      source: override.lane === 'vix' ? 'vix' : 'override',
      pinned: override.pinned,
      side_bias: override.side_bias,
      expiry: override.expiry,
      thesis: override.thesis,
      priority: override.priority,
    });
  }

  return combined;
}

function buildSystemQueueFromCandidates(candidates: ScreenerCandidate[]) {
  return candidates.slice(0, 4).map(
    (candidate): SubscriptionQueueItem => ({
      symbol: sanitizeTicker(candidate.symbol),
      source: 'system',
      pinned: false,
      side_bias: 'neutral',
      expiry: '',
      thesis: `${candidate.sector_name} vol ${candidate.volatility.toFixed(4)} | RV ${candidate.relative_volume.toFixed(2)}x`,
      priority: 0,
    }),
  ).filter((item) => item.symbol.length > 0);
}

function reorderOverridesByLane(
  overrides: OperatorOverride[],
  sourceId: string,
  targetId: string,
  lane: OverrideLane,
) {
  const laneOverrides = sortOverrides(overrides).filter((override) => override.lane === lane);
  const sourceIndex = laneOverrides.findIndex((override) => override.id === sourceId);
  const targetIndex = laneOverrides.findIndex((override) => override.id === targetId);

  if (sourceIndex === -1 || targetIndex === -1 || sourceIndex === targetIndex) {
    return overrides;
  }

  const nextLaneOverrides = [...laneOverrides];
  const [movedOverride] = nextLaneOverrides.splice(sourceIndex, 1);
  nextLaneOverrides.splice(targetIndex, 0, movedOverride);

  const reprioritizedLane = nextLaneOverrides.map((override, index) => ({
    ...override,
    priority: nextLaneOverrides.length - index,
  }));
  const reprioritizedById = new Map(reprioritizedLane.map((override) => [override.id, override]));

  return sortOverrides(
    overrides.map((override) => reprioritizedById.get(override.id) ?? override),
  );
}

function SectionCard({
  title,
  icon,
  children,
  actions,
}: {
  title: string;
  icon: React.ReactNode;
  children: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <section className="rounded-3xl border border-stone-800/80 bg-stone-950/75 shadow-[0_22px_80px_rgba(0,0,0,0.35)] backdrop-blur">
      <div className="flex items-center justify-between border-b border-stone-800/80 px-6 py-5">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-amber-400/10 text-amber-300">
            {icon}
          </div>
          <div>
            <h2 className="text-lg font-semibold text-stone-100">{title}</h2>
          </div>
        </div>
        {actions}
      </div>
      <div className="p-6">{children}</div>
    </section>
  );
}

function StatCard({
  label,
  value,
  hint,
  accent = 'amber',
}: {
  label: string;
  value: string;
  hint: string;
  accent?: 'amber' | 'sky' | 'emerald' | 'rose';
}) {
  const accentStyles = {
    amber: 'from-amber-500/12 text-amber-300',
    sky: 'from-sky-500/12 text-sky-300',
    emerald: 'from-emerald-500/12 text-emerald-300',
    rose: 'from-rose-500/12 text-rose-300',
  };

  return (
    <div className={`rounded-3xl border border-stone-800/80 bg-gradient-to-br ${accentStyles[accent]} to-stone-950 p-5`}>
      <p className="text-xs uppercase tracking-[0.28em] text-stone-500">{label}</p>
      <p className="mt-3 text-3xl font-semibold tracking-tight text-stone-100">{value}</p>
      <p className="mt-2 text-sm text-stone-400">{hint}</p>
    </div>
  );
}

export default function App() {
  const [mode, setMode] = useState<Mode>(() => {
    const saved = localStorage.getItem('athena_active_tab');
    return (saved as Mode) || 'warroom';
  });

  // Persist active tab across HMR reloads
  useEffect(() => { localStorage.setItem('athena_active_tab', mode); }, [mode]);

  const [screenerSettings, setScreenerSettings] = useState<ScreenerSettings>(defaultScreenerSettings);
  const [screenerLoading, setScreenerLoading] = useState(false);
  const [screenerResults, setScreenerResults] = useState<ScreenerResult | null>(null);
  const [screenerError, setScreenerError] = useState<string | null>(null);
  const [lastScreenedAt, setLastScreenedAt] = useState<Date | null>(null);
  const [isAutoScanEnabled, setIsAutoScanEnabled] = useState(true);
  const [operatorOverrides, setOperatorOverrides] = useState<OperatorOverride[]>([]);
  const [overrideDraft, setOverrideDraft] = useState<OverrideDraft>({
    ticker: '',
    side_bias: 'neutral',
    expiry: '',
    thesis: '',
    priority: 50,
    pinned: true,
    lane: 'override',
  });
  const [overrideLoading, setOverrideLoading] = useState(false);
  const [overrideError, setOverrideError] = useState<string | null>(null);
  const [draggedOverrideId, setDraggedOverrideId] = useState<string | null>(null);

  const [ticker, setTicker] = useState('SPY');
  const [startDate, setStartDate] = useState('2023-01-01');
  const [endDate, setEndDate] = useState(new Date().toISOString().split('T')[0]);
  const [startingBalance, setStartingBalance] = useState(5000);
  const [backtestLoading, setBacktestLoading] = useState(false);
  const [backtestResults, setBacktestResults] = useState<BacktestResult | null>(null);
  const [backtestError, setBacktestError] = useState<string | null>(null);

  const [liveTicker, setLiveTicker] = useState('SPY');
  const [liveStartingBalance, setLiveStartingBalance] = useState(5000);
  const [isLiveActive, setIsLiveActive] = useState(false);
  const [liveData, setLiveData] = useState<any>(null);
  const [liveError, setLiveError] = useState<string | null>(null);
  const [shutdownLoading, setShutdownLoading] = useState(false);
  const [shutdownNotice, setShutdownNotice] = useState<string | null>(null);
  const [shutdownError, setShutdownError] = useState<string | null>(null);
  const wsRef = useRef<WebSocket | null>(null);

  const syncOperatorOverrides = (overrides: OperatorOverride[]) => {
    const sortedOverrides = sortOverrides(overrides);
    setOperatorOverrides(sortedOverrides);
    setScreenerResults((current) => {
      if (!current) {
        return current;
      }

      const systemQueue = current.system_queue ?? buildSystemQueueFromCandidates(current.candidates);

      return {
        ...current,
        operator_overrides: sortedOverrides,
        override_queue: sortedOverrides.filter((override) => override.lane === 'override'),
        vix_queue: sortedOverrides.filter((override) => override.lane === 'vix'),
        subscription_queue: buildSubscriptionQueue(systemQueue, sortedOverrides),
      };
    });
  };

  const loadOperatorOverrides = async () => {
    setOverrideLoading(true);
    setOverrideError(null);

    try {
      const response = await fetch('/api/operator-overrides');
      const data: OperatorOverridesResponse & { error?: string } = await readApiPayload(
        response,
        'The dashboard server is stale or half-restarted. Stop the Athena stack and launch it again.',
      );
      if (!response.ok) {
        throw new Error(data.error || 'Failed to load operator overrides');
      }

      syncOperatorOverrides(Array.isArray(data.overrides) ? data.overrides : []);
    } catch (err: any) {
      setOverrideError(err.message || 'Failed to load operator overrides');
    } finally {
      setOverrideLoading(false);
    }
  };

  const saveOperatorOverrides = async (overrides: OperatorOverride[]) => {
    setOverrideLoading(true);
    setOverrideError(null);

    try {
      const response = await fetch('/api/operator-overrides', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ overrides }),
      });
      const data: OperatorOverridesResponse & { error?: string } = await readApiPayload(
        response,
        'The dashboard server is stale or half-restarted. Stop the Athena stack and launch it again.',
      );
      if (!response.ok) {
        throw new Error(data.error || 'Failed to save operator overrides');
      }

      syncOperatorOverrides(Array.isArray(data.overrides) ? data.overrides : []);
    } catch (err: any) {
      setOverrideError(err.message || 'Failed to save operator overrides');
    } finally {
      setOverrideLoading(false);
    }
  };

  const runScreener = useCallback(async (event?: React.FormEvent) => {
    event?.preventDefault();
    setScreenerLoading(true);
    setScreenerError(null);

    try {
      const response = await fetch('/api/screener', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          topSectors: Number(screenerSettings.topSectors),
          lookbackDays: Number(screenerSettings.lookbackDays),
          minRelativeVolume: Number(screenerSettings.minRelativeVolume),
          minMarketCap: Number(screenerSettings.minMarketCapMillions) * 1_000_000,
          maxSymbols: Number(screenerSettings.maxSymbols),
          topN: Number(screenerSettings.topN),
        }),
      });

      const data = await readApiPayload(
        response,
        'The dashboard server is stale or half-restarted. Stop the Athena stack and launch it again.',
      );
      if (!response.ok) {
        throw new Error(data.error || 'Failed to run screener');
      }

      setScreenerResults(data);
      if (Array.isArray(data.operator_overrides)) {
        setOperatorOverrides(sortOverrides(data.operator_overrides));
      }
      setLastScreenedAt(new Date());
    } catch (err: any) {
      setScreenerError(err.message || 'Failed to run screener');
    } finally {
      setScreenerLoading(false);
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [screenerSettings]);

  useEffect(() => {
    if (!isAutoScanEnabled) return;
    // Auto-run the screener every 15 minutes — does NOT navigate or hijack focus
    const interval = setInterval(() => {
      runScreener();
    }, 15 * 60 * 1000);
    return () => clearInterval(interval);
  // runScreener is stable via useCallback; isAutoScanEnabled is the only real trigger
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAutoScanEnabled]);

  const addOperatorOverride = async (event?: React.FormEvent) => {
    event?.preventDefault();
    const tickerToAdd = sanitizeTicker(overrideDraft.ticker);
    if (!tickerToAdd) {
      return;
    }

    if (
      operatorOverrides.some(
        (override) => override.ticker === tickerToAdd && override.lane === overrideDraft.lane,
      )
    ) {
      setOverrideDraft((current) => ({ ...current, ticker: '' }));
      return;
    }

    const nextOverride: OperatorOverride = {
      id: createOverrideId(),
      ticker: tickerToAdd,
      side_bias: overrideDraft.side_bias,
      expiry: overrideDraft.expiry.trim(),
      thesis: overrideDraft.thesis.trim(),
      priority: Number(overrideDraft.priority) || 1,
      pinned: overrideDraft.pinned,
      lane: overrideDraft.lane,
    };

    setOverrideDraft((current) => ({ ...current, ticker: '', thesis: '' }));
    await saveOperatorOverrides(sortOverrides([...operatorOverrides, nextOverride]));
  };

  const updateOperatorOverride = async (overrideId: string, patch: Partial<OperatorOverride>) => {
    const nextOverrides = operatorOverrides.map((override) =>
      override.id === overrideId ? { ...override, ...patch } : override,
    );
    await saveOperatorOverrides(sortOverrides(nextOverrides));
  };

  const removeOperatorOverride = async (overrideId: string) => {
    await saveOperatorOverrides(operatorOverrides.filter((override) => override.id !== overrideId));
  };

  const handleOverrideDrop = async (targetOverrideId: string, lane: OverrideLane) => {
    if (!draggedOverrideId || draggedOverrideId === targetOverrideId) {
      setDraggedOverrideId(null);
      return;
    }

    const nextOverrides = reorderOverridesByLane(
      operatorOverrides,
      draggedOverrideId,
      targetOverrideId,
      lane,
    );
    setDraggedOverrideId(null);

    if (nextOverrides !== operatorOverrides) {
      await saveOperatorOverrides(nextOverrides);
    }
  };

  const runBacktest = async (event: React.FormEvent) => {
    event.preventDefault();
    setBacktestLoading(true);
    setBacktestError(null);

    try {
      const response = await fetch('/api/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ticker: ticker.toUpperCase(),
          startDate,
          endDate,
          startingBalance: Number(startingBalance),
        }),
      });

      const data = await readApiPayload(
        response,
        'The dashboard server is stale or half-restarted. Stop the Athena stack and launch it again.',
      );
      if (!response.ok) {
        throw new Error(data.error || 'Failed to run backtest');
      }

      setBacktestResults(data);
    } catch (err: any) {
      setBacktestError(err.message || 'Failed to run backtest');
    } finally {
      setBacktestLoading(false);
    }
  };

  const toggleLiveMode = () => {
    if (isLiveActive) {
      if (wsRef.current) {
        wsRef.current.send(JSON.stringify({ type: 'UNSUBSCRIBE' }));
        wsRef.current.close();
      }
      setIsLiveActive(false);
      setLiveData(null);
      return;
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${protocol}//${window.location.host}`);

    ws.onopen = () => {
      ws.send(
        JSON.stringify({
          type: 'SUBSCRIBE',
          ticker: liveTicker,
          startingBalance: Number(liveStartingBalance),
        }),
      );
      setIsLiveActive(true);
      setLiveError(null);
    };

    ws.onmessage = (event) => {
      const data = JSON.parse(event.data);
      if (data.type === 'TICK') {
        setLiveData(data);
      } else if (data.type === 'ERROR') {
        setLiveError(data.message);
        setIsLiveActive(false);
        ws.close();
      }
    };

    ws.onerror = () => {
      setLiveError('WebSocket connection error');
      setIsLiveActive(false);
    };

    ws.onclose = () => {
      setIsLiveActive(false);
    };

    wsRef.current = ws;
  };

  const endAllProcessesNow = async () => {
    const confirmed = window.confirm(
      'This will close the Athena paper sniper, dashboard server, and brain windows. Continue?',
    );
    if (!confirmed) {
      return;
    }

    setShutdownLoading(true);
    setShutdownError(null);
    setShutdownNotice(null);

    try {
      if (wsRef.current) {
        wsRef.current.send(JSON.stringify({ type: 'UNSUBSCRIBE' }));
        wsRef.current.close();
        wsRef.current = null;
      }
      setIsLiveActive(false);
      setLiveData(null);

      const response = await fetch('/api/control/end-all', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
      });
      const data = await readApiPayload(
        response,
        'The dashboard server is stale or half-restarted. Stop the Athena stack manually and relaunch it.',
      );
      if (!response.ok) {
        throw new Error(data.error || 'Failed to end Athena processes');
      }

      setShutdownNotice(data.message || 'Shutdown signal sent. Athena windows should close shortly.');
    } catch (err: any) {
      setShutdownError(err.message || 'Failed to end Athena processes');
    } finally {
      setShutdownLoading(false);
    }
  };

  useEffect(() => {
    void runScreener();
    void loadOperatorOverrides();

    return () => {
      if (wsRef.current) {
        wsRef.current.close();
      }
    };
  }, []);

  const leadCandidate = screenerResults?.candidates?.[0] ?? null;
  const leadSectors = screenerResults?.selected_sectors ?? [];
  const systemQueue = screenerResults?.system_queue ?? buildSystemQueueFromCandidates(screenerResults?.candidates ?? []);
  const overrideQueue =
    screenerResults?.override_queue ?? operatorOverrides.filter((override) => override.lane === 'override');
  const vixQueue = screenerResults?.vix_queue ?? operatorOverrides.filter((override) => override.lane === 'vix');
  const subscriptionQueue =
    screenerResults?.subscription_queue ?? buildSubscriptionQueue(systemQueue, operatorOverrides);
  const sectorChartData = (screenerResults?.sector_rankings ?? []).slice(0, 6).map((sector) => ({
    name: sector.sector_name.replace('Communication Services', 'Comm Services'),
    volatility: Number(sector.volatility.toFixed(4)),
  }));
  const renderOverrideCards = (overrides: OperatorOverride[], lane: OverrideLane) => (
    <div className="space-y-3">
      {overrides.length === 0 && (
        <div className="rounded-2xl border border-dashed border-stone-800 bg-stone-900/40 px-4 py-5 text-sm text-stone-500">
          {lane === 'vix' ? 'No VIX overrides saved yet.' : 'No operator overrides saved yet.'}
        </div>
      )}

      {overrides.map((override, index) => (
        <div
          key={`${override.id}-${override.priority}-${override.lane}-${override.pinned}`}
          draggable
          onDragStart={() => setDraggedOverrideId(override.id)}
          onDragEnd={() => setDraggedOverrideId(null)}
          onDragOver={(event) => event.preventDefault()}
          onDrop={() => void handleOverrideDrop(override.id, lane)}
          className={`rounded-3xl border p-4 transition ${
            draggedOverrideId === override.id
              ? 'border-amber-400/50 bg-amber-400/10'
              : 'border-stone-800 bg-stone-900/60 hover:border-stone-700'
          }`}
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex items-center gap-3">
              <span className="text-xs uppercase tracking-[0.2em] text-stone-500">{index + 1}</span>
              <GripVertical className="h-4 w-4 text-stone-500" />
              <div>
                <p className="text-lg font-semibold text-stone-100">{override.ticker}</p>
                <p className="text-xs uppercase tracking-[0.18em] text-stone-500">
                  {override.pinned ? 'Pinned' : 'Queued'} | {override.side_bias}
                </p>
              </div>
            </div>

            <button
              type="button"
              onClick={() => void removeOperatorOverride(override.id)}
              disabled={overrideLoading}
              className="rounded-xl border border-stone-700 p-2 text-stone-400 transition hover:border-rose-400/40 hover:bg-rose-500/10 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-50"
              aria-label={`Remove ${override.ticker}`}
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="mt-4 grid gap-3 md:grid-cols-2 xl:grid-cols-4">
            <label className="space-y-2">
              <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Side Bias</span>
              <select
                value={override.side_bias}
                onChange={(event) =>
                  void updateOperatorOverride(override.id, {
                    side_bias: event.target.value as OverrideSideBias,
                  })
                }
                className="w-full rounded-2xl border border-stone-800 bg-stone-950/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
              >
                <option value="neutral">Neutral</option>
                <option value="call">Call Bias</option>
                <option value="put">Put Bias</option>
                <option value="both">Both Sides</option>
              </select>
            </label>

            <label className="space-y-2">
              <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Queue</span>
              <select
                value={override.lane}
                onChange={(event) =>
                  void updateOperatorOverride(override.id, {
                    lane: event.target.value as OverrideLane,
                  })
                }
                className="w-full rounded-2xl border border-stone-800 bg-stone-950/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
              >
                <option value="override">Operator</option>
                <option value="vix">VIX</option>
              </select>
            </label>

            <label className="space-y-2">
              <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Priority</span>
              <input
                type="number"
                defaultValue={override.priority}
                onBlur={(event) =>
                  void updateOperatorOverride(override.id, {
                    priority: Number(event.target.value) || 1,
                  })
                }
                className="w-full rounded-2xl border border-stone-800 bg-stone-950/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
              />
            </label>

            <label className="flex items-center justify-between rounded-2xl border border-stone-800 bg-stone-950/70 px-4 py-3">
              <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Pinned</span>
              <input
                type="checkbox"
                checked={override.pinned}
                onChange={(event) =>
                  void updateOperatorOverride(override.id, {
                    pinned: event.target.checked,
                  })
                }
                className="h-5 w-5 rounded border-stone-700 bg-stone-900 text-amber-400 focus:ring-amber-400/30"
              />
            </label>
          </div>

          <div className="mt-3 grid gap-3 xl:grid-cols-[0.4fr_0.6fr]">
            <label className="space-y-2">
              <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Expiry Note</span>
              <input
                type="text"
                defaultValue={override.expiry}
                placeholder="0DTE, weekly, 2026-04-17"
                onBlur={(event) =>
                  void updateOperatorOverride(override.id, {
                    expiry: event.target.value,
                  })
                }
                className="w-full rounded-2xl border border-stone-800 bg-stone-950/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
              />
            </label>

            <label className="space-y-2">
              <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Thesis</span>
              <textarea
                rows={3}
                defaultValue={override.thesis}
                placeholder="Why this setup belongs in the queue."
                onBlur={(event) =>
                  void updateOperatorOverride(override.id, {
                    thesis: event.target.value,
                  })
                }
                className="w-full rounded-2xl border border-stone-800 bg-stone-950/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
              />
            </label>
          </div>
        </div>
      ))}
    </div>
  );

  return (
    <div className="min-h-screen bg-[radial-gradient(circle_at_top_left,_rgba(245,158,11,0.12),_transparent_25%),radial-gradient(circle_at_top_right,_rgba(14,165,233,0.12),_transparent_28%),linear-gradient(180deg,_#13110f,_#09090b_52%)] text-stone-100 selection:bg-amber-400/30">
      <header className="sticky top-0 z-50 border-b border-stone-800/80 bg-stone-950/70 backdrop-blur-xl">
        <div className="mx-auto flex w-full max-w-[2400px] flex-col gap-4 px-4 py-4 sm:px-6 lg:flex-row lg:items-center lg:justify-between lg:px-10 2xl:px-12">
          <div className="flex items-center gap-4">
            <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-amber-400/30 bg-amber-400/10 text-amber-300 shadow-[0_0_30px_rgba(245,158,11,0.12)]">
              <Waves className="h-6 w-6" />
            </div>
            <div>
              <p className="text-[11px] uppercase tracking-[0.38em] text-amber-300/75">Athena Operator Board</p>
              <h1 className="text-xl font-semibold tracking-tight text-stone-100">Spread-Harvest Control Surface</h1>
            </div>
          </div>

          <div className="flex flex-col gap-3 lg:flex-row lg:items-center">
            <div className="flex items-center gap-2 rounded-2xl border border-stone-800/80 bg-stone-900/70 p-1.5">
              {([
                ['warroom',   'War Room'],
                ['screener',  'Screener'],
                ['portapotty','Porta Potty'],
                ['backtest',  'Backtest'],
                ['live',      'Live'],
                ['execution', 'Execution'],
              ] as Array<[Mode, string]>).map(([value, label]) => (
                <button
                  key={value}
                  onClick={() => setMode(value)}
                  className={`rounded-xl px-4 py-2 text-sm font-medium transition ${
                    mode === value
                      ? 'bg-amber-400 text-stone-950'
                      : 'text-stone-400 hover:bg-stone-800/80 hover:text-stone-200'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            <button
              onClick={() => void endAllProcessesNow()}
              disabled={shutdownLoading}
              className="inline-flex min-h-[54px] items-center justify-center gap-3 rounded-2xl border border-rose-400/40 bg-rose-600 px-6 py-3 text-sm font-semibold text-white shadow-[0_16px_40px_rgba(225,29,72,0.22)] transition hover:bg-rose-500 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <Power className={`h-5 w-5 ${shutdownLoading ? 'animate-pulse' : ''}`} />
              {shutdownLoading ? 'Ending Athena Stack...' : 'End All Processes Now'}
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-[2400px] flex-col gap-8 px-4 py-8 sm:px-6 lg:px-10 2xl:px-12">
        {(shutdownNotice || shutdownError) && (
          <div
            className={`flex items-start gap-3 rounded-2xl border px-5 py-4 text-sm ${
              shutdownError
                ? 'border-rose-500/35 bg-rose-500/10 text-rose-300'
                : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'
            }`}
          >
            {shutdownError ? <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" /> : <Power className="mt-0.5 h-5 w-5 shrink-0" />}
            <span>{shutdownError || shutdownNotice}</span>
          </div>
        )}

        <section className="relative overflow-hidden rounded-[2rem] border border-stone-800/80 bg-[linear-gradient(135deg,rgba(120,53,15,0.22),rgba(12,10,9,0.94)_46%,rgba(8,47,73,0.45))] p-8 shadow-[0_35px_120px_rgba(0,0,0,0.42)] lg:p-10 2xl:p-12">
          <div className="absolute inset-y-0 right-0 hidden w-1/3 bg-[radial-gradient(circle_at_center,_rgba(245,158,11,0.18),_transparent_62%)] lg:block" />
          <div className="relative grid gap-8 xl:grid-cols-[1.4fr_0.9fr] 2xl:grid-cols-[1.55fr_0.8fr]">
            <div>
              <p className="text-xs uppercase tracking-[0.42em] text-amber-300/80">Execution Doctrine</p>
              <h2 className="mt-3 max-w-4xl text-4xl font-semibold tracking-tight text-stone-100 xl:text-5xl 2xl:max-w-5xl">
                Paper the spread-capture workflow before a single live dollar touches it.
              </h2>
              <p className="mt-4 max-w-4xl text-base leading-7 text-stone-300 2xl:max-w-5xl">
                This board is built around your actual edge: volatile sectors, choppy names, optionable underlyings,
                strict limit behavior, and operator-visible settings before the system graduates from paper to real capital.
              </p>
              <div className="mt-6 flex flex-wrap gap-3 text-sm">
                <span className="rounded-full border border-amber-400/25 bg-amber-400/10 px-4 py-2 text-amber-200">
                  Limit-only mindset
                </span>
                <span className="rounded-full border border-sky-400/25 bg-sky-400/10 px-4 py-2 text-sky-200">
                  Top-sector rotation
                </span>
                <span className="rounded-full border border-emerald-400/25 bg-emerald-400/10 px-4 py-2 text-emerald-200">
                  Paper-first validation
                </span>
              </div>
            </div>

            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-1 2xl:grid-cols-2">
              <StatCard
                label="Lead Sector Stack"
                value={leadSectors.length ? leadSectors.map((sector) => sector.sector_name).join(' | ') : 'Waiting'}
                hint="The screener now ranks the top 3 volatile sectors before looking for names."
                accent="amber"
              />
              <StatCard
                label="Lead Candidate"
                value={leadCandidate ? leadCandidate.symbol : 'None'}
                hint={
                  leadCandidate
                    ? `${leadCandidate.sector_name} | ${leadCandidate.relative_volume.toFixed(2)}x relative volume`
                    : 'Run the screener to load the first option-chain candidate.'
                }
                accent="sky"
              />
            </div>
          </div>
        </section>

        {mode === 'screener' && (
          <>
            <SectionCard
              title="Screener Settings"
              icon={<Settings2 className="h-5 w-5" />}
              actions={
                <button
                  onClick={() => void runScreener()}
                  disabled={screenerLoading}
                  className="inline-flex items-center gap-2 rounded-2xl border border-amber-400/30 bg-amber-400 px-4 py-2 text-sm font-semibold text-stone-950 transition hover:bg-amber-300 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <RefreshCcw className={`h-4 w-4 ${screenerLoading ? 'animate-spin' : ''}`} />
                  Refresh
                </button>
              }
            >
              <form className="grid gap-4 md:grid-cols-2 xl:grid-cols-6" onSubmit={runScreener}>
                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Top Sectors</span>
                  <input
                    type="number"
                    min="1"
                    max="5"
                    value={screenerSettings.topSectors}
                    onChange={(event) =>
                      setScreenerSettings((current) => ({
                        ...current,
                        topSectors: Number(event.target.value),
                      }))
                    }
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                  />
                </label>

                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Lookback Days</span>
                  <input
                    type="number"
                    min="5"
                    max="90"
                    value={screenerSettings.lookbackDays}
                    onChange={(event) =>
                      setScreenerSettings((current) => ({
                        ...current,
                        lookbackDays: Number(event.target.value),
                      }))
                    }
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                  />
                </label>

                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Min Rel Vol</span>
                  <input
                    type="number"
                    min="1"
                    step="0.1"
                    value={screenerSettings.minRelativeVolume}
                    onChange={(event) =>
                      setScreenerSettings((current) => ({
                        ...current,
                        minRelativeVolume: Number(event.target.value),
                      }))
                    }
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                  />
                </label>

                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Min MCap ($M)</span>
                  <input
                    type="number"
                    min="200"
                    step="25"
                    value={screenerSettings.minMarketCapMillions}
                    onChange={(event) =>
                      setScreenerSettings((current) => ({
                        ...current,
                        minMarketCapMillions: Number(event.target.value),
                      }))
                    }
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                  />
                </label>

                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Max Symbols</span>
                  <input
                    type="number"
                    min="50"
                    max="250"
                    step="25"
                    value={screenerSettings.maxSymbols}
                    onChange={(event) =>
                      setScreenerSettings((current) => ({
                        ...current,
                        maxSymbols: Number(event.target.value),
                      }))
                    }
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                  />
                </label>

                <div className="flex items-end gap-3">
                  <label className="flex-1 space-y-2">
                    <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Display Count</span>
                    <input
                      type="number"
                      min="5"
                      max="50"
                      value={screenerSettings.topN}
                      onChange={(event) =>
                        setScreenerSettings((current) => ({
                          ...current,
                          topN: Number(event.target.value),
                        }))
                      }
                      className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                    />
                  </label>
                  <button
                    type="submit"
                    disabled={screenerLoading}
                    className="inline-flex h-[50px] items-center gap-2 rounded-2xl bg-stone-100 px-4 font-semibold text-stone-950 transition hover:bg-white disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <ScanSearch className="h-4 w-4" />
                    Run
                  </button>
                </div>
              </form>

              <div className="mt-5 flex flex-wrap items-center gap-3 text-sm text-stone-400">
                <span className="rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1.5">
                  Top-sector expansion widens the optionable universe without abandoning the volatility thesis.
                </span>
                <span className="rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1.5">
                  Sort order stays volatility, then relative volume, then market cap.
                </span>
                {lastScreenedAt && (
                  <span className="rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1.5">
                    Last run {format(lastScreenedAt, 'h:mm:ss a')}
                  </span>
                )}
              </div>

              {screenerError && (
                <div className="mt-5 flex items-start gap-3 rounded-2xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-300">
                  <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" />
                  <span>{screenerError}</span>
                </div>
              )}
            </SectionCard>

            <div className="grid gap-5 lg:grid-cols-4">
              <StatCard
                label="Qualified Names"
                value={String(screenerResults?.qualified_candidate_count ?? 0)}
                hint="Names passing sector, volatility, relative-volume, and market-cap rules."
                accent="emerald"
              />
              <StatCard
                label="Lead Sector Vol"
                value={screenerResults?.selected_sector?.volatility ? screenerResults.selected_sector.volatility.toFixed(4) : '0.0000'}
                hint={screenerResults?.selected_sector?.sector_name ?? 'No sector scored yet'}
                accent="amber"
              />
              <StatCard
                label="Lead Candidate RV"
                value={leadCandidate ? `${leadCandidate.relative_volume.toFixed(2)}x` : '0.00x'}
                hint={leadCandidate ? `${leadCandidate.symbol} relative volume` : 'Waiting for candidate selection'}
                accent="sky"
              />
              <StatCard
                label="Rule Floor"
                value={`$${screenerSettings.minMarketCapMillions}M`}
                hint={`Minimum market cap with ${screenerSettings.minRelativeVolume.toFixed(1)}x relative volume floor.`}
                accent="rose"
              />
            </div>

            <div className="grid gap-6 xl:grid-cols-[0.95fr_1.05fr] 2xl:grid-cols-[1.05fr_1.2fr]">
              <SectionCard title="Sector Heat" icon={<BarChart3 className="h-5 w-5" />}>
                <div className="h-80">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={sectorChartData}>
                      <CartesianGrid stroke="#292524" strokeDasharray="3 3" vertical={false} />
                      <XAxis
                        dataKey="name"
                        stroke="#78716c"
                        tick={{ fill: '#a8a29e', fontSize: 12 }}
                        interval={0}
                        angle={-18}
                        textAnchor="end"
                        height={70}
                      />
                      <YAxis stroke="#78716c" tick={{ fill: '#a8a29e', fontSize: 12 }} />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: '#1c1917',
                          borderColor: '#44403c',
                          borderRadius: '1rem',
                          color: '#f5f5f4',
                        }}
                        formatter={(value: number) => [value.toFixed(4), 'volatility']}
                      />
                      <Bar dataKey="volatility" fill="#f59e0b" radius={[10, 10, 0, 0]} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>

                <div className="mt-5 grid gap-3 md:grid-cols-3">
                  {leadSectors.map((sector, index) => (
                    <div key={sector.sector_key} className="rounded-2xl border border-stone-800 bg-stone-900/70 p-4">
                      <p className="text-xs uppercase tracking-[0.26em] text-stone-500">Sector {index + 1}</p>
                      <p className="mt-2 text-lg font-semibold text-stone-100">{sector.sector_name}</p>
                      <p className="mt-1 text-sm text-stone-400">{sector.sector_symbol}</p>
                      <p className="mt-3 text-sm text-amber-300">Volatility {sector.volatility.toFixed(4)}</p>
                    </div>
                  ))}
                </div>
              </SectionCard>

              <SectionCard title="Sector Candidate Stacks" icon={<Layers3 className="h-5 w-5" />}>
                <div className="space-y-4">
                  {(screenerResults?.sector_candidates ?? []).map((group) => (
                    <div key={group.sector.sector_key} className="rounded-3xl border border-stone-800 bg-stone-900/60 p-5">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                          <h3 className="text-lg font-semibold text-stone-100">{group.sector.sector_name}</h3>
                          <p className="text-sm text-stone-400">
                            {group.candidate_count} qualified names | sector vol {group.sector.volatility.toFixed(4)}
                          </p>
                        </div>
                        <span className="rounded-full border border-amber-400/25 bg-amber-400/10 px-3 py-1 text-sm text-amber-200">
                          {group.sector.sector_symbol}
                        </span>
                      </div>

                      <div className="mt-4 flex flex-wrap gap-2">
                        {group.candidates.length === 0 && (
                          <span className="text-sm text-stone-500">No names survived the current rules.</span>
                        )}
                        {group.candidates.slice(0, 8).map((candidate) => (
                          <span
                            key={`${group.sector.sector_key}-${candidate.symbol}`}
                            className="rounded-full border border-stone-700 bg-stone-950 px-3 py-1.5 text-sm text-stone-200"
                          >
                            {candidate.symbol} | {candidate.relative_volume.toFixed(2)}x
                          </span>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </SectionCard>
            </div>

            <SectionCard title="Combined Candidate Ladder" icon={<Target className="h-5 w-5" />}>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[880px] text-left text-sm">
                  <thead className="border-b border-stone-800 text-xs uppercase tracking-[0.22em] text-stone-500">
                    <tr>
                      <th className="px-4 py-3 font-medium">Rank</th>
                      <th className="px-4 py-3 font-medium">Symbol</th>
                      <th className="px-4 py-3 font-medium">Sector</th>
                      <th className="px-4 py-3 font-medium">Volatility</th>
                      <th className="px-4 py-3 font-medium">Rel Vol</th>
                      <th className="px-4 py-3 font-medium">Market Cap</th>
                      <th className="px-4 py-3 font-medium">Price</th>
                      <th className="px-4 py-3 font-medium">Exchange</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-stone-800/70">
                    {(screenerResults?.candidates ?? []).map((candidate, index) => (
                      <tr key={candidate.symbol} className="hover:bg-stone-900/70">
                        <td className="px-4 py-4 text-stone-500">{index + 1}</td>
                        <td className="px-4 py-4">
                          <div className="font-semibold text-stone-100">{candidate.symbol}</div>
                        </td>
                        <td className="px-4 py-4 text-stone-300">{candidate.sector_name}</td>
                        <td className="px-4 py-4 font-mono text-amber-300">{candidate.volatility.toFixed(4)}</td>
                        <td className="px-4 py-4 font-mono text-sky-300">{candidate.relative_volume.toFixed(2)}x</td>
                        <td className="px-4 py-4 font-mono text-stone-200">{formatMarketCap(candidate.market_cap)}</td>
                        <td className="px-4 py-4 font-mono text-stone-200">${candidate.last_price.toFixed(2)}</td>
                        <td className="px-4 py-4 text-stone-400">{candidate.exchange}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </SectionCard>

            <div className="grid gap-6 xl:grid-cols-[0.9fr_1.1fr]">
              <SectionCard
                title="System Queue"
                icon={<Layers3 className="h-5 w-5" />}
                actions={
                  <span className="rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1 text-xs uppercase tracking-[0.2em] text-stone-400">
                    Top {systemQueue.length} subscribed
                  </span>
                }
              >
                <p className="text-sm leading-6 text-stone-400">
                  These are the highest-ranked system names that qualify for live subscription before any operator
                  overrides are added.
                </p>

                <div className="mt-5 grid gap-3 md:grid-cols-2">
                  {systemQueue.length === 0 && (
                    <div className="rounded-2xl border border-dashed border-stone-800 bg-stone-900/40 px-4 py-5 text-sm text-stone-500">
                      Run the screener to populate the system queue.
                    </div>
                  )}

                  {systemQueue.map((item, index) => (
                    <div key={`${item.symbol}-${index}`} className="rounded-2xl border border-stone-800 bg-stone-900/60 p-4">
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-xs uppercase tracking-[0.2em] text-stone-500">System {index + 1}</span>
                        <span className="rounded-full border border-amber-400/25 bg-amber-400/10 px-2 py-1 text-xs text-amber-200">
                          {item.source}
                        </span>
                      </div>
                      <p className="mt-3 text-lg font-semibold text-stone-100">{item.symbol}</p>
                      <p className="mt-2 text-sm leading-6 text-stone-400">{item.thesis || 'Top screener name'}</p>
                    </div>
                  ))}
                </div>
              </SectionCard>

              <SectionCard title="Active Subscription Queue" icon={<Radio className="h-5 w-5" />}>
                <p className="text-sm leading-6 text-stone-400">
                  This is the live OPRA plan: top system names first, then pinned overrides. The Python brain now loads
                  this queue instead of one flat merged watchlist.
                </p>

                <div className="mt-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
                  {subscriptionQueue.length === 0 && (
                    <div className="rounded-2xl border border-dashed border-stone-800 bg-stone-900/40 px-4 py-5 text-sm text-stone-500">
                      Run the screener or pin an override to build the queue.
                    </div>
                  )}

                  {subscriptionQueue.map((item, index) => (
                    <div key={`${item.source}-${item.symbol}-${index}`} className="rounded-2xl border border-stone-800 bg-stone-900/60 p-4">
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Queue {index + 1}</span>
                        <div className="flex items-center gap-2">
                          <span
                            className={`rounded-full border px-2 py-1 text-xs ${
                              item.source === 'system'
                                ? 'border-amber-400/25 bg-amber-400/10 text-amber-200'
                                : item.source === 'vix'
                                  ? 'border-rose-400/25 bg-rose-400/10 text-rose-200'
                                  : 'border-sky-400/25 bg-sky-400/10 text-sky-200'
                            }`}
                          >
                            {item.source}
                          </span>
                          {item.pinned && (
                            <span className="rounded-full border border-emerald-400/25 bg-emerald-400/10 px-2 py-1 text-xs text-emerald-200">
                              Pinned
                            </span>
                          )}
                        </div>
                      </div>
                      <p className="mt-3 text-lg font-semibold text-stone-100">{item.symbol}</p>
                      <p className="mt-2 text-sm leading-6 text-stone-400">
                        Bias {item.side_bias} {item.expiry ? `| ${item.expiry}` : ''}
                      </p>
                      {item.thesis && <p className="mt-2 text-sm leading-6 text-stone-500">{item.thesis}</p>}
                    </div>
                  ))}
                </div>
              </SectionCard>
            </div>

            <div className="grid gap-6 xl:grid-cols-[1.2fr_0.8fr]">
              <SectionCard
                title="Operator Overrides"
                icon={<ListOrdered className="h-5 w-5" />}
                actions={
                  <span className="rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1 text-xs uppercase tracking-[0.2em] text-stone-400">
                    {overrideLoading ? 'Saving' : `${operatorOverrides.length} saved`}
                  </span>
                }
              >
                <form className="grid gap-3 md:grid-cols-2 xl:grid-cols-4" onSubmit={addOperatorOverride}>
                  <label className="space-y-2">
                    <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Ticker</span>
                    <input
                      type="text"
                      value={overrideDraft.ticker}
                      onChange={(event) =>
                        setOverrideDraft((current) => ({
                          ...current,
                          ticker: event.target.value,
                        }))
                      }
                      placeholder="TQQQ, SOXL, UVXY"
                      className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                    />
                  </label>

                  <label className="space-y-2">
                    <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Queue</span>
                    <select
                      value={overrideDraft.lane}
                      onChange={(event) =>
                        setOverrideDraft((current) => ({
                          ...current,
                          lane: event.target.value as OverrideLane,
                        }))
                      }
                      className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                    >
                      <option value="override">Operator</option>
                      <option value="vix">VIX</option>
                    </select>
                  </label>

                  <label className="space-y-2">
                    <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Side Bias</span>
                    <select
                      value={overrideDraft.side_bias}
                      onChange={(event) =>
                        setOverrideDraft((current) => ({
                          ...current,
                          side_bias: event.target.value as OverrideSideBias,
                        }))
                      }
                      className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                    >
                      <option value="neutral">Neutral</option>
                      <option value="call">Call Bias</option>
                      <option value="put">Put Bias</option>
                      <option value="both">Both Sides</option>
                    </select>
                  </label>

                  <label className="space-y-2">
                    <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Priority</span>
                    <input
                      type="number"
                      value={overrideDraft.priority}
                      onChange={(event) =>
                        setOverrideDraft((current) => ({
                          ...current,
                          priority: Number(event.target.value),
                        }))
                      }
                      className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                    />
                  </label>

                  <label className="space-y-2 xl:col-span-1">
                    <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Expiry Note</span>
                    <input
                      type="text"
                      value={overrideDraft.expiry}
                      onChange={(event) =>
                        setOverrideDraft((current) => ({
                          ...current,
                          expiry: event.target.value,
                        }))
                      }
                      placeholder="0DTE, weekly, 2026-04-17"
                      className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                    />
                  </label>

                  <label className="space-y-2 md:col-span-2 xl:col-span-2">
                    <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Thesis</span>
                    <input
                      type="text"
                      value={overrideDraft.thesis}
                      onChange={(event) =>
                        setOverrideDraft((current) => ({
                          ...current,
                          thesis: event.target.value,
                        }))
                      }
                      placeholder="Operator note for why this setup belongs in queue."
                      className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                    />
                  </label>

                  <div className="flex items-end gap-3 xl:col-span-1">
                    <label className="flex h-[50px] flex-1 items-center justify-between rounded-2xl border border-stone-800 bg-stone-900/70 px-4">
                      <span className="text-xs uppercase tracking-[0.2em] text-stone-500">Pinned</span>
                      <input
                        type="checkbox"
                        checked={overrideDraft.pinned}
                        onChange={(event) =>
                          setOverrideDraft((current) => ({
                            ...current,
                            pinned: event.target.checked,
                          }))
                        }
                        className="h-5 w-5 rounded border-stone-700 bg-stone-900 text-amber-400 focus:ring-amber-400/30"
                      />
                    </label>
                    <button
                      type="submit"
                      disabled={overrideLoading}
                      className="inline-flex h-[50px] items-center justify-center gap-2 rounded-2xl bg-amber-400 px-4 font-semibold text-stone-950 transition hover:bg-amber-300 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <Plus className="h-4 w-4" />
                      Add
                    </button>
                  </div>
                </form>

                <p className="mt-4 text-sm leading-6 text-stone-400">
                  Drag within the lane to reprioritize. Pinned overrides are eligible for the live subscription queue
                  after the top system names.
                </p>

                {overrideError && (
                  <div className="mt-4 flex items-start gap-3 rounded-2xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-300">
                    <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" />
                    <span>{overrideError}</span>
                  </div>
                )}

                <div className="mt-5">{renderOverrideCards(overrideQueue, 'override')}</div>
              </SectionCard>

              <SectionCard
                title="VIX Queue"
                icon={<Target className="h-5 w-5" />}
                actions={
                  <span className="rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1 text-xs uppercase tracking-[0.2em] text-stone-400">
                    {vixQueue.length} queued
                  </span>
                }
              >
                <p className="text-sm leading-6 text-stone-400">
                  Keep VIX-style ideas isolated from the normal operator overrides so you can track them separately and
                  decide later which of them belong in automation.
                </p>
                <p className="mt-2 text-sm leading-6 text-stone-500">
                  Pinned VIX items are included in the subscription plan when the downstream broker/data path supports
                  them. Unsupported symbols will be skipped by the brain with a log line.
                </p>

                <div className="mt-5">{renderOverrideCards(vixQueue, 'vix')}</div>
              </SectionCard>
            </div>
          </>
        )}

        {mode === 'backtest' && (
          <>
            <SectionCard title="Backtest Controls" icon={<Clock3 className="h-5 w-5" />}>
              <form onSubmit={runBacktest} className="grid gap-4 md:grid-cols-5">
                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Ticker</span>
                  <input
                    type="text"
                    value={ticker}
                    onChange={(event) => setTicker(event.target.value)}
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                  />
                </label>
                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Start</span>
                  <input
                    type="date"
                    value={startDate}
                    onChange={(event) => setStartDate(event.target.value)}
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70 [color-scheme:dark]"
                  />
                </label>
                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">End</span>
                  <input
                    type="date"
                    value={endDate}
                    onChange={(event) => setEndDate(event.target.value)}
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70 [color-scheme:dark]"
                  />
                </label>
                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Starting BP</span>
                  <input
                    type="number"
                    min="100"
                    value={startingBalance}
                    onChange={(event) => setStartingBalance(Number(event.target.value))}
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70"
                  />
                </label>
                <div className="flex items-end">
                  <button
                    type="submit"
                    disabled={backtestLoading}
                    className="inline-flex h-[50px] w-full items-center justify-center gap-2 rounded-2xl bg-amber-400 px-4 font-semibold text-stone-950 transition hover:bg-amber-300 disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <Zap className="h-4 w-4" />
                    {backtestLoading ? 'Running...' : 'Run Backtest'}
                  </button>
                </div>
              </form>

              {backtestError && (
                <div className="mt-5 flex items-start gap-3 rounded-2xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-300">
                  <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" />
                  <span>{backtestError}</span>
                </div>
              )}
            </SectionCard>

            {backtestResults && (
              <>
                <div className="grid gap-5 lg:grid-cols-4">
                  <StatCard
                    label="Final Balance"
                    value={`$${formatCurrency(backtestResults.finalBalance)}`}
                    hint="End-of-test equity."
                    accent="emerald"
                  />
                  <StatCard
                    label="Total Trades"
                    value={String(backtestResults.totalTrades)}
                    hint="Completed trade count over the requested window."
                    accent="amber"
                  />
                  <StatCard
                    label="Wins"
                    value={String(backtestResults.wins)}
                    hint={`${backtestResults.losses} losses`}
                    accent="sky"
                  />
                  <StatCard
                    label="Win Rate"
                    value={
                      backtestResults.totalTrades
                        ? `${((backtestResults.wins / backtestResults.totalTrades) * 100).toFixed(1)}%`
                        : '0.0%'
                    }
                    hint="Hit rate only; risk profile still matters more."
                    accent="rose"
                  />
                </div>

                <SectionCard title="Equity Curve" icon={<TrendingUp className="h-5 w-5" />}>
                  <div className="h-80">
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={backtestResults.equityCurve}>
                        <defs>
                          <linearGradient id="equityFill" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="5%" stopColor="#f59e0b" stopOpacity={0.35} />
                            <stop offset="95%" stopColor="#f59e0b" stopOpacity={0.03} />
                          </linearGradient>
                        </defs>
                        <CartesianGrid stroke="#292524" strokeDasharray="3 3" vertical={false} />
                        <XAxis
                          dataKey="date"
                          stroke="#78716c"
                          tick={{ fill: '#a8a29e', fontSize: 12 }}
                          tickFormatter={(value) => format(parseISO(value), 'MMM d')}
                        />
                        <YAxis
                          stroke="#78716c"
                          tick={{ fill: '#a8a29e', fontSize: 12 }}
                          tickFormatter={(value) => `$${Math.round(value / 1000)}k`}
                        />
                        <Tooltip
                          contentStyle={{
                            backgroundColor: '#1c1917',
                            borderColor: '#44403c',
                            borderRadius: '1rem',
                            color: '#f5f5f4',
                          }}
                          formatter={(value: number) => [`$${formatCurrency(value)}`, 'Equity']}
                          labelFormatter={(value: string) => format(parseISO(value), 'MMM d, yyyy')}
                        />
                        <Area type="monotone" dataKey="equity" stroke="#f59e0b" strokeWidth={2} fill="url(#equityFill)" />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </SectionCard>
              </>
            )}
          </>
        )}

        {mode === 'live' && (
          <>
            <SectionCard title="Live Simulation Controls" icon={<Radio className="h-5 w-5" />}>
              <div className="grid gap-4 md:grid-cols-3">
                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Ticker</span>
                  <input
                    type="text"
                    value={liveTicker}
                    disabled={isLiveActive}
                    onChange={(event) => setLiveTicker(event.target.value)}
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70 disabled:opacity-50"
                  />
                </label>
                <label className="space-y-2">
                  <span className="text-xs uppercase tracking-[0.24em] text-stone-500">Starting BP</span>
                  <input
                    type="number"
                    value={liveStartingBalance}
                    disabled={isLiveActive}
                    onChange={(event) => setLiveStartingBalance(Number(event.target.value))}
                    className="w-full rounded-2xl border border-stone-800 bg-stone-900/70 px-4 py-3 text-stone-100 outline-none transition focus:border-amber-400/70 disabled:opacity-50"
                  />
                </label>
                <div className="flex items-end">
                  <button
                    onClick={toggleLiveMode}
                    className={`inline-flex h-[50px] w-full items-center justify-center gap-2 rounded-2xl px-4 font-semibold transition ${
                      isLiveActive
                        ? 'border border-rose-400/30 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20'
                        : 'bg-amber-400 text-stone-950 hover:bg-amber-300'
                    }`}
                  >
                    <Activity className="h-4 w-4" />
                    {isLiveActive ? 'Stop Live Feed' : 'Start Live Feed'}
                  </button>
                </div>
              </div>

              {liveError && (
                <div className="mt-5 flex items-start gap-3 rounded-2xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-300">
                  <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" />
                  <span>{liveError}</span>
                </div>
              )}
            </SectionCard>

            <div className="grid gap-5 lg:grid-cols-4">
              <StatCard
                label="Live Price"
                value={liveData?.price ? `$${liveData.price.toFixed(2)}` : '--'}
                hint="Current simulated quote."
                accent="sky"
              />
              <StatCard
                label="Settled Cash"
                value={liveData?.settledCash ? `$${liveData.settledCash.toFixed(2)}` : '--'}
                hint="Available settled buying power."
                accent="emerald"
              />
              <StatCard
                label="Position"
                value={liveData?.position ? liveData.position.type : 'Flat'}
                hint={liveData?.position ? `Entry $${liveData.position.entryPrice.toFixed(2)}` : 'Waiting for a signal'}
                accent="amber"
              />
              <StatCard
                label="Trades"
                value={liveData?.trades ? String(liveData.trades.length) : '0'}
                hint="Completed trades in this live simulation session."
                accent="rose"
              />
            </div>

            <SectionCard title="Live Ledger" icon={<ShieldCheck className="h-5 w-5" />}>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[760px] text-left text-sm">
                  <thead className="border-b border-stone-800 text-xs uppercase tracking-[0.22em] text-stone-500">
                    <tr>
                      <th className="px-4 py-3 font-medium">Time</th>
                      <th className="px-4 py-3 font-medium">Type</th>
                      <th className="px-4 py-3 font-medium">Exit</th>
                      <th className="px-4 py-3 font-medium">Entry</th>
                      <th className="px-4 py-3 font-medium">Exit Price</th>
                      <th className="px-4 py-3 font-medium">PnL</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-stone-800/70">
                    {(liveData?.trades ?? []).length === 0 && (
                      <tr>
                        <td colSpan={6} className="px-4 py-10 text-center text-stone-500">
                          No trades yet.
                        </td>
                      </tr>
                    )}
                    {(liveData?.trades ?? []).slice().reverse().map((trade: any, index: number) => (
                      <tr key={`${trade.exitDate}-${index}`} className="hover:bg-stone-900/70">
                        <td className="px-4 py-4 text-stone-300">{format(parseISO(trade.exitDate), 'HH:mm:ss')}</td>
                        <td className="px-4 py-4 text-stone-100">{trade.type}</td>
                        <td className="px-4 py-4 text-stone-400">{trade.exitReason}</td>
                        <td className="px-4 py-4 font-mono text-stone-200">${trade.entryPrice.toFixed(2)}</td>
                        <td className="px-4 py-4 font-mono text-stone-200">${trade.exitPrice.toFixed(2)}</td>
                        <td className={`px-4 py-4 font-mono ${trade.pnl >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
                          {trade.pnl >= 0 ? '+' : ''}${formatCurrency(trade.pnl)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </SectionCard>
          </>
        )}

        {mode === 'execution' && (
          <ExecutionPanel />
        )}

        <section className="rounded-[2rem] border border-stone-800/80 bg-stone-950/70 p-6">
          <div className="flex flex-wrap items-center gap-3 text-sm text-stone-400">
            <div className="inline-flex items-center gap-2 rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1.5">
              <DollarSign className="h-4 w-4 text-amber-300" />
              OPRA latency only matters if we keep heavy inference out of the execution path.
            </div>
            <div className="inline-flex items-center gap-2 rounded-full border border-stone-800 bg-stone-900/70 px-3 py-1.5">
              <ScanSearch className="h-4 w-4 text-sky-300" />
              FinBERT belongs as a sidecar score later, not in the immediate spread-capture decision loop.
            </div>
          </div>
        </section>
        {mode === 'warroom' && (
          <WarRoom />
        )}
        {mode === 'portapotty' && (
          <PortaPotty />
        )}
      </main>
    </div>
  );
}

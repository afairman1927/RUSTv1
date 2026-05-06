import React, { useEffect, useState } from 'react';
import { Archive, AlertOctagon, TrendingUp, RefreshCcw, HandCoins } from 'lucide-react';
import { invoke } from '@tauri-apps/api/core';

type TriageCategory = 'Flush' | 'Hold' | 'Dig';

type PositionTriage = {
  symbol: string;
  qty: number;
  avg_cost: number;
  market_price: number;
  category: TriageCategory;
  reason: string;
};

type PortaPottyState = {
  timestamp: number;
  total_bags: number;
  total_flush_value: number;
  items: PositionTriage[];
};

function formatCurrency(n: number) {
  return n.toLocaleString(undefined, { style: 'currency', currency: 'USD' });
}

export default function PortaPotty() {
  const [data, setData] = useState<PortaPottyState | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchPotty = async () => {
    setLoading(true);
    try {
      // Use Tauri IPC to trigger the backend triage logic
      const triages: PositionTriage[] = await invoke('sync_portfolio');
      
      let flushValue = 0;
      for (const t of triages) {
        if (t.category === 'Flush') {
          flushValue += Math.abs(t.qty * t.market_price);
        }
      }

      setData({
        timestamp: Date.now(),
        total_bags: triages.length,
        total_flush_value: flushValue,
        items: triages,
      });
      setError(null);
    } catch (e: any) {
      setError(typeof e === 'string' ? e : e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void fetchPotty();
    const interval = setInterval(fetchPotty, 10000); // 10 sec refresh
    return () => clearInterval(interval);
  }, []);

  if (!data) {
    return (
      <div className="flex justify-center p-20 text-stone-500">
        <RefreshCcw className="h-6 w-6 animate-spin" />
      </div>
    );
  }

  const flushBags = (data.items || []).filter(b => b.category === 'Flush');
  const digBags = (data.items || []).filter(b => b.category === 'Dig');
  const holdBags = (data.items || []).filter(b => b.category === 'Hold');

  return (
    <div className="space-y-8">
      {/* HEADER */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-4">
          <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-rose-500/10 text-rose-300 shadow-[0_0_15px_rgba(244,63,94,0.3)]">
            <Archive className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-xl font-semibold text-stone-100">Porta Potty (Portfolio Janitor)</h1>
            <p className="text-sm text-stone-500">Automatically evaluating dead accounts and trapped capital globally.</p>
          </div>
        </div>

        <button 
          onClick={fetchPotty}
          disabled={loading}
          className="rounded-xl border border-stone-800 bg-gradient-to-t from-stone-900 to-stone-800 px-5 py-2.5 text-sm font-medium text-stone-300 transition-all hover:border-stone-700 hover:text-stone-100 active:scale-95 disabled:opacity-50 shadow-md"
        >
          {loading ? 'Syncing...' : 'Sync with IBKR'}
        </button>
      </div>

      <div className="grid gap-6 md:grid-cols-3">
        <div className="rounded-3xl border border-rose-500/30 bg-gradient-to-br from-rose-500/10 to-stone-900/50 p-6 shadow-lg backdrop-blur">
          <p className="text-xs font-bold uppercase tracking-widest text-rose-400/80">Dead Flush Capital</p>
          <p className="mt-2 text-4xl font-bold text-rose-300 tracking-tight">{formatCurrency(data.total_flush_value || 0)}</p>
          <p className="text-xs font-medium text-rose-500/80 mt-2">{flushBags.length} items flagged for liquidation</p>
        </div>

        <div className="rounded-3xl border border-stone-800 bg-gradient-to-br from-stone-800/40 to-stone-900/50 p-6 shadow-lg backdrop-blur">
          <p className="text-xs font-bold uppercase tracking-widest text-stone-500">Total Bags Analysed</p>
          <p className="mt-2 text-4xl font-bold text-stone-300 tracking-tight">{data.total_bags || 0}</p>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-red-500/20 bg-red-500/10 p-4 text-sm text-red-400 flex items-center gap-2">
          <AlertOctagon className="h-4 w-4" />
          {error}
        </div>
      )}

      {/* FLUSH SECTION */}
      <div className="rounded-3xl border border-rose-500/20 bg-stone-950/70 p-6 shadow-xl backdrop-blur relative overflow-hidden">
        <div className="absolute top-0 right-0 p-32 bg-rose-500/5 rounded-full blur-3xl -mr-16 -mt-16 pointer-events-none" />
        
        <div className="flex items-center gap-3 border-b border-stone-800/80 pb-4 relative z-10">
          <AlertOctagon className="h-5 w-5 text-rose-400" />
          <h2 className="text-lg font-bold text-stone-100">Ready to Flush</h2>
        </div>

        <div className="divide-y divide-stone-800/60 mt-4 relative z-10">
          {flushBags.length === 0 && (
            <p className="py-8 text-center text-stone-500 text-sm">No items need flushing. Your port is clean!</p>
          )}
          {flushBags.map((bag, i) => {
            const pnl = (bag.market_price - bag.avg_cost) * bag.qty;
            const pnlPct = bag.avg_cost !== 0 ? ((bag.market_price - bag.avg_cost) / bag.avg_cost) * 100 : 0;
            return (
            <div key={i} className="flex flex-wrap items-center justify-between py-5 group transition-colors hover:bg-stone-900/40 -mx-4 px-4 rounded-xl">
              <div className="w-1/4">
                <p className="text-lg font-bold text-stone-200 tracking-wide">{bag.symbol}</p>
                <span className="rounded bg-rose-500/20 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-rose-300">
                  {bag.qty} QTY
                </span>
              </div>
              <div className="w-1/4 text-center">
                <p className="text-[10px] uppercase tracking-widest text-stone-500 font-semibold mb-1">P&L</p>
                <p className={`font-semibold ${pnlPct < 0 ? 'text-rose-400' : 'text-emerald-400'}`}>
                  {pnlPct > 0 ? '+' : ''}{pnlPct.toFixed(2)}%
                </p>
                <p className="text-xs font-mono text-stone-400 mt-0.5">{formatCurrency(pnl)}</p>
              </div>
              <div className="w-1/3">
                <p className="text-[10px] uppercase tracking-widest text-stone-500 font-semibold mb-1">Janitor's Take</p>
                <p className="text-sm text-stone-300 font-medium">{bag.reason}</p>
              </div>
              <div className="flex justify-end">
                <button title="Not wired to IBKR yet" className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-5 py-2.5 text-sm font-semibold text-rose-400 transition-all hover:bg-rose-500/20 hover:border-rose-500/50 hover:text-rose-300 active:scale-95">
                  Flush Now
                </button>
              </div>
            </div>
          )})}
        </div>
      </div>

      {/* DIG SECTION */}
      <div className="rounded-3xl border border-emerald-500/20 bg-stone-950/70 p-6 shadow-xl backdrop-blur relative overflow-hidden">
        <div className="absolute top-0 right-0 p-32 bg-emerald-500/5 rounded-full blur-3xl -mr-16 -mt-16 pointer-events-none" />
        
        <div className="flex items-center gap-3 border-b border-stone-800/80 pb-4 relative z-10">
          <TrendingUp className="h-5 w-5 text-emerald-400" />
          <h2 className="text-lg font-bold text-stone-100">Keep Digging (Winners)</h2>
        </div>

        <div className="divide-y divide-stone-800/60 mt-4 relative z-10">
          {digBags.length === 0 && (
            <p className="py-8 text-center text-stone-500 text-sm">No big winners flagged right now.</p>
          )}
          {digBags.map((bag, i) => {
            const pnl = (bag.market_price - bag.avg_cost) * bag.qty;
            const pnlPct = bag.avg_cost !== 0 ? ((bag.market_price - bag.avg_cost) / bag.avg_cost) * 100 : 0;
            return (
            <div key={i} className="flex flex-wrap items-center justify-between py-5 group transition-colors hover:bg-stone-900/40 -mx-4 px-4 rounded-xl">
              <div className="w-1/4">
                <p className="text-lg font-bold text-stone-200 tracking-wide">{bag.symbol}</p>
                <span className="rounded bg-emerald-500/20 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider text-emerald-300">
                  {bag.qty} QTY
                </span>
              </div>
              <div className="w-1/4 text-center">
                <p className="text-[10px] uppercase tracking-widest text-stone-500 font-semibold mb-1">P&L</p>
                <p className="font-semibold text-emerald-400">+{pnlPct.toFixed(2)}%</p>
                <p className="text-xs font-mono text-stone-400 mt-0.5">+{formatCurrency(pnl)}</p>
              </div>
              <div className="w-1/3">
                <p className="text-sm text-stone-300 mt-1 font-medium">{bag.reason}</p>
              </div>
              <div className="flex justify-end">
                <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-5 py-2 text-xs font-bold uppercase tracking-widest text-emerald-400">
                  Holding
                </div>
              </div>
            </div>
          )})}
        </div>
      </div>

      {/* HOLD/NOISE SECTION */}
      <div className="rounded-3xl border border-stone-800/80 bg-stone-950/70 p-6 shadow-xl backdrop-blur">
         <div className="flex items-center gap-3 border-b border-stone-800/80 pb-4">
          <HandCoins className="h-5 w-5 text-amber-400" />
          <h2 className="text-lg font-bold text-stone-100">The Noise (Holding)</h2>
        </div>
        <div className="divide-y divide-stone-800/60 mt-4">
          {holdBags.length === 0 && (
            <p className="py-8 text-center text-stone-500 text-sm">No regular bags holding right now.</p>
          )}
          {holdBags.map((bag, i) => {
            const pnlPct = bag.avg_cost !== 0 ? ((bag.market_price - bag.avg_cost) / bag.avg_cost) * 100 : 0;
            return (
            <div key={i} className="flex flex-wrap items-center justify-between py-4 text-sm group transition-colors hover:bg-stone-900/40 -mx-4 px-4 rounded-xl">
              <div className="w-1/4">
                <span className="font-semibold text-stone-300 text-base">{bag.symbol}</span>
                <span className="ml-2 rounded bg-stone-800 px-1.5 py-0.5 text-[10px] uppercase text-stone-400 font-bold">{bag.qty} QTY</span>
              </div>
              <div className="w-1/4">
                 <span className={`font-medium ${pnlPct < 0 ? 'text-rose-400' : 'text-emerald-400'}`}>
                  {pnlPct > 0 ? '+' : ''}{pnlPct.toFixed(2)}%
                </span>
              </div>
              <div className="w-1/3 text-stone-400 text-xs">
                {bag.reason}
              </div>
            </div>
          )})}
        </div>
      </div>

    </div>
  );
}

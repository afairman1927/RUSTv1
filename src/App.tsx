import React, { useState, useEffect, useRef } from 'react';
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer, AreaChart, Area } from 'recharts';
import { Activity, DollarSign, Percent, Target, AlertTriangle, TrendingUp, TrendingDown, Clock, Radio } from 'lucide-react';
import { format, parseISO } from 'date-fns';

export default function App() {
  const [mode, setMode] = useState<'backtest' | 'live'>('backtest');
  
  // Backtest State
  const [ticker, setTicker] = useState('SPY');
  const [startDate, setStartDate] = useState('2023-01-01');
  const [endDate, setEndDate] = useState(new Date().toISOString().split('T')[0]);
  const [startingBalance, setStartingBalance] = useState(5000);
  const [loading, setLoading] = useState(false);
  const [results, setResults] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);

  // Live State
  const [liveTicker, setLiveTicker] = useState('SPY');
  const [liveStartingBalance, setLiveStartingBalance] = useState(5000);
  const [isLiveActive, setIsLiveActive] = useState(false);
  const [liveData, setLiveData] = useState<any>(null);
  const wsRef = useRef<WebSocket | null>(null);

  const runBacktest = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError(null);

    try {
      const response = await fetch('/api/backtest', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          ticker: ticker.toUpperCase(),
          startDate,
          endDate,
          startingBalance: Number(startingBalance),
        }),
      });

      const data = await response.json();

      if (!response.ok) {
        throw new Error(data.error || 'Failed to run backtest');
      }

      setResults(data);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const toggleLiveMode = () => {
    if (isLiveActive) {
      // Disconnect
      if (wsRef.current) {
        wsRef.current.send(JSON.stringify({ type: 'UNSUBSCRIBE' }));
        wsRef.current.close();
      }
      setIsLiveActive(false);
      setLiveData(null);
    } else {
      // Connect
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(`${protocol}//${window.location.host}`);
      
      ws.onopen = () => {
        ws.send(JSON.stringify({
          type: 'SUBSCRIBE',
          ticker: liveTicker,
          startingBalance: Number(liveStartingBalance)
        }));
        setIsLiveActive(true);
      };

      ws.onmessage = (event) => {
        const data = JSON.parse(event.data);
        if (data.type === 'TICK') {
          setLiveData(data);
        } else if (data.type === 'ERROR') {
          setError(data.message);
          setIsLiveActive(false);
          ws.close();
        }
      };

      ws.onerror = () => {
        setError('WebSocket connection error');
        setIsLiveActive(false);
      };

      wsRef.current = ws;
    }
  };

  useEffect(() => {
    return () => {
      if (wsRef.current) {
        wsRef.current.close();
      }
    };
  }, []);

  return (
    <div className="min-h-screen bg-neutral-950 text-neutral-100 font-sans selection:bg-emerald-500/30">
      {/* Header */}
      <header className="border-b border-neutral-800 bg-neutral-900/50 backdrop-blur-md sticky top-0 z-50">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 h-16 flex items-center justify-between">
          <div className="flex items-center space-x-3">
            <div className="w-8 h-8 bg-emerald-500 rounded-lg flex items-center justify-center shadow-[0_0_15px_rgba(16,185,129,0.5)]">
              <Activity className="w-5 h-5 text-neutral-950" />
            </div>
            <h1 className="text-xl font-bold tracking-tight text-white">Warlord Terminal</h1>
          </div>
          
          <div className="flex items-center space-x-4">
            <div className="flex bg-neutral-900 border border-neutral-800 rounded-lg p-1">
              <button
                onClick={() => setMode('backtest')}
                className={`px-4 py-1.5 rounded-md text-sm font-medium transition-colors ${mode === 'backtest' ? 'bg-neutral-800 text-white' : 'text-neutral-400 hover:text-neutral-200'}`}
              >
                Backtest
              </button>
              <button
                onClick={() => setMode('live')}
                className={`px-4 py-1.5 rounded-md text-sm font-medium transition-colors flex items-center ${mode === 'live' ? 'bg-emerald-500/20 text-emerald-400' : 'text-neutral-400 hover:text-neutral-200'}`}
              >
                <Radio className="w-4 h-4 mr-1.5" />
                Live Engine
              </button>
            </div>
            <div className="text-xs font-mono text-neutral-400 bg-neutral-800/50 px-3 py-1.5 rounded-full border border-neutral-700/50 hidden sm:block">
              CASH ACCOUNT MODE • 50% BP LIMIT
            </div>
          </div>
        </div>
      </header>

      <main className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-8">
        
        {mode === 'backtest' ? (
          <>
            {/* Intro Section */}
            <section className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl">
              <div className="max-w-3xl">
                <h2 className="text-2xl font-semibold text-white mb-2">The 50% BP Cash Account Strategy</h2>
                <p className="text-neutral-400 leading-relaxed">
                  This engine demonstrates a proof-of-concept options strategy designed for cash accounts. By never utilizing more than 50% of your settled buying power (BP) in a single session, you strictly manage risk. Based on real-world broker mechanics (like Public), funds from closed options trades are recycled immediately (T+0) when opened and closed within the same day, allowing you to compound profits and reuse capital within the same session. It uses RSI, MACD, and SMA to snipe entries.
                </p>
              </div>
            </section>

            {/* Controls */}
            <section className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl">
              <form onSubmit={runBacktest} className="grid grid-cols-1 md:grid-cols-5 gap-6 items-end">
                <div className="space-y-2">
                  <label className="text-xs font-medium text-neutral-400 uppercase tracking-wider">Ticker</label>
                  <input
                    type="text"
                    value={ticker}
                    onChange={(e) => setTicker(e.target.value)}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-emerald-500 focus:border-transparent transition-all outline-none font-mono"
                    placeholder="SPY"
                    required
                  />
                </div>
                <div className="space-y-2">
                  <label className="text-xs font-medium text-neutral-400 uppercase tracking-wider">Start Date</label>
                  <input
                    type="date"
                    value={startDate}
                    onChange={(e) => setStartDate(e.target.value)}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-emerald-500 focus:border-transparent transition-all outline-none [color-scheme:dark]"
                    required
                  />
                </div>
                <div className="space-y-2">
                  <label className="text-xs font-medium text-neutral-400 uppercase tracking-wider">End Date</label>
                  <input
                    type="date"
                    value={endDate}
                    onChange={(e) => setEndDate(e.target.value)}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-emerald-500 focus:border-transparent transition-all outline-none [color-scheme:dark]"
                    required
                  />
                </div>
                <div className="space-y-2">
                  <label className="text-xs font-medium text-neutral-400 uppercase tracking-wider">Starting Balance ($)</label>
                  <input
                    type="number"
                    value={startingBalance}
                    onChange={(e) => setStartingBalance(Number(e.target.value))}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-emerald-500 focus:border-transparent transition-all outline-none font-mono"
                    min="100"
                    required
                  />
                </div>
                <button
                  type="submit"
                  disabled={loading}
                  className="w-full bg-emerald-500 hover:bg-emerald-400 text-neutral-950 font-semibold rounded-lg px-4 py-2.5 transition-all disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center space-x-2 shadow-[0_0_20px_rgba(16,185,129,0.2)] hover:shadow-[0_0_25px_rgba(16,185,129,0.4)]"
                >
                  {loading ? (
                    <div className="w-5 h-5 border-2 border-neutral-950 border-t-transparent rounded-full animate-spin" />
                  ) : (
                    <>
                      <Target className="w-5 h-5" />
                      <span>Run Simulation</span>
                    </>
                  )}
                </button>
              </form>
              {error && (
                <div className="mt-4 p-4 bg-red-500/10 border border-red-500/20 rounded-lg flex items-start space-x-3 text-red-400">
                  <AlertTriangle className="w-5 h-5 shrink-0 mt-0.5" />
                  <p className="text-sm">{error}</p>
                </div>
              )}
            </section>

            {/* Results Dashboard */}
            {results && (
              <div className="space-y-8 animate-in fade-in slide-in-from-bottom-4 duration-700">
                {/* KPI Cards */}
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6">
                  <div className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl relative overflow-hidden group">
                    <div className="absolute top-0 right-0 p-4 opacity-10 group-hover:opacity-20 transition-opacity">
                      <DollarSign className="w-16 h-16 text-emerald-500" />
                    </div>
                    <p className="text-sm font-medium text-neutral-400 mb-1">Final Balance</p>
                    <p className="text-3xl font-bold text-white font-mono">
                      ${results.finalBalance.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                    </p>
                    <div className="mt-2 flex items-center text-sm">
                      <span className={`font-medium ${results.finalBalance >= startingBalance ? 'text-emerald-400' : 'text-red-400'}`}>
                        {((results.finalBalance - startingBalance) / startingBalance * 100).toFixed(2)}%
                      </span>
                      <span className="text-neutral-500 ml-2">Total Return</span>
                    </div>
                  </div>

                  <div className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl relative overflow-hidden group">
                    <div className="absolute top-0 right-0 p-4 opacity-10 group-hover:opacity-20 transition-opacity">
                      <Target className="w-16 h-16 text-blue-500" />
                    </div>
                    <p className="text-sm font-medium text-neutral-400 mb-1">Win Rate</p>
                    <p className="text-3xl font-bold text-white font-mono">
                      {results.totalTrades > 0 ? ((results.wins / results.totalTrades) * 100).toFixed(1) : 0}%
                    </p>
                    <div className="mt-2 text-sm text-neutral-500">
                      {results.wins} Wins / {results.losses} Losses
                    </div>
                  </div>

                  <div className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl relative overflow-hidden group">
                    <div className="absolute top-0 right-0 p-4 opacity-10 group-hover:opacity-20 transition-opacity">
                      <Activity className="w-16 h-16 text-purple-500" />
                    </div>
                    <p className="text-sm font-medium text-neutral-400 mb-1">Total Trades</p>
                    <p className="text-3xl font-bold text-white font-mono">{results.totalTrades}</p>
                    <div className="mt-2 text-sm text-neutral-500">
                      Over {results.equityCurve.length} trading days
                    </div>
                  </div>

                  <div className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl relative overflow-hidden group">
                    <div className="absolute top-0 right-0 p-4 opacity-10 group-hover:opacity-20 transition-opacity">
                      <Percent className="w-16 h-16 text-amber-500" />
                    </div>
                    <p className="text-sm font-medium text-neutral-400 mb-1">Avg Profit/Trade</p>
                    <p className="text-3xl font-bold text-white font-mono">
                      ${results.totalTrades > 0 ? (results.trades.reduce((sum: number, t: any) => sum + t.pnl, 0) / results.totalTrades).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : 0}
                    </p>
                    <div className="mt-2 text-sm text-neutral-500">
                      Net average per execution
                    </div>
                  </div>
                </div>

                {/* Chart */}
                <div className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl">
                  <h3 className="text-lg font-semibold text-white mb-6 flex items-center">
                    <TrendingUp className="w-5 h-5 mr-2 text-emerald-500" />
                    Equity Curve & BP Utilization
                  </h3>
                  <div className="h-[400px] w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={results.equityCurve} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
                        <defs>
                          <linearGradient id="colorEquity" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="5%" stopColor="#10b981" stopOpacity={0.3}/>
                            <stop offset="95%" stopColor="#10b981" stopOpacity={0}/>
                          </linearGradient>
                          <linearGradient id="colorSettled" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="5%" stopColor="#3b82f6" stopOpacity={0.3}/>
                            <stop offset="95%" stopColor="#3b82f6" stopOpacity={0}/>
                          </linearGradient>
                        </defs>
                        <CartesianGrid strokeDasharray="3 3" stroke="#262626" vertical={false} />
                        <XAxis 
                          dataKey="date" 
                          stroke="#525252" 
                          tick={{ fill: '#737373', fontSize: 12 }}
                          tickFormatter={(val) => format(parseISO(val), 'MMM yy')}
                          minTickGap={30}
                        />
                        <YAxis 
                          stroke="#525252" 
                          tick={{ fill: '#737373', fontSize: 12 }}
                          tickFormatter={(val) => `$${(val / 1000).toFixed(1)}k`}
                          domain={['auto', 'auto']}
                        />
                        <Tooltip 
                          contentStyle={{ backgroundColor: '#171717', borderColor: '#262626', borderRadius: '0.5rem', color: '#fff' }}
                          itemStyle={{ color: '#e5e5e5' }}
                          formatter={(value: number) => [`$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`, '']}
                          labelFormatter={(label) => format(parseISO(label as string), 'MMM d, yyyy')}
                        />
                        <Legend wrapperStyle={{ paddingTop: '20px' }} />
                        <Area type="monotone" dataKey="equity" name="Total Equity" stroke="#10b981" strokeWidth={2} fillOpacity={1} fill="url(#colorEquity)" />
                        <Area type="monotone" dataKey="settled" name="Settled BP" stroke="#3b82f6" strokeWidth={2} fillOpacity={1} fill="url(#colorSettled)" />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                {/* Trade Log */}
                <div className="bg-neutral-900 border border-neutral-800 rounded-2xl shadow-xl overflow-hidden">
                  <div className="p-6 border-b border-neutral-800">
                    <h3 className="text-lg font-semibold text-white flex items-center">
                      <Clock className="w-5 h-5 mr-2 text-blue-500" />
                      Trade Ledger
                    </h3>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-sm">
                      <thead className="bg-neutral-950/50 text-neutral-400 uppercase text-xs tracking-wider">
                        <tr>
                          <th className="px-6 py-4 font-medium">Entry Date</th>
                          <th className="px-6 py-4 font-medium">Exit Date</th>
                          <th className="px-6 py-4 font-medium">Type</th>
                          <th className="px-6 py-4 font-medium">Exit Reason</th>
                          <th className="px-6 py-4 font-medium text-right">Entry Price</th>
                          <th className="px-6 py-4 font-medium text-right">Exit Price</th>
                          <th className="px-6 py-4 font-medium text-right">Net PnL</th>
                          <th className="px-6 py-4 font-medium text-right">ROI</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-neutral-800/50">
                        {results.trades.length === 0 ? (
                          <tr>
                            <td colSpan={8} className="px-6 py-8 text-center text-neutral-500">
                              No trades executed in this period.
                            </td>
                          </tr>
                        ) : (
                          results.trades.slice().reverse().map((trade: any, idx: number) => (
                            <tr key={idx} className="hover:bg-neutral-800/20 transition-colors">
                              <td className="px-6 py-4 whitespace-nowrap text-neutral-300">
                                {format(parseISO(trade.entryDate.split('T')[0]), 'MMM d, yyyy')}
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap text-neutral-300">
                                {format(parseISO(trade.exitDate.split('T')[0]), 'MMM d, yyyy')}
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap">
                                <span className={`inline-flex items-center px-2 py-1 rounded-md text-xs font-medium border ${
                                  trade.type === 'CALL' ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20' :
                                  'bg-red-500/10 text-red-400 border-red-500/20'
                                }`}>
                                  {trade.type}
                                </span>
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap">
                                <span className={`inline-flex items-center px-2 py-1 rounded-md text-xs font-medium border ${
                                  trade.exitReason === 'TP' ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20' :
                                  trade.exitReason === 'STOP' ? 'bg-red-500/10 text-red-400 border-red-500/20' :
                                  'bg-blue-500/10 text-blue-400 border-blue-500/20'
                                }`}>
                                  {trade.exitReason}
                                </span>
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap text-right font-mono text-neutral-300">
                                ${trade.entryPrice.toFixed(2)}
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap text-right font-mono text-neutral-300">
                                ${trade.exitPrice.toFixed(2)}
                              </td>
                              <td className={`px-6 py-4 whitespace-nowrap text-right font-mono font-medium ${trade.pnl >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                                {trade.pnl >= 0 ? '+' : ''}${trade.pnl.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                              </td>
                              <td className={`px-6 py-4 whitespace-nowrap text-right font-mono ${trade.roi >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                                {trade.roi >= 0 ? '+' : ''}{trade.roi.toFixed(1)}%
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            )}
          </>
        ) : (
          /* Live Mode View */
          <div className="space-y-8 animate-in fade-in duration-500">
            <section className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-6 items-end">
                <div className="space-y-2">
                  <label className="text-xs font-medium text-neutral-400 uppercase tracking-wider">Ticker</label>
                  <input
                    type="text"
                    value={liveTicker}
                    onChange={(e) => setLiveTicker(e.target.value)}
                    disabled={isLiveActive}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-emerald-500 focus:border-transparent transition-all outline-none font-mono disabled:opacity-50"
                    placeholder="SPY"
                  />
                </div>
                <div className="space-y-2">
                  <label className="text-xs font-medium text-neutral-400 uppercase tracking-wider">Starting BP ($)</label>
                  <input
                    type="number"
                    value={liveStartingBalance}
                    onChange={(e) => setLiveStartingBalance(Number(e.target.value))}
                    disabled={isLiveActive}
                    className="w-full bg-neutral-950 border border-neutral-800 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-emerald-500 focus:border-transparent transition-all outline-none font-mono disabled:opacity-50"
                  />
                </div>
                <button
                  onClick={toggleLiveMode}
                  className={`w-full font-semibold rounded-lg px-4 py-2.5 transition-all flex items-center justify-center space-x-2 ${
                    isLiveActive 
                      ? 'bg-red-500/20 text-red-400 hover:bg-red-500/30 border border-red-500/30' 
                      : 'bg-emerald-500 hover:bg-emerald-400 text-neutral-950 shadow-[0_0_20px_rgba(16,185,129,0.2)]'
                  }`}
                >
                  {isLiveActive ? (
                    <>
                      <div className="w-2 h-2 bg-red-500 rounded-full animate-pulse" />
                      <span>Stop Engine</span>
                    </>
                  ) : (
                    <>
                      <Radio className="w-5 h-5" />
                      <span>Start Live Engine</span>
                    </>
                  )}
                </button>
              </div>
            </section>

            {isLiveActive && !liveData && (
              <div className="flex flex-col items-center justify-center py-20 space-y-4">
                <div className="w-8 h-8 border-4 border-emerald-500/30 border-t-emerald-500 rounded-full animate-spin" />
                <p className="text-neutral-400 font-mono animate-pulse">Establishing WebSocket connection & seeding indicators...</p>
              </div>
            )}

            {liveData && (
              <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
                {/* Live Price & Indicators */}
                <div className="lg:col-span-1 space-y-6">
                  <div className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl">
                    <div className="flex items-center justify-between mb-4">
                      <h3 className="text-neutral-400 font-medium">Live Quote</h3>
                      <div className="flex items-center space-x-2">
                        <div className="w-2 h-2 bg-emerald-500 rounded-full animate-pulse" />
                        <span className="text-xs text-emerald-500 font-mono">CONNECTED</span>
                      </div>
                    </div>
                    <div className="text-5xl font-bold text-white font-mono tracking-tight">
                      ${liveData.price?.toFixed(2)}
                    </div>
                    <div className="mt-6 space-y-4">
                      <div className="flex justify-between items-center border-b border-neutral-800 pb-2">
                        <span className="text-neutral-400 text-sm">EMA Stacking (9,21,50)</span>
                        <span className={`font-mono font-medium ${liveData.ema9 > liveData.ema21 && liveData.ema21 > liveData.ema50 ? 'text-emerald-400' : liveData.ema50 > liveData.ema21 && liveData.ema21 > liveData.ema9 ? 'text-red-400' : 'text-neutral-400'}`}>
                          {liveData.ema9 > liveData.ema21 && liveData.ema21 > liveData.ema50 ? 'BULLISH' : liveData.ema50 > liveData.ema21 && liveData.ema21 > liveData.ema9 ? 'BEARISH' : 'MIXED'}
                        </span>
                      </div>
                      <div className="flex justify-between items-center border-b border-neutral-800 pb-2">
                        <span className="text-neutral-400 text-sm">BB %B</span>
                        <span className={`font-mono font-medium ${liveData.bbPctB > 0.8 ? 'text-emerald-400' : liveData.bbPctB < 0.2 ? 'text-red-400' : 'text-white'}`}>
                          {liveData.bbPctB?.toFixed(2)}
                        </span>
                      </div>
                      <div className="flex justify-between items-center border-b border-neutral-800 pb-2">
                        <span className="text-neutral-400 text-sm">MACD Hist (12/26)</span>
                        <span className={`font-mono font-medium ${liveData.macdHist12_26 > 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                          {liveData.macdHist12_26?.toFixed(3)}
                        </span>
                      </div>
                      <div className="flex justify-between items-center border-b border-neutral-800 pb-2">
                        <span className="text-neutral-400 text-sm">MACD Hist (5/35)</span>
                        <span className={`font-mono font-medium ${liveData.macdHist5_35 > 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                          {liveData.macdHist5_35?.toFixed(3)}
                        </span>
                      </div>
                      <div className="flex justify-between items-center pb-2">
                        <span className="text-neutral-400 text-sm">ATR (7)</span>
                        <span className="font-mono font-medium text-white">
                          {liveData.atr7?.toFixed(2)}
                        </span>
                      </div>
                    </div>
                  </div>

                  <div className="bg-neutral-900 border border-neutral-800 rounded-2xl p-6 shadow-xl">
                    <h3 className="text-neutral-400 font-medium mb-4">Account Status</h3>
                    <div className="space-y-4">
                      <div>
                        <span className="text-xs text-neutral-500 uppercase">Settled BP</span>
                        <div className="text-2xl font-mono text-white">${liveData.settledCash?.toFixed(2)}</div>
                      </div>
                      {liveData.position ? (
                        <div className="p-4 bg-blue-500/10 border border-blue-500/20 rounded-xl">
                          <div className="flex items-center justify-between mb-2">
                            <span className="text-sm font-medium text-blue-400">ACTIVE POSITION</span>
                            <span className="text-xs bg-blue-500/20 text-blue-400 px-2 py-1 rounded">LONG</span>
                          </div>
                          <div className="space-y-1 text-sm">
                            <div className="flex justify-between">
                              <span className="text-neutral-400">Entry:</span>
                              <span className="font-mono text-white">${liveData.position.entryPrice.toFixed(2)}</span>
                            </div>
                            <div className="flex justify-between">
                              <span className="text-neutral-400">Risk:</span>
                              <span className="font-mono text-white">${liveData.position.risk.toFixed(2)}</span>
                            </div>
                            <div className="flex justify-between pt-2 border-t border-blue-500/20 mt-2">
                              <span className="text-neutral-400">Live PnL:</span>
                              <span className={`font-mono font-bold ${liveData.price > liveData.position.entryPrice ? 'text-emerald-400' : 'text-red-400'}`}>
                                {((liveData.price - liveData.position.entryPrice) / liveData.position.entryPrice * 20 * 100).toFixed(2)}%
                              </span>
                            </div>
                          </div>
                        </div>
                      ) : (
                        <div className="p-4 bg-neutral-950 border border-neutral-800 rounded-xl flex items-center justify-center text-neutral-500 text-sm font-mono">
                          SEARCHING FOR ENTRY...
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                {/* Live Trade Ledger */}
                <div className="lg:col-span-2 bg-neutral-900 border border-neutral-800 rounded-2xl shadow-xl overflow-hidden flex flex-col">
                  <div className="p-6 border-b border-neutral-800">
                    <h3 className="text-lg font-semibold text-white flex items-center">
                      <Clock className="w-5 h-5 mr-2 text-blue-500" />
                      Live Trade Ledger
                    </h3>
                  </div>
                  <div className="flex-1 overflow-y-auto p-0">
                    <table className="w-full text-left text-sm">
                      <thead className="bg-neutral-950/50 text-neutral-400 uppercase text-xs tracking-wider sticky top-0">
                        <tr>
                          <th className="px-6 py-4 font-medium">Time</th>
                          <th className="px-6 py-4 font-medium">Type</th>
                          <th className="px-6 py-4 font-medium">Exit Reason</th>
                          <th className="px-6 py-4 font-medium text-right">Entry</th>
                          <th className="px-6 py-4 font-medium text-right">Exit</th>
                          <th className="px-6 py-4 font-medium text-right">PnL</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-neutral-800/50">
                        {liveData.trades?.length === 0 ? (
                          <tr>
                            <td colSpan={6} className="px-6 py-12 text-center text-neutral-500">
                              Waiting for first trade execution...
                            </td>
                          </tr>
                        ) : (
                          liveData.trades?.slice().reverse().map((trade: any, idx: number) => (
                            <tr key={idx} className="hover:bg-neutral-800/20 transition-colors">
                              <td className="px-6 py-4 whitespace-nowrap text-neutral-300 font-mono">
                                {format(parseISO(trade.exitDate), 'HH:mm:ss')}
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap">
                                <span className={`inline-flex items-center px-2 py-1 rounded-md text-xs font-medium border ${
                                  trade.type === 'CALL' ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20' :
                                  'bg-red-500/10 text-red-400 border-red-500/20'
                                }`}>
                                  {trade.type}
                                </span>
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap">
                                <span className={`inline-flex items-center px-2 py-1 rounded-md text-xs font-medium border ${
                                  trade.exitReason === 'TP' ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20' :
                                  trade.exitReason === 'STOP' ? 'bg-red-500/10 text-red-400 border-red-500/20' :
                                  'bg-blue-500/10 text-blue-400 border-blue-500/20'
                                }`}>
                                  {trade.exitReason}
                                </span>
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap text-right font-mono text-neutral-300">
                                ${trade.entryPrice.toFixed(2)}
                              </td>
                              <td className="px-6 py-4 whitespace-nowrap text-right font-mono text-neutral-300">
                                ${trade.exitPrice.toFixed(2)}
                              </td>
                              <td className={`px-6 py-4 whitespace-nowrap text-right font-mono font-medium ${trade.pnl >= 0 ? 'text-emerald-400' : 'text-red-400'}`}>
                                {trade.pnl >= 0 ? '+' : ''}${trade.pnl.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </main>
    </div>
  );
}

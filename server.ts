import express from 'express';
import cors from 'cors';
import YahooFinance from 'yahoo-finance2';
import { RSI, MACD, SMA, EMA, BollingerBands, ATR } from 'technicalindicators';
import { createServer as createViteServer } from 'vite';
import { createServer } from 'http';
import { WebSocketServer } from 'ws';
import { execFile, spawn } from 'child_process';
import { promisify } from 'util';
import path from 'path';
import { promises as fs } from 'fs';

const yahooFinance = new YahooFinance();
const app = express();
const PORT = Number(process.env.PORT || 3000);
const HMR_PORT = Number(process.env.VITE_HMR_PORT || PORT + 1);
const SYSTEM_SUBSCRIBE_COUNT = Number(process.env.ATHENA_SYSTEM_SUBSCRIBE_COUNT || 4);
const server = createServer(app);
const wss = new WebSocketServer({ server });
const execFileAsync = promisify(execFile);
const legacyManualWatchlistPath = path.join(process.cwd(), 'athena_protocol', 'manual_watchlist.json');
const operatorOverridesPath = path.join(process.cwd(), 'athena_protocol', 'operator_overrides.json');
const stopStackScriptPath = path.join(process.cwd(), 'stop_athena_stack.bat');
const portaPottyPath = path.join(process.cwd(), 'athena_protocol', 'porta_potty.json');

app.use(cors());
app.use(express.json());

function sanitizeTicker(value: string) {
  return value.trim().toUpperCase().replace(/[^A-Z.^-]/g, '');
}

type OverrideLane = 'override' | 'vix';
type OverrideSideBias = 'neutral' | 'call' | 'put' | 'both';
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
type QueueSource = 'system' | 'override' | 'vix';
type SubscriptionQueueItem = {
  symbol: string;
  source: QueueSource;
  pinned: boolean;
  side_bias: OverrideSideBias;
  expiry: string;
  thesis: string;
  priority: number;
};

function createOverrideId() {
  return `override-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function sanitizeOverrideLane(value: unknown): OverrideLane {
  return String(value).trim().toLowerCase() === 'vix' ? 'vix' : 'override';
}

function sanitizeSideBias(value: unknown): OverrideSideBias {
  const normalized = String(value).trim().toLowerCase();
  if (normalized === 'call' || normalized === 'put' || normalized === 'both') {
    return normalized;
  }
  return 'neutral';
}

function normalizeOverride(raw: any, index: number): OperatorOverride | null {
  const ticker = sanitizeTicker(String(raw?.ticker ?? raw?.symbol ?? ''));
  if (!ticker) {
    return null;
  }

  const priorityNumber = Number(raw?.priority);
  return {
    id: String(raw?.id || createOverrideId()),
    ticker,
    side_bias: sanitizeSideBias(raw?.side_bias),
    expiry: String(raw?.expiry ?? '').trim(),
    thesis: String(raw?.thesis ?? '').trim(),
    priority: Number.isFinite(priorityNumber) ? Math.round(priorityNumber) : Math.max(1, 100 - index),
    pinned: Boolean(raw?.pinned),
    lane: sanitizeOverrideLane(raw?.lane),
  };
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

function buildLegacyOverrides(tickers: string[]) {
  return tickers
    .map((value, index) =>
      normalizeOverride(
        {
          ticker: value,
          side_bias: 'neutral',
          expiry: '',
          thesis: '',
          priority: Math.max(1, 100 - index),
          pinned: false,
          lane: 'override',
        },
        index,
      ),
    )
    .filter((override): override is OperatorOverride => Boolean(override));
}

async function readLegacyManualWatchlist() {
  try {
    const raw = await fs.readFile(legacyManualWatchlistPath, 'utf-8');
    const parsed = JSON.parse(raw);
    const tickers = Array.isArray(parsed?.tickers) ? parsed.tickers : [];
    return tickers
      .map((value: string) => sanitizeTicker(String(value)))
      .filter((value: string, index: number, arr: string[]) => value.length > 0 && arr.indexOf(value) === index);
  } catch {
    return [];
  }
}

async function ensureOperatorOverridesFile() {
  try {
    await fs.access(operatorOverridesPath);
    return;
  } catch {
    await fs.mkdir(path.dirname(operatorOverridesPath), { recursive: true });
  }

  const legacyTickers = await readLegacyManualWatchlist();
  const overrides = buildLegacyOverrides(legacyTickers);
  await fs.writeFile(operatorOverridesPath, JSON.stringify({ overrides }, null, 2));
}

async function loadOperatorOverrides() {
  await ensureOperatorOverridesFile();
  const raw = await fs.readFile(operatorOverridesPath, 'utf-8');
  const parsed = JSON.parse(raw);
  const overrides = Array.isArray(parsed?.overrides) ? parsed.overrides : [];

  return sortOverrides(
    overrides
      .map((value: any, index: number) => normalizeOverride(value, index))
      .filter((override): override is OperatorOverride => Boolean(override)),
  );
}

async function saveOperatorOverrides(overrides: OperatorOverride[]) {
  const cleaned = sortOverrides(
    overrides
      .map((value, index) => normalizeOverride(value, index))
      .filter((override): override is OperatorOverride => Boolean(override)),
  );

  await ensureOperatorOverridesFile();
  await fs.writeFile(operatorOverridesPath, JSON.stringify({ overrides: cleaned }, null, 2));
  return cleaned;
}

function buildSystemQueue(candidates: any[]) {
  return candidates.slice(0, SYSTEM_SUBSCRIBE_COUNT).map(
    (candidate: any): SubscriptionQueueItem => ({
      symbol: sanitizeTicker(String(candidate?.symbol || '')),
      source: 'system',
      pinned: false,
      side_bias: 'neutral',
      expiry: '',
      thesis: candidate?.sector_name
        ? `${candidate.sector_name} vol ${Number(candidate.volatility || 0).toFixed(4)} | RV ${Number(candidate.relative_volume || 0).toFixed(2)}x`
        : '',
      priority: 0,
    }),
  ).filter((item) => item.symbol.length > 0);
}

function splitOverrideQueues(overrides: OperatorOverride[]) {
  return {
    overrideQueue: overrides.filter((override) => override.lane === 'override'),
    vixQueue: overrides.filter((override) => override.lane === 'vix'),
  };
}

function buildSubscriptionQueue(systemQueue: SubscriptionQueueItem[], overrides: OperatorOverride[]) {
  const queue: SubscriptionQueueItem[] = [];
  const seen = new Set<string>();

  for (const item of systemQueue) {
    if (!item.symbol || seen.has(item.symbol)) {
      continue;
    }
    seen.add(item.symbol);
    queue.push(item);
  }

  for (const override of sortOverrides(overrides).filter((item) => item.pinned)) {
    if (!override.ticker || seen.has(override.ticker)) {
      continue;
    }
    seen.add(override.ticker);
    queue.push({
      symbol: override.ticker,
      source: override.lane === 'vix' ? 'vix' : 'override',
      pinned: override.pinned,
      side_bias: override.side_bias,
      expiry: override.expiry,
      thesis: override.thesis,
      priority: override.priority,
    });
  }

  return queue;
}

async function runPythonScreener(settings: {
  lookbackDays: number;
  minRelativeVolume: number;
  minMarketCap: number;
  maxSymbols: number;
  topN: number;
  topSectors: number;
}) {
  const scriptPath = path.join(process.cwd(), 'athena_protocol', 'brain', 'sector_volatility_screener.py');
  const pythonPath = process.env.PYTHON_PATH || 'python';
  const args = [
    scriptPath,
    '--json',
    '--lookback-days', String(settings.lookbackDays),
    '--min-relative-volume', String(settings.minRelativeVolume),
    '--min-market-cap', String(settings.minMarketCap),
    '--max-symbols', String(settings.maxSymbols),
    '--top-n', String(settings.topN),
    '--top-sectors', String(settings.topSectors),
  ];

  const { stdout, stderr } = await execFileAsync(pythonPath, args, {
    cwd: process.cwd(),
    maxBuffer: 10 * 1024 * 1024,
  });

  if (stderr.trim()) {
    console.warn('[screener stderr]', stderr.trim());
  }

  return JSON.parse(stdout.trim());
}

// WebSocket Logic for Live Trading
wss.on('connection', (ws) => {
  let intervalId: NodeJS.Timeout;
  let currentTicker = '';
  let historicalQuotes: any[] = [];
  let settledCash = 5000;
  let position: any = null;
  let trades: any[] = [];

  ws.on('message', async (message) => {
    try {
      const data = JSON.parse(message.toString());
      
      if (data.type === 'SUBSCRIBE') {
        currentTicker = data.ticker.toUpperCase();
        settledCash = data.startingBalance || 5000;
        position = null;
        trades = [];

        // Fetch initial historical data (last 14 days) to seed indicators on 15m interval
        const endDate = new Date();
        const startDate = new Date();
        startDate.setDate(startDate.getDate() - 14);
        
        try {
          const chartResult = await yahooFinance.chart(currentTicker, { period1: startDate, period2: endDate, interval: '15m' });
          historicalQuotes = chartResult.quotes.filter(q => q.close !== null && q.high !== null && q.low !== null);
          
          // Start polling every 3 seconds for "live" data
          if (intervalId) clearInterval(intervalId);
          intervalId = setInterval(async () => {
            try {
              const quote = await yahooFinance.quote(currentTicker);
              const livePrice = quote.regularMarketPrice;
              if (!livePrice) return;

              // We simulate a 15m candle update with the live price
              // For simplicity, we just append it as a new quote, or update the last one if it's the same 15m period
              // To keep it simple, we'll just append it to calculate the latest indicator values
              const liveQuote = {
                close: livePrice,
                high: livePrice, // approximation
                low: livePrice,  // approximation
                date: new Date()
              };

              const quotes = [...historicalQuotes, liveQuote];
              const closes = quotes.map(q => q.close as number);
              const highs = quotes.map(q => q.high as number);
              const lows = quotes.map(q => q.low as number);
              
              const ema9Values = EMA.calculate({ period: 9, values: closes });
              const ema21Values = EMA.calculate({ period: 21, values: closes });
              const ema50Values = EMA.calculate({ period: 50, values: closes });
              const ema200Values = EMA.calculate({ period: 200, values: closes });
              const bbValues = BollingerBands.calculate({ period: 20, stdDev: 2, values: closes });
              const macd5_35Values = MACD.calculate({ values: closes, fastPeriod: 5, slowPeriod: 35, signalPeriod: 5, SimpleMAOscillator: false, SimpleMASignal: false });
              const macd12_26Values = MACD.calculate({ values: closes, fastPeriod: 12, slowPeriod: 26, signalPeriod: 9, SimpleMAOscillator: false, SimpleMASignal: false });
              const atr7Values = ATR.calculate({ high: highs, low: lows, close: closes, period: 7 });

              const cEma9 = ema9Values[ema9Values.length - 1];
              const cEma21 = ema21Values[ema21Values.length - 1];
              const cEma50 = ema50Values[ema50Values.length - 1];
              const cEma200 = ema200Values[ema200Values.length - 1];
              const cBb = bbValues[bbValues.length - 1];
              const cMacd5_35 = macd5_35Values[macd5_35Values.length - 1];
              const cMacd12_26 = macd12_26Values[macd12_26Values.length - 1];
              const cAtr7 = atr7Values[atr7Values.length - 1];
              const pAtr7 = atr7Values[atr7Values.length - 2];

              let bbPctB = null;
              if (cBb && cBb.upper && cBb.lower) {
                bbPctB = (livePrice - cBb.lower) / (cBb.upper - cBb.lower);
              }

              const macdHist5_35 = cMacd5_35 ? cMacd5_35.histogram : null;
              const macdHist12_26 = cMacd12_26 ? cMacd12_26.histogram : null;

              const now = new Date();
              const isEndOfDay = now.getHours() === 15 && now.getMinutes() >= 45;

              // Strategy Logic
              if (position) {
                const stockMove = (livePrice - position.entryPrice) / position.entryPrice;
                const directionMultiplier = position.type === 'CALL' ? 1 : -1;
                const optionMove = stockMove * directionMultiplier * 20; // 20x leverage
                const pnl = position.risk * optionMove;

                // Exit conditions
                if (optionMove <= -0.5 || optionMove >= 1.0 || isEndOfDay) {
                  const actualPnl = Math.max(pnl, -position.risk);
                  settledCash += position.risk + actualPnl; // Immediate T+0 settlement
                  
                  trades.push({
                    entryDate: position.entryDate,
                    exitDate: new Date().toISOString(),
                    ticker: currentTicker,
                    type: position.type,
                    exitReason: optionMove >= 1.0 ? 'TP' : (optionMove <= -0.5 ? 'STOP' : 'EOD_CLOSE'),
                    entryPrice: position.entryPrice,
                    exitPrice: livePrice,
                    pnl: actualPnl,
                    roi: (actualPnl / position.risk) * 100
                  });
                  position = null;
                }
              } else if (!isEndOfDay) {
                // Entry conditions
                const isCall = cEma9 > cEma21 && cEma21 > cEma50 && bbPctB !== null && bbPctB > 0.8 && macdHist12_26 !== null && macdHist12_26 > 0;
                const isPut = macdHist5_35 !== null && macdHist5_35 < 0 && macdHist12_26 !== null && macdHist12_26 < 0 && cAtr7 !== null && pAtr7 !== null && cAtr7 > pAtr7 && cEma50 !== null && cEma200 !== null && cEma50 < cEma200;

                if (isCall || isPut) {
                  const risk = settledCash * 0.50; // 50% BP
                  if (risk > 100) {
                    settledCash -= risk;
                    position = {
                      type: isCall ? 'CALL' : 'PUT',
                      entryDate: new Date().toISOString(),
                      entryPrice: livePrice,
                      risk
                    };
                  }
                }
              }

              ws.send(JSON.stringify({
                type: 'TICK',
                price: livePrice,
                ema9: cEma9,
                ema21: cEma21,
                ema50: cEma50,
                bbPctB,
                macdHist12_26,
                macdHist5_35,
                atr7: cAtr7,
                settledCash,
                position,
                trades
              }));

            } catch (err) {
              console.error('Polling error:', err);
            }
          }, 3000); // Poll every 3 seconds
        } catch (err) {
          ws.send(JSON.stringify({ type: 'ERROR', message: 'Failed to fetch initial data for ticker.' }));
        }
      } else if (data.type === 'UNSUBSCRIBE') {
        if (intervalId) clearInterval(intervalId);
      }
    } catch (e) {
      console.error('WS Message Error:', e);
    }
  });

  ws.on('close', () => {
    if (intervalId) clearInterval(intervalId);
  });
});

app.post('/api/backtest', async (req, res) => {
  try {
    const { ticker, startDate, endDate, startingBalance = 5000 } = req.body;
    
    const sixtyDaysAgo = new Date();
    sixtyDaysAgo.setDate(sixtyDaysAgo.getDate() - 59);
    if (new Date(startDate) < sixtyDaysAgo) {
      return res.status(400).json({ error: '0DTE Intraday backtesting requires a start date within the last 60 days.' });
    }

    const actualStartDate = new Date(startDate);
    actualStartDate.setDate(actualStartDate.getDate() - 14); // 14 days warmup for EMA 200 on 15m

    const queryOptions = { period1: actualStartDate, period2: new Date(endDate), interval: '15m' as const };
    const chartResult = await yahooFinance.chart(ticker, queryOptions);
    const result = chartResult.quotes.filter(q => q.close !== null && q.high !== null && q.low !== null);

    if (result.length === 0) {
      return res.status(400).json({ error: 'No data found for this ticker and date range.' });
    }

    const highs = result.map(q => q.high as number);
    const lows = result.map(q => q.low as number);
    const closes = result.map(q => q.close as number);

    const ema9 = EMA.calculate({ period: 9, values: closes });
    const ema21 = EMA.calculate({ period: 21, values: closes });
    const ema50 = EMA.calculate({ period: 50, values: closes });
    const ema200 = EMA.calculate({ period: 200, values: closes });
    const bb = BollingerBands.calculate({ period: 20, stdDev: 2, values: closes });
    const macd5_35 = MACD.calculate({ values: closes, fastPeriod: 5, slowPeriod: 35, signalPeriod: 5, SimpleMAOscillator: false, SimpleMASignal: false });
    const macd12_26 = MACD.calculate({ values: closes, fastPeriod: 12, slowPeriod: 26, signalPeriod: 9, SimpleMAOscillator: false, SimpleMASignal: false });
    const atr7 = ATR.calculate({ high: highs, low: lows, close: closes, period: 7 });

    const getAligned = (arr: any[], len: number) => [...new Array(len - arr.length).fill(null), ...arr];
    const aEma9 = getAligned(ema9, closes.length);
    const aEma21 = getAligned(ema21, closes.length);
    const aEma50 = getAligned(ema50, closes.length);
    const aEma200 = getAligned(ema200, closes.length);
    const aBb = getAligned(bb, closes.length);
    const aMacd5_35 = getAligned(macd5_35, closes.length);
    const aMacd12_26 = getAligned(macd12_26, closes.length);
    const aAtr7 = getAligned(atr7, closes.length);

    let settledCash = Number(startingBalance);
    let position: any = null;
    const trades = [];
    const equityCurve = [];

    const userStartDate = new Date(startDate).getTime();

    for (let i = 200; i < result.length; i++) {
      const quote = result[i];
      const currentDate = new Date(quote.date);
      const currentPrice = quote.close as number;
      
      if (currentDate.getTime() < userStartDate) continue;

      const cEma9 = aEma9[i];
      const cEma21 = aEma21[i];
      const cEma50 = aEma50[i];
      const cEma200 = aEma200[i];
      const cBb = aBb[i];
      const cMacd5_35 = aMacd5_35[i];
      const cMacd12_26 = aMacd12_26[i];
      const cAtr7 = aAtr7[i];
      const pAtr7 = aAtr7[i-1];

      let bbPctB = null;
      if (cBb && cBb.upper && cBb.lower) {
        bbPctB = (currentPrice - cBb.lower) / (cBb.upper - cBb.lower);
      }

      const macdHist5_35 = cMacd5_35 ? cMacd5_35.histogram : null;
      const macdHist12_26 = cMacd12_26 ? cMacd12_26.histogram : null;

      // Force close at 3:45 PM ET (15:45)
      const isEndOfDay = currentDate.getHours() === 15 && currentDate.getMinutes() >= 45;

      if (position) {
        const stockMove = (currentPrice - position.entryPrice) / position.entryPrice;
        const directionMultiplier = position.type === 'CALL' ? 1 : -1;
        const optionMove = stockMove * directionMultiplier * 20; 
        const pnl = position.risk * optionMove;

        if (optionMove >= 1.0 || optionMove <= -0.5 || isEndOfDay) {
          const actualPnl = Math.max(pnl, -position.risk);
          settledCash += position.risk + actualPnl;

          trades.push({
            entryDate: position.entryDate,
            exitDate: quote.date,
            ticker,
            type: position.type,
            exitReason: optionMove >= 1.0 ? 'TP' : (optionMove <= -0.5 ? 'STOP' : 'EOD_CLOSE'),
            entryPrice: position.entryPrice,
            exitPrice: currentPrice,
            pnl: actualPnl,
            roi: (actualPnl / position.risk) * 100
          });
          position = null;
        }
      } else if (!isEndOfDay) {
        const isCall = cEma9 > cEma21 && cEma21 > cEma50 && bbPctB !== null && bbPctB > 0.8 && macdHist12_26 !== null && macdHist12_26 > 0;
        const isPut = macdHist5_35 !== null && macdHist5_35 < 0 && macdHist12_26 !== null && macdHist12_26 < 0 && cAtr7 !== null && pAtr7 !== null && cAtr7 > pAtr7 && cEma50 !== null && cEma200 !== null && cEma50 < cEma200;

        if (isCall || isPut) {
          const risk = settledCash * 0.50;
          if (risk > 100) {
            settledCash -= risk;
            position = {
              type: isCall ? 'CALL' : 'PUT',
              entryDate: quote.date,
              entryPrice: currentPrice,
              risk
            };
          }
        }
      }

      // Record equity curve daily (at end of day)
      if (isEndOfDay) {
        let currentEquity = settledCash;
        if (position) {
          const stockMove = (currentPrice - position.entryPrice) / position.entryPrice;
          const directionMultiplier = position.type === 'CALL' ? 1 : -1;
          const optionMove = stockMove * directionMultiplier * 20;
          currentEquity += position.risk + Math.max(position.risk * optionMove, -position.risk);
        }
        equityCurve.push({
          date: quote.date,
          equity: currentEquity,
          settled: settledCash
        });
      }
    }

    res.json({
      trades,
      equityCurve,
      finalBalance: equityCurve[equityCurve.length - 1]?.equity || startingBalance,
      totalTrades: trades.length,
      wins: trades.filter(t => t.pnl > 0).length,
      losses: trades.filter(t => t.pnl <= 0).length,
    });

  } catch (e: any) {
    console.error(e);
    res.status(500).json({ error: e.message || 'Internal server error' });
  }
});

app.get('/api/watchlist', async (_req, res) => {
  try {
    const overrides = await loadOperatorOverrides();
    res.json({ tickers: overrides.map((override) => override.ticker) });
  } catch (e: any) {
    console.error('Watchlist load error:', e);
    res.status(500).json({ error: e.message || 'Failed to load watchlist.' });
  }
});

app.put('/api/watchlist', async (req, res) => {
  try {
    const rawTickers = Array.isArray(req.body?.tickers) ? req.body.tickers : [];
    const overrides = await saveOperatorOverrides(
      rawTickers.map((value, index) => ({
        id: createOverrideId(),
        ticker: String(value),
        side_bias: 'neutral',
        expiry: '',
        thesis: '',
        priority: Math.max(1, 100 - index),
        pinned: false,
        lane: 'override',
      })),
    );
    res.json({ tickers: overrides.map((override) => override.ticker) });
  } catch (e: any) {
    console.error('Watchlist save error:', e);
    res.status(500).json({ error: e.message || 'Failed to save watchlist.' });
  }
});

app.get('/api/operator-overrides', async (_req, res) => {
  try {
    const overrides = await loadOperatorOverrides();
    res.json({ overrides });
  } catch (e: any) {
    console.error('Operator override load error:', e);
    res.status(500).json({ error: e.message || 'Failed to load operator overrides.' });
  }
});

app.put('/api/operator-overrides', async (req, res) => {
  try {
    const rawOverrides = Array.isArray(req.body?.overrides) ? req.body.overrides : [];
    const overrides = await saveOperatorOverrides(rawOverrides);
    res.json({ overrides });
  } catch (e: any) {
    console.error('Operator override save error:', e);
    res.status(500).json({ error: e.message || 'Failed to save operator overrides.' });
  }
});

app.post('/api/control/end-all', async (_req, res) => {
  try {
    await fs.access(stopStackScriptPath);

    const child = spawn('cmd.exe', ['/c', stopStackScriptPath], {
      cwd: process.cwd(),
      detached: true,
      stdio: 'ignore',
      windowsHide: true,
    });
    child.unref();

    res.json({
      ok: true,
      message: 'Shutdown signal sent. Athena windows should close in a few seconds.',
    });
  } catch (e: any) {
    console.error('End-all control error:', e);
    res.status(500).json({ error: e.message || 'Failed to end Athena processes.' });
  }
});

app.get('/api/porta-potty', async (_req, res) => {
  try {
    const raw = await fs.readFile(portaPottyPath, 'utf-8');
    res.setHeader('Content-Type', 'application/json');
    res.send(raw);
  } catch (e: any) {
    if (e.code === 'ENOENT') {
      return res.json({ timestamp: 0, total_bags: 0, items: [] });
    }
    console.error('Porta potty load error:', e);
    res.status(500).json({ error: e.message || 'Failed to load porta potty data.' });
  }
});

app.get('/api/warroom', async (_req, res) => {
  try {
    const warroomPath = path.join(process.cwd(), 'athena_protocol', 'warroom.json');
    let brainData: any = {};
    try {
      const raw = await fs.readFile(warroomPath, 'utf-8');
      brainData = JSON.parse(raw);
    } catch {
      // file might not exist yet
    }
    
    // Fetch quotes for the ticker strip
    const symbols = ['^VIX', '^SPX', 'SPY', 'TQQQ'];
    const quotes = await Promise.all(symbols.map(async sym => {
       try {
         const q = await yahooFinance.quote(sym);
         return {
           symbol: sym.replace('^', ''),
           price: q.regularMarketPrice || 0,
           prev_close: q.regularMarketPreviousClose || 0,
           change: q.regularMarketChange || 0,
           change_pct: q.regularMarketChangePercent || 0,
           high: q.regularMarketDayHigh || 0,
           low: q.regularMarketDayLow || 0,
         };
       } catch { return null; }
    }));
    
    res.json({
      tickers: quotes.filter(q => q !== null),
      brain: brainData.brain || {
        connected: false,
        session_mode: 'NEUTRAL',
        vix_now: 0, prior_day_low: 0, prior_day_close: 0,
        morning_spike_fired: false, afternoon_spike_fired: false, eod_put_fired: false,
        active_signals: [], signal_log: []
      },
      synth: brainData.synth || {
        synthetic_vix: 0, real_vix: 0, delta: 0, strikes_t1: 0, strikes_t2: 0, gpu_us: 0, last_update: 0
      },
      timestamp: Date.now() / 1000
    });
  } catch (e: any) {
    res.status(500).json({ error: e.message });
  }
});

app.post('/api/screener', async (req, res) => {
  try {
    const {
      lookbackDays = 20,
      minRelativeVolume = 1.5,
      minMarketCap = 200_000_000,
      maxSymbols = 250,
      topN = 15,
      topSectors = 3,
    } = req.body ?? {};

    const result = await runPythonScreener({
      lookbackDays: Number(lookbackDays),
      minRelativeVolume: Number(minRelativeVolume),
      minMarketCap: Number(minMarketCap),
      maxSymbols: Number(maxSymbols),
      topN: Number(topN),
      topSectors: Number(topSectors),
    });

    const operatorOverrides = await loadOperatorOverrides();
    const systemQueue = buildSystemQueue(Array.isArray(result?.candidates) ? result.candidates : []);
    const { overrideQueue, vixQueue } = splitOverrideQueues(operatorOverrides);
    const subscriptionQueue = buildSubscriptionQueue(systemQueue, operatorOverrides);

    res.json({
      ...result,
      operator_overrides: operatorOverrides,
      system_queue: systemQueue,
      override_queue: overrideQueue,
      vix_queue: vixQueue,
      subscription_queue: subscriptionQueue,
    });
  } catch (e: any) {
    console.error('Screener error:', e);
    res.status(500).json({ error: e.message || 'Failed to run screener.' });
  }
});

async function startServer() {
  if (process.env.NODE_ENV !== 'production') {
    const vite = await createViteServer({
      server: {
        middlewareMode: true,
        hmr: {
          port: HMR_PORT,
          clientPort: HMR_PORT,
        },
      },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  }

  const onAddressInUse = (port: number) => {
    console.error(
      `Athena dashboard could not start because port ${port} is already in use. ` +
      `Use the existing dashboard window, click the red stop button first, or start on another port with PORT=3001 npm run dev.`,
    );
  };

  server.on('error', (error: any) => {
    if (error?.code === 'EADDRINUSE') {
      onAddressInUse(PORT);
      process.exit(1);
    }
    console.error('HTTP server error:', error);
    process.exit(1);
  });

  wss.on('error', (error: any) => {
    if (error?.code === 'EADDRINUSE') {
      onAddressInUse(PORT);
      process.exit(1);
    }
    console.error('WebSocket server error:', error);
    process.exit(1);
  });

  server.listen(PORT, '0.0.0.0', () => {
    console.log(`Server running on http://localhost:${PORT}`);
  });
}

startServer();

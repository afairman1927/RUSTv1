import express from 'express';
import cors from 'cors';
import YahooFinance from 'yahoo-finance2';
import { RSI, MACD, SMA, EMA, BollingerBands, ATR } from 'technicalindicators';
import { createServer as createViteServer } from 'vite';
import { createServer } from 'http';
import { WebSocketServer } from 'ws';

const yahooFinance = new YahooFinance();
const app = express();
const PORT = 3000;
const server = createServer(app);
const wss = new WebSocketServer({ server });

app.use(cors());
app.use(express.json());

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

async function startServer() {
  if (process.env.NODE_ENV !== 'production') {
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  }

  server.listen(PORT, '0.0.0.0', () => {
    console.log(`Server running on http://localhost:${PORT}`);
  });
}

startServer();

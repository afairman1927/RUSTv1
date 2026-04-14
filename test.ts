import YahooFinance from 'yahoo-finance2';
const yahooFinance = new YahooFinance();
yahooFinance.chart('SPY', { period1: '2023-01-01', period2: '2023-01-10', interval: '1d' })
  .then(res => console.log(res.quotes))
  .catch(console.error);

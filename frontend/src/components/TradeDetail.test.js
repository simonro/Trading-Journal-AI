import { computeStats, computeWhatIf, futuresPriceNote, getPriceAt } from './TradeDetail';

const trade = (side, execs) => ({ side, net_pnl: 0, executions: JSON.stringify(execs) });
const fill = (action, date, time, qty = 20, price = 21) => ({ action, date, time, qty, price });

test('hold time of an intraday trade', () => {
  const s = computeStats(trade('LONG', [
    fill('BOT', '2026-09-14', '09:35:00'),
    fill('SOLD', '2026-09-14', '11:40:00'),
  ]));
  expect(s.holdMinutes).toBe(125);
  expect(s.fmtHold(s.holdMinutes)).toBe('2h 5m');
  expect(s.fmtHold(45)).toBe('45m');
});

test('hold time of a multi-day trade counts the days, not just the time of day', () => {
  // the trade from the PR: BOT 20 @21.28 on 9/14, SOLD 20 @20.40 on 9/22, exit 12 minutes later in the day
  const s = computeStats(trade('LONG', [
    fill('BOT', '2026-09-14', '09:35:00', 20, 21.28),
    fill('SOLD', '2026-09-22', '09:47:00', 20, 20.40),
  ]));
  expect(s.holdMinutes).toBe(8 * 24 * 60 + 12);
  expect(s.fmtHold(s.holdMinutes)).toBe('8d 0h 12m');
  expect([s.openDate, s.openTime, s.closeDate, s.closeTime])
    .toEqual(['2026-09-14', '09:35:00', '2026-09-22', '09:47:00']);
});

test('fills are ordered by date before time of day', () => {
  // the exit's clock time is earlier than the entry's; sorting by time alone would swap them
  const s = computeStats(trade('SHORT', [
    fill('BOT', '2026-09-16', '10:00:00'),
    fill('SOLD', '2026-09-15', '15:30:00'),
  ]));
  expect([s.openDate, s.openTime]).toEqual(['2026-09-15', '15:30:00']);
  expect(s.holdMinutes).toBe(18 * 60 + 30);
  expect(s.fmtHold(s.holdMinutes)).toBe('18h 30m');
});

test('holds of 30 days or more show months', () => {
  const s = computeStats(trade('LONG', []));
  expect(s.fmtHold(45 * 24 * 60 + 61)).toBe('1mo 15d 1h 1m');
});

test('an open trade has no hold time', () => {
  const s = computeStats(trade('LONG', [fill('BOT', '2026-09-14', '09:35:00')]));
  expect(s.holdMinutes).toBeNull();
  expect(s.fmtHold(s.holdMinutes)).toBe('—');
});

test('an option trade counts 100 shares per contract in ROI', () => {
  const s = computeStats({ side: 'LONG', instrument_type: 'OPTION', net_pnl: 100, gross_pnl: 100,
    executions: JSON.stringify([fill('BOT', '2026-09-14', '09:35:00', 1, 2), fill('SOLD', '2026-09-14', '10:00:00', 1, 3)]) });
  expect(s.multiplier).toBe(100);
  expect(s.netRoi).toBeCloseTo(50);
});

test('a closed future uses the point value it was booked with', () => {
  const s = computeStats({ side: 'SHORT', instrument_type: 'FUTURE', ticker: '/ESZ26', net_pnl: 100, gross_pnl: 100,
    executions: JSON.stringify([fill('SOLD', '2026-09-14', '09:35:00', 1, 6002), fill('BOT', '2026-09-14', '10:00:00', 1, 6000)]) });
  expect(s.multiplier).toBeCloseTo(50);
  expect(s.netRoi).toBeNull();
});

test('a short put shows return on premium and on collateral', () => {
  const s = computeStats({ side: 'SHORT', instrument_type: 'OPTION', option_type: 'PUT', option_strike: 165,
    net_pnl: 185.67, gross_pnl: 187,
    executions: JSON.stringify([fill('SOLD', '2026-11-10', '09:42:00', 1, 6.5), fill('BOT', '2026-11-11', '15:54:00', 1, 4.63)]) });
  expect(s.adjustedCost).toBeCloseTo(650);
  expect(s.netRoi).toBeCloseTo(28.56);
  expect(s.collateral).toBe(16500);
  expect(s.collateralRoi).toBeCloseTo(1.125);
});

test('a stock keeps a multiplier of 1', () => {
  const s = computeStats({ side: 'LONG', net_pnl: 10, gross_pnl: 10,
    executions: JSON.stringify([fill('BOT', '2026-09-14', '09:35:00', 10, 20), fill('SOLD', '2026-09-14', '10:00:00', 10, 21)]) });
  expect(s.multiplier).toBe(1);
  expect(s.netRoi).toBeCloseTo(5);
});

// One bar a minute from firstUtc, each closing at its own minute number: the bar n minutes in closes at n.
const minuteBars = (firstUtc, count) => Array.from({ length: count }, (_, n) => ({
  t: new Date(Date.parse(firstUtc) + n * 60000).toISOString(), c: n,
}));

test('What If reads the bar at the Eastern time asked for on a summer day', () => {
  const bars = minuteBars('2026-07-15T13:30:00Z', 391); // 09:30 to 16:00 EDT
  expect(getPriceAt(bars, '09:30')).toBe(0);
  expect(getPriceAt(bars, '10:35')).toBe(65);
  expect(getPriceAt(bars, '16:00')).toBe(390);
  const late = minuteBars('2026-07-15T14:30:00Z', 331); // first trade at 10:30 EDT, the UTC hour of a winter open
  expect(getPriceAt(late, '10:35')).toBe(5);
});

test('What If reads the bar at the Eastern time asked for on a winter day', () => {
  const bars = minuteBars('2026-12-15T14:30:00Z', 391); // 09:30 to 16:00 EST
  expect(getPriceAt(bars, '09:30')).toBe(0);
  expect(getPriceAt(bars, '10:35')).toBe(65);
  expect(getPriceAt(bars, '16:00')).toBe(390);
});

test('What If reads the right bar when the bars start in premarket', () => {
  const summer = minuteBars('2026-07-15T08:00:00Z', 721); // 04:00 to 16:00 EDT
  const winter = minuteBars('2026-12-15T09:00:00Z', 721); // 04:00 to 16:00 EST
  const lateWinter = minuteBars('2026-12-15T13:00:00Z', 481); // 08:00 to 16:00 EST
  expect(getPriceAt(summer, '10:35')).toBe(395);
  expect(getPriceAt(winter, '10:35')).toBe(395);
  expect(getPriceAt(lateWinter, '10:35')).toBe(155);
});

test('What If skips a missing minute, stops at the last bar and shows no price without a dated bar', () => {
  const bars = minuteBars('2026-12-15T14:30:00Z', 391).filter(b => b.c !== 65);
  expect(getPriceAt(bars, '10:35')).toBe(66);
  expect(getPriceAt(bars, '16:30')).toBe(390);
  expect(getPriceAt([], '10:35')).toBeNull();
  expect(getPriceAt([{ t: '', c: 1 }], '10:35')).toBeNull();
});

test('What If skips the evening before when futures bars start at 18:00', () => {
  const winter = minuteBars('2026-12-14T23:00:00Z', 1380); // 18:00 EST to 17:00 EST the next day
  const summer = minuteBars('2026-07-14T22:00:00Z', 1380); // the same session in EDT
  expect(getPriceAt(winter, '10:35', '2026-12-15')).toBe(995);
  expect(getPriceAt(summer, '10:35', '2026-07-15')).toBe(995);
  expect(getPriceAt(winter, '16:00', '2026-12-15')).toBe(1320);
});

test('What If for a futures trade prices the minutes after the exit', () => {
  const bars = minuteBars('2026-12-14T23:00:00Z', 1380);
  const future = (time) => ({ side: 'LONG', instrument_type: 'FUTURE', ticker: '/ESH27', date: '2026-12-15',
    net_pnl: 100, gross_pnl: 100, executions: JSON.stringify([
      fill('BOT', '2026-12-15', '09:35:00', 1, 6000), fill('SOLD', '2026-12-15', time, 1, 6002)]) });
  const day = future('10:30:00');
  expect(computeWhatIf(bars, computeStats(day), day).map(s => s.price)).toEqual([995, 1000, 1020, 1050, 1320]);
  // An evening fill is dated the next session, so its real minute is not known here: no price beats a wrong one.
  const evening = future('21:10:00');
  expect(computeWhatIf(bars, computeStats(evening), evening)).toBeNull();
});

test('a futures What If names whose prices it shows', () => {
  expect(futuresPriceNote('/ESH27', 'FUTURE', { ticker: 'SPY', stand_in: true })).toMatch(/SPY, an ETF standing in for \/ESH27/);
  expect(futuresPriceNote('/ESH27', 'FUTURE', { ticker: '/ESH27', source: 'schwab' })).toMatch(/\/ESH27 from Schwab/);
  expect(futuresPriceNote('SPY', 'OPTION', { ticker: 'SPY' })).toBeNull();
});

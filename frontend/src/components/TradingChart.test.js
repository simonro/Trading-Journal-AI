import { render, screen, fireEvent } from '@testing-library/react';
import TradingChart, { TIMEFRAME_STORAGE_KEY } from './TradingChart';
import { chartApi } from '../api';

jest.mock('../api', () => ({
  chartApi: { get: jest.fn() },
}));

// jsdom has no canvas: a chart whose every method answers another stub.
jest.mock('lightweight-charts', () => {
  const stub = () => new Proxy(() => {}, {
    get: (_t, k) => (k === 'width' ? () => 600 : k === 'timeToCoordinate' ? () => null : k === Symbol.toPrimitive ? () => 0 : stub()),
    apply: () => stub(),
  });
  return {
    createChart: () => stub(), createSeriesMarkers: () => stub(),
    CandlestickSeries: {}, HistogramSeries: {}, LineSeries: {},
    ColorType: {}, CrosshairMode: {}, LineStyle: {}, LineType: {},
  };
});

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  chartApi.get.mockImplementation((ticker, _date, tf) =>
    Promise.resolve({ data: { bars: [], warning: `loaded:${ticker}:${tf}` } })
  );
});

afterEach(() => {
  jest.restoreAllMocks();
  localStorage.clear();
});

test('uses defaultTimeframe when no timeframe is saved', async () => {
  render(<TradingChart ticker="AAPL" date="2026-12-10" />);

  expect(screen.getByRole('button', { name: '5m' })).toHaveAttribute('aria-pressed', 'true');
  await screen.findByText('loaded:AAPL:5Min');
  expect(chartApi.get).toHaveBeenCalledWith('AAPL', '2026-12-10', '5Min', 1);
  expect(localStorage.getItem(TIMEFRAME_STORAGE_KEY)).toBeNull();
});

test('remembers the selected timeframe across remounts and loads its initial daysBack directly', async () => {
  const { unmount } = render(<TradingChart ticker="AAPL" date="2026-12-10" />);
  await screen.findByText('loaded:AAPL:5Min');

  fireEvent.click(screen.getByRole('button', { name: 'Daily' }));
  expect(localStorage.getItem(TIMEFRAME_STORAGE_KEY)).toBe('1Day');
  await screen.findByText('loaded:AAPL:1Day');
  expect(chartApi.get).toHaveBeenCalledTimes(2);
  expect(chartApi.get).toHaveBeenLastCalledWith('AAPL', '2026-12-10', '1Day', 366);

  unmount();
  chartApi.get.mockClear();

  render(<TradingChart ticker="MSFT" date="2026-12-11" />);
  expect(screen.getByRole('button', { name: 'Daily' })).toHaveAttribute('aria-pressed', 'true');
  await screen.findByText('loaded:MSFT:1Day');
  expect(chartApi.get).toHaveBeenCalledTimes(1);
  expect(chartApi.get).toHaveBeenCalledWith('MSFT', '2026-12-11', '1Day', 366);
});

test('falls back to defaultTimeframe when stored value is unknown', async () => {
  localStorage.setItem(TIMEFRAME_STORAGE_KEY, '4Hour');

  render(<TradingChart ticker="AAPL" date="2026-12-10" />);

  expect(screen.getByRole('button', { name: '5m' })).toHaveAttribute('aria-pressed', 'true');
  await screen.findByText('loaded:AAPL:5Min');
  expect(chartApi.get).toHaveBeenCalledWith('AAPL', '2026-12-10', '5Min', 1);
});

test('handles blocked localStorage without breaking timeframe switching', async () => {
  jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
  jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });

  render(<TradingChart ticker="AAPL" date="2026-12-10" />);
  await screen.findByText('loaded:AAPL:5Min');
  expect(chartApi.get).toHaveBeenCalledWith('AAPL', '2026-12-10', '5Min', 1);

  fireEvent.click(screen.getByRole('button', { name: '15m' }));
  expect(screen.getByRole('button', { name: '15m' })).toHaveAttribute('aria-pressed', 'true');
  await screen.findByText('loaded:AAPL:15Min');
  expect(chartApi.get).toHaveBeenLastCalledWith('AAPL', '2026-12-10', '15Min', 1);
});

const bar = { t: '2026-12-10T15:00:00Z', o: 1, h: 2, l: 0.5, c: 1.5, v: 10, vw: 1.4 };
const stopMove = [{ id: 1, kind: 'stop_moved', price: 6000, _sec: 1, _et: { date: '2026-12-10', time: '10:00:00' } }];

test('a futures chart drawn from an ETF says so in its title and its note', async () => {
  global.ResizeObserver = global.ResizeObserver || class { observe() {} disconnect() {} };
  chartApi.get.mockResolvedValue({ data: { ticker: 'SPY', stand_in: true, bars: [bar], warning: 'This is SPY, not /ESZ26.' } });
  render(<TradingChart ticker="/ESZ26" date="2026-12-10" instrumentType="FUTURE" events={stopMove} />);

  expect(await screen.findByText('This is SPY, not /ESZ26.')).toBeInTheDocument();
  expect(screen.getByRole('heading')).toHaveTextContent('SPY (stand-in for /ESZ26)');
  expect(await screen.findByText(/Stop and target history is not drawn/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Stop history' })).toBeNull();
});

test('a futures chart at the contract prices keeps its own title and draws the stop history', async () => {
  global.ResizeObserver = global.ResizeObserver || class { observe() {} disconnect() {} };
  chartApi.get.mockResolvedValue({ data: { ticker: '/ESZ26', source: 'schwab', bars: [bar] } });
  render(<TradingChart ticker="/ESZ26" date="2026-12-10" instrumentType="FUTURE" events={stopMove} />);

  expect(await screen.findByRole('button', { name: 'Stop history' })).toBeInTheDocument();
  expect(screen.getByRole('heading')).toHaveTextContent(/^\/ESZ26 ·/);
  expect(screen.queryByText(/Stop and target history is not drawn/)).toBeNull();
});

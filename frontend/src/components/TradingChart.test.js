import { render, screen, fireEvent } from '@testing-library/react';
import TradingChart, { TIMEFRAME_STORAGE_KEY } from './TradingChart';
import { chartApi } from '../api';

jest.mock('../api', () => ({
  chartApi: { get: jest.fn() },
}));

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

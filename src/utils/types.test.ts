import { getTradingPairProfile, isTradingPair, SUPPORTED_TRADING_PAIRS } from './types';

describe('supported trading pairs', () => {
  it('includes Binance Gold perpetual XAUUSDT', () => {
    expect(SUPPORTED_TRADING_PAIRS).toContain('XAUUSDT');
    expect(isTradingPair('XAUUSDT')).toBe(true);
  });

  it('marks XAUUSDT as TradFi gold with a conservative 10x leverage cap', () => {
    expect(getTradingPairProfile('XAUUSDT')).toEqual({
      assetClass: 'tradfi',
      displayName: 'Gold',
      maxLeverage: 10,
    });
  });
});

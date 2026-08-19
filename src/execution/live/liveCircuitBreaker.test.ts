let persistedState: unknown = null;
let getFails = false;
let setFails = false;
let persistedDbState: unknown = null;
let dbSetFails = false;

jest.mock('../../config', () => ({
  config: {
    app: { nodeEnv: 'test', logLevel: 'silent' },
    redis: { host: 'localhost', port: 6379, db: 0 },
  },
}));

jest.mock('../../redis/client', () => ({
  redis: {
    getJson: jest.fn(async () => {
      if (getFails) throw new Error('redis get failed');
      return persistedState;
    }),
    setJson: jest.fn(async (_key: string, value: unknown) => {
      if (setFails) throw new Error('redis set failed');
      persistedState = value;
    }),
  },
  CacheKeys: {
    liveCircuitBreaker: () => 'live:circuit_breaker',
  },
}));


jest.mock('../../database/connection', () => ({
  db: {
    queryOne: jest.fn(async () => persistedDbState ? { state: persistedDbState } : null),
    query: jest.fn(async (_sql: string, params?: unknown[]) => {
      if (dbSetFails) throw new Error('db set failed');
      if (params?.[0]) persistedDbState = JSON.parse(String(params[0]));
      return [];
    }),
  },
}));

import { LiveCircuitBreaker } from './liveCircuitBreaker';

describe('LiveCircuitBreaker', () => {
  beforeEach(() => {
    persistedState = null;
    getFails = false;
    setFails = false;
    persistedDbState = null;
    dbSetFails = false;
  });

  it('trips and persists active circuit breaker state', async () => {
    const breaker = new LiveCircuitBreaker();

    const state = await breaker.trip({
      reason: 'emergency failed',
      pair: 'BTCUSDT',
      direction: 'LONG',
      quantity: 0.1,
      exchangeOrderId: '123',
      lastErrorMessage: 'close rejected',
    });

    expect(state.active).toBe(true);
    expect((persistedState as { active: boolean }).active).toBe(true);
    expect((persistedDbState as { active: boolean }).active).toBe(true);
  });

  it('reports active persisted state as not allowed to trade', async () => {
    persistedState = {
      active: true,
      reason: 'manual inspection required',
      timestamp: Date.now(),
    };
    const breaker = new LiveCircuitBreaker();

    const result = await breaker.assertCanTrade();

    expect(result.allowed).toBe(false);
    expect(result.state.reason).toBe('manual inspection required');
  });

  it('resets with an auditable reason', async () => {
    persistedState = {
      active: true,
      reason: 'manual inspection required',
      timestamp: Date.now(),
    };
    const breaker = new LiveCircuitBreaker();

    const state = await breaker.reset('operator inspected exchange account');

    expect(state.active).toBe(false);
    expect(state.resetReason).toBe('operator inspected exchange account');
    expect((persistedState as { active: boolean }).active).toBe(false);
  });

  it('keeps trading disabled when reset persistence fails', async () => {
    persistedState = {
      active: true,
      reason: 'manual inspection required',
      timestamp: Date.now(),
    };
    const breaker = new LiveCircuitBreaker();
    await breaker.assertCanTrade();

    setFails = true;
    let rejected = false;
    try {
      await breaker.reset('operator inspected exchange account');
    } catch {
      rejected = true;
    }
    setFails = false;

    const result = await breaker.assertCanTrade();
    expect(rejected).toBe(true);
    expect(result.allowed).toBe(false);
    expect(result.state.active).toBe(true);
  });

  it('fails closed when persisted state cannot be read', async () => {
    getFails = true;
    const breaker = new LiveCircuitBreaker();

    const result = await breaker.assertCanTrade();

    expect(result.allowed).toBe(false);
    expect(result.state.active).toBe(true);
    expect(result.state.reason).toMatch(/persistence unavailable/);
  });

  it('retains local fail-closed state when both trip persistence stores fail', async () => {
    setFails = true;
    dbSetFails = true;
    const breaker = new LiveCircuitBreaker();

    await breaker.trip({
      reason: 'emergency failed',
      pair: 'BTCUSDT',
      direction: 'LONG',
      quantity: 0.1,
    });
    const result = await breaker.assertCanTrade();

    expect(result.allowed).toBe(false);
    expect(result.state.active).toBe(true);
  });

  it('does not let stale inactive persistence override a locally tripped breaker', async () => {
    persistedState = {
      active: false,
      reason: 'Live trading circuit breaker clear',
      timestamp: Date.now(),
    };
    setFails = true;
    const breaker = new LiveCircuitBreaker();

    await breaker.trip({
      reason: 'emergency failed',
      pair: 'BTCUSDT',
      direction: 'LONG',
      quantity: 0.1,
    });
    setFails = false;
    const result = await breaker.assertCanTrade();

    expect(result.allowed).toBe(false);
    expect(result.state.reason).toBe('emergency failed');
  });

  it('does not clear an active Redis breaker when the PostgreSQL reset write fails', async () => {
    persistedState = {
      active: true,
      reason: 'manual inspection required',
      timestamp: Date.now(),
    };
    persistedDbState = persistedState;
    const breaker = new LiveCircuitBreaker();
    await breaker.assertCanTrade();

    dbSetFails = true;
    await expect(breaker.reset('operator inspected exchange account')).rejects.toThrow(/db set failed/);
    dbSetFails = false;

    const result = await breaker.assertCanTrade();
    expect(result.allowed).toBe(false);
    expect((persistedState as { active: boolean }).active).toBe(true);
  });

  it('restores an active breaker from PostgreSQL when the Redis key is missing', async () => {
    persistedDbState = {
      active: true,
      reason: 'durable manual inspection required',
      timestamp: Date.now(),
    };
    persistedState = null;
    const breaker = new LiveCircuitBreaker();

    const result = await breaker.assertCanTrade();

    expect(result.allowed).toBe(false);
    expect(result.state.reason).toBe('durable manual inspection required');
  });

});

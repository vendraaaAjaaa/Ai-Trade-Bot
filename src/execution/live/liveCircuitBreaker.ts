/**
 * LIVE_CIRCUIT_BREAKER — fail-closed live kill switch.
 *
 * Active state is stored in both Redis and PostgreSQL. Any active copy wins over
 * an inactive copy, so a partial reset or transient persistence failure cannot
 * silently re-enable trading after process restart.
 */

import { redis, CacheKeys } from '../../redis/client';
import { db } from '../../database/connection';
import { createLogger } from '../../utils/logger';
import type { TradeDirection, TradingPair } from '../../utils/types';

const log = createLogger('live-circuit-breaker');

export interface LiveCircuitBreakerState {
  active: boolean;
  reason: string;
  pair?: TradingPair;
  direction?: TradeDirection;
  quantity?: number;
  exchangeOrderId?: string;
  timestamp: number;
  lastErrorMessage?: string;
  resetReason?: string;
  resetAt?: number;
}

export interface LiveCircuitBreakerTripInput {
  reason: string;
  pair: TradingPair;
  direction: TradeDirection;
  quantity: number;
  exchangeOrderId?: string;
  lastErrorMessage?: string;
}

interface BreakerDbRow {
  state: LiveCircuitBreakerState | string;
}

export class LiveCircuitBreaker {
  private localState: LiveCircuitBreakerState | null = null;

  async getState(): Promise<LiveCircuitBreakerState> {
    try {
      const [redisState, dbState] = await Promise.all([
        redis.getJson<LiveCircuitBreakerState>(CacheKeys.liveCircuitBreaker()),
        this.readDatabaseState(),
      ]);

      const candidates = [this.localState, redisState, dbState]
        .filter((state): state is LiveCircuitBreakerState => this.isValidState(state));

      // Safety invariant: an active state in ANY durable/local source wins. This
      // intentionally makes a partial reset fail closed until all stores agree.
      const active = candidates
        .filter((state) => state.active)
        .sort((a, b) => b.timestamp - a.timestamp)[0];
      if (active) {
        this.localState = active;
        return active;
      }

      const latest = candidates.sort((a, b) => b.timestamp - a.timestamp)[0];
      if (latest) {
        this.localState = latest;
        return latest;
      }

      const inactive = this.inactiveState();
      this.localState = inactive;
      return inactive;
    } catch (err) {
      log.error({ err }, 'Live circuit breaker state unavailable; failing closed');
      return this.failClosedState('Circuit breaker persistence unavailable');
    }
  }

  async assertCanTrade(): Promise<{ allowed: boolean; state: LiveCircuitBreakerState }> {
    const state = await this.getState();
    return { allowed: !state.active, state };
  }

  async trip(input: LiveCircuitBreakerTripInput): Promise<LiveCircuitBreakerState> {
    const state: LiveCircuitBreakerState = {
      active: true,
      reason: input.reason,
      pair: input.pair,
      direction: input.direction,
      quantity: input.quantity,
      exchangeOrderId: input.exchangeOrderId,
      timestamp: Date.now(),
      lastErrorMessage: input.lastErrorMessage,
    };

    this.localState = state;
    const [dbWrite, redisWrite] = await Promise.allSettled([
      this.writeDatabaseState(state),
      redis.setJson(CacheKeys.liveCircuitBreaker(), state),
    ]);

    if (dbWrite.status === 'rejected') {
      log.error({ err: dbWrite.reason, state }, 'Failed to persist live circuit breaker trip to PostgreSQL; local state retained');
    }
    if (redisWrite.status === 'rejected') {
      log.error({ err: redisWrite.reason, state }, 'Failed to persist live circuit breaker trip to Redis; local state retained');
    }

    log.error({ state }, 'CRITICAL: Live circuit breaker tripped');
    return state;
  }

  async reset(reason: string): Promise<LiveCircuitBreakerState> {
    const trimmed = reason.trim();
    if (trimmed.length < 8) {
      throw new Error('Circuit breaker reset requires a reason of at least 8 characters');
    }

    const previous = await this.getState();
    const state: LiveCircuitBreakerState = {
      active: false,
      reason: 'Manual reset',
      timestamp: Date.now(),
      resetReason: trimmed,
      resetAt: Date.now(),
    };

    try {
      // DB first: if Redis update fails afterward, the old active Redis copy still
      // wins on reads. If DB update fails, Redis is never cleared.
      await this.writeDatabaseState(state);
      await redis.setJson(CacheKeys.liveCircuitBreaker(), state);
    } catch (err) {
      this.localState = previous.active
        ? previous
        : this.failClosedState('Circuit breaker reset persistence failed');
      log.error({ err, resetReason: trimmed }, 'Circuit breaker reset persistence failed; trading remains disabled');
      throw err;
    }

    this.localState = state;
    log.warn({ resetReason: trimmed }, 'Live circuit breaker reset manually');
    return state;
  }

  private async readDatabaseState(): Promise<LiveCircuitBreakerState | null> {
    const row = await db.queryOne<BreakerDbRow>(
      `SELECT state FROM live_circuit_breaker_state WHERE id=1`,
    );
    if (!row) return null;
    if (typeof row.state === 'string') {
      try {
        return JSON.parse(row.state) as LiveCircuitBreakerState;
      } catch {
        throw new Error('Invalid PostgreSQL circuit breaker JSON state');
      }
    }
    return row.state;
  }

  private async writeDatabaseState(state: LiveCircuitBreakerState): Promise<void> {
    await db.query(
      `INSERT INTO live_circuit_breaker_state (id,state,updated_at)
       VALUES (1,$1::jsonb,NOW())
       ON CONFLICT (id) DO UPDATE SET state=EXCLUDED.state, updated_at=NOW()`,
      [JSON.stringify(state)],
    );
  }

  private isValidState(value: unknown): value is LiveCircuitBreakerState {
    if (!value || typeof value !== 'object') return false;
    const state = value as Partial<LiveCircuitBreakerState>;
    return typeof state.active === 'boolean'
      && typeof state.reason === 'string'
      && Number.isFinite(state.timestamp);
  }

  private failClosedState(reason: string): LiveCircuitBreakerState {
    if (this.localState?.active) return this.localState;

    this.localState = {
      active: true,
      reason,
      timestamp: Date.now(),
      lastErrorMessage: reason,
    };
    return this.localState;
  }

  private inactiveState(): LiveCircuitBreakerState {
    return {
      active: false,
      reason: 'Live trading circuit breaker clear',
      timestamp: Date.now(),
    };
  }
}

export const liveCircuitBreaker = new LiveCircuitBreaker();

import { config } from '../config';
import { createLogger } from '../utils/logger';
import { redis, CacheKeys } from '../redis/client';
import { db } from '../database/connection';
import { getTradingPairProfile, type TradingSignal, type RiskAssessment } from '../utils/types';
import { strategyManager } from '../strategy/strategyModes';

const log = createLogger('risk');

interface RiskState {
  dailyPnl: number;
  dailyLossCount: number;
  openPositions: number;
  lastLossTime: number;
  lastUpdated: number;
  startOfDayBalance: number;
}

interface DailyDbState {
  daily_pnl: string | number | null;
  daily_loss_count: string | number | null;
  last_loss_time: string | number | null;
}

interface ReservationCapableRedis {
  reserveCounterSlot?: (key: string, limit: number, ttlSeconds: number) => Promise<boolean>;
  releaseCounterSlot?: (key: string) => Promise<void>;
}

export class RiskManager {
  private state: RiskState = {
    dailyPnl: 0,
    dailyLossCount: 0,
    openPositions: 0,
    lastLossTime: 0,
    lastUpdated: 0,
    startOfDayBalance: 0,
  };

  async loadState(): Promise<void> {
    try {
      const cached = await redis.getJson<RiskState>(CacheKeys.riskState());
      if (cached && this.isSameDay(cached.lastUpdated) && this.isValidState(cached)) {
        this.state = {
          ...cached,
          startOfDayBalance: Number.isFinite(cached.startOfDayBalance) ? cached.startOfDayBalance : 0,
        };
        return;
      }

      // Missing/expired Redis state is reconstructed from durable trade records rather
      // than silently resetting daily PnL to zero.
      await this.rebuildDailyStateFromDatabase();
    } catch (err) {
      if (config.trading.mode === 'live') {
        log.error({ err }, 'Risk state unavailable in LIVE mode; refusing to fail open');
        throw new Error('Live risk state unavailable; trading is disabled until Redis/DB state is healthy');
      }

      log.warn({ err }, 'Risk state unavailable outside live mode; rebuilding conservatively from database');
      await this.rebuildDailyStateFromDatabase();
    }
  }

  async assessSignal(signal: TradingSignal, balance: number): Promise<RiskAssessment> {
    try {
      await this.loadState();
    } catch (err) {
      return this.reject(this.errorMessage(err), balance, signal);
    }

    const warnings: string[] = [];

    if (!Number.isFinite(balance) || balance <= 0) {
      return this.reject('Invalid account balance; refusing trade', balance, signal);
    }

    if (!Number.isFinite(this.state.startOfDayBalance) || this.state.startOfDayBalance <= 0) {
      // balance is expected to be wallet/realized equity. Reversing today's realized PnL
      // gives a stable approximation of the UTC day-start balance after cache rebuilds.
      this.state.startOfDayBalance = Math.max(0.01, balance - this.state.dailyPnl);
      try {
        await this.saveState();
      } catch (err) {
        return this.reject(this.errorMessage(err), balance, signal);
      }
    }

    const numericInputs = [
      signal.entry,
      signal.stopLoss,
      signal.takeProfit,
      signal.riskReward,
      signal.confidence,
      signal.indicators.atr,
    ];
    if (numericInputs.some((value) => !Number.isFinite(value))) {
      return this.reject('Signal contains invalid numeric values; refusing trade', balance, signal);
    }

    if (signal.entry <= 0 || signal.stopLoss <= 0 || signal.takeProfit <= 0) {
      return this.reject('Signal prices must be positive; refusing trade', balance, signal);
    }

    if (config.risk.defaultLeverage > config.risk.maxLeverage || config.risk.maxLeverage > 20) {
      return this.reject('Invalid leverage configuration; refusing trade', balance, signal);
    }

    if (
      !Number.isFinite(config.risk.maxPositionNotionalPercent)
      || config.risk.maxPositionNotionalPercent <= 0
      || config.risk.maxPositionNotionalPercent > 100
    ) {
      return this.reject('Invalid max position notional configuration; refusing trade', balance, signal);
    }

    if (
      !Number.isFinite(config.risk.maxPositionSizePercent)
      || config.risk.maxPositionSizePercent <= 0
      || config.risk.maxPositionSizePercent > 10
    ) {
      return this.reject('Invalid per-trade risk configuration; refusing trade', balance, signal);
    }

    // ---- Max daily realized-loss check using stable start-of-day equity ----
    const maxDailyLoss = this.state.startOfDayBalance * (config.risk.maxDailyLossPercent / 100);
    const currentDailyLoss = Math.abs(Math.min(this.state.dailyPnl, 0));
    if (currentDailyLoss >= maxDailyLoss) {
      return this.reject(`Daily loss limit reached ($${currentDailyLoss.toFixed(2)} / $${maxDailyLoss.toFixed(2)})`, balance, signal);
    }

    // ---- Max open positions ----
    if (this.state.openPositions >= config.risk.maxOpenPositions) {
      return this.reject(`Max open positions reached (${this.state.openPositions}/${config.risk.maxOpenPositions})`, balance, signal);
    }

    // ---- Cooldown after loss ----
    const cooldownMs = config.risk.cooldownAfterLossMinutes * 60 * 1000;
    if (this.state.lastLossTime > 0 && Date.now() - this.state.lastLossTime < cooldownMs) {
      const remainMin = Math.ceil((cooldownMs - (Date.now() - this.state.lastLossTime)) / 60000);
      return this.reject(`Cooldown active after loss. ${remainMin}min remaining.`, balance, signal);
    }

    // ---- Volatility check ----
    const atr = signal.indicators.atr;
    const priceVolatility = atr / signal.entry;
    if (priceVolatility > config.risk.volatilityThreshold) {
      warnings.push(`High volatility detected (ATR/Price: ${(priceVolatility * 100).toFixed(2)}%)`);
    }

    // ---- RR check ----
    if (signal.riskReward < config.risk.riskRewardMin) {
      return this.reject(
        `RR ${signal.riskReward.toFixed(2)} below minimum ${config.risk.riskRewardMin}`,
        balance,
        signal,
      );
    }

    // ---- Confidence check ----
    if (signal.confidence < config.signals.minConfidenceScore) {
      return this.reject(
        `Confidence ${signal.confidence}% below minimum ${config.signals.minConfidenceScore}%`,
        balance,
        signal,
      );
    }

    // ---- Position sizing (risk-based sizing with max-notional cap) ----
    const slDistance = Math.abs(signal.stopLoss - signal.entry) / signal.entry;
    if (!Number.isFinite(slDistance) || slDistance <= 0) {
      return this.reject('Stop-loss distance is zero or invalid; refusing trade', balance, signal);
    }

    const maxRiskAmount = balance * (config.risk.maxPositionSizePercent / 100);
    const riskPerUnit = slDistance * signal.entry;
    if (!Number.isFinite(riskPerUnit) || riskPerUnit <= 0) {
      return this.reject('Risk per unit is invalid; refusing trade', balance, signal);
    }

    const rawQuantity = maxRiskAmount / riskPerUnit;
    const maxNotionalQuantity = (balance * (config.risk.maxPositionNotionalPercent / 100)) / signal.entry;
    const positionSize = Math.min(rawQuantity, maxNotionalQuantity);
    const riskAmount = positionSize * riskPerUnit;

    if (!Number.isFinite(positionSize) || positionSize <= 0) {
      return this.reject('Calculated position size is zero or invalid; refusing trade', balance, signal);
    }

    if (riskAmount > maxRiskAmount + 1e-8) {
      return this.reject('Calculated risk exceeds maximum allowed risk; refusing trade', balance, signal);
    }

    const pairProfile = getTradingPairProfile(signal.pair);
    const leverage = Math.min(
      config.risk.defaultLeverage,
      config.risk.maxLeverage,
      strategyManager.getConfig().maxLeverage,
      pairProfile.maxLeverage,
    );

    if (leverage < config.risk.defaultLeverage && pairProfile.maxLeverage < config.risk.defaultLeverage) {
      warnings.push(`${signal.pair} leverage capped at ${pairProfile.maxLeverage}x for ${pairProfile.displayName}`);
    }

    log.info({
      pair: signal.pair,
      direction: signal.direction,
      confidence: signal.confidence,
      rr: signal.riskReward,
      positionSize: positionSize.toFixed(6),
    }, 'Risk assessment passed');

    return {
      isAllowed: true,
      positionSize,
      riskAmount,
      leverage,
      stopLossDistance: slDistance,
      riskReward: signal.riskReward,
      currentDrawdown: currentDailyLoss,
      dailyLoss: this.state.dailyPnl,
      openPositions: this.state.openPositions,
      warnings,
    };
  }

  /**
   * Atomically reserves one open-position slot in Redis. This closes the race where
   * concurrent signals both pass assessSignal() before either increments openPositions.
   */
  async reservePositionSlot(): Promise<boolean> {
    if (config.trading.mode !== 'live') return true;

    const reservationRedis = redis as unknown as ReservationCapableRedis;
    if (typeof reservationRedis.reserveCounterSlot !== 'function') {
      // Primarily supports isolated unit-test mocks. Production RedisClient always has
      // the atomic implementation; live runtime must never silently fall back.
      if (config.app.nodeEnv === 'test') return true;
      throw new Error('Atomic live risk reservation is unavailable');
    }

    try {
      // The reservation counter tracks only in-flight entries, so its limit must be
      // the remaining capacity after already-open durable positions. Otherwise an
      // account with 1/2 positions could still reserve two more concurrent entries.
      const availableSlots = Math.max(0, config.risk.maxOpenPositions - this.state.openPositions);
      if (availableSlots <= 0) return false;

      return await reservationRedis.reserveCounterSlot(
        CacheKeys.riskReservations(),
        availableSlots,
        120,
      );
    } catch (err) {
      log.error({ err }, 'Failed to reserve live position slot');
      throw new Error('Unable to reserve live risk capacity; refusing trade');
    }
  }

  async releasePositionSlot(): Promise<void> {
    if (config.trading.mode !== 'live') return;
    const reservationRedis = redis as unknown as ReservationCapableRedis;
    if (typeof reservationRedis.releaseCounterSlot !== 'function') {
      if (config.app.nodeEnv === 'test') return;
      throw new Error('Atomic live risk reservation release is unavailable');
    }
    await reservationRedis.releaseCounterSlot(CacheKeys.riskReservations());
  }

  async onPositionOpened(): Promise<void> {
    await this.loadState();
    // Database is authoritative for open-position count. This avoids lost updates
    // when multiple entries complete at nearly the same time.
    this.state.openPositions = await this.countOpenPositions();
    await this.saveState();
  }

  async onPositionClosed(pnl: number): Promise<void> {
    // The position row is transitioned to CLOSED before this callback. Rebuilding
    // from durable rows makes concurrent closes additive instead of racing on a
    // Redis read-modify-write of dailyPnl/openPositions.
    await this.rebuildDailyStateFromDatabase();
    await this.logRiskEvent(pnl < 0 ? 'position_loss' : 'position_win', pnl);
  }

  async getCurrentState(): Promise<RiskState> {
    await this.loadState();
    return { ...this.state };
  }

  private reject(reason: string, _balance: number, signal: TradingSignal): RiskAssessment {
    log.warn({ reason, pair: signal.pair }, 'Trade rejected by risk manager');
    return {
      isAllowed: false,
      reason,
      positionSize: 0,
      riskAmount: 0,
      leverage: 0,
      stopLossDistance: 0,
      riskReward: signal.riskReward,
      currentDrawdown: Math.abs(Math.min(this.state.dailyPnl, 0)),
      dailyLoss: this.state.dailyPnl,
      openPositions: this.state.openPositions,
      warnings: [reason],
    };
  }

  private async rebuildDailyStateFromDatabase(): Promise<void> {
    const now = new Date();
    const startOfUtcDay = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());

    try {
      const [daily] = await db.query<DailyDbState>(
        `SELECT
           COALESCE(SUM(realized_pnl), 0) AS daily_pnl,
           COUNT(*) FILTER (WHERE realized_pnl < 0) AS daily_loss_count,
           COALESCE(MAX(closed_at) FILTER (WHERE realized_pnl < 0), 0) AS last_loss_time
         FROM positions
         WHERE mode=$1 AND status IN ('CLOSED','LIQUIDATED') AND closed_at >= $2`,
        [config.trading.mode, startOfUtcDay],
      );

      const preservedStartOfDayBalance = this.isSameDay(this.state.lastUpdated)
        && Number.isFinite(this.state.startOfDayBalance)
        && this.state.startOfDayBalance > 0
        ? this.state.startOfDayBalance
        : 0;

      this.state = {
        dailyPnl: this.toFiniteNumber(daily?.daily_pnl),
        dailyLossCount: Math.max(0, Math.trunc(this.toFiniteNumber(daily?.daily_loss_count))),
        openPositions: await this.countOpenPositions(),
        lastLossTime: Math.max(0, this.toFiniteNumber(daily?.last_loss_time)),
        lastUpdated: Date.now(),
        startOfDayBalance: preservedStartOfDayBalance,
      };
      await this.saveState();
    } catch (err) {
      if (config.trading.mode === 'live') {
        throw err;
      }
      log.error({ err }, 'Failed to rebuild risk state; assuming maximum open positions outside live mode');
      this.state = {
        dailyPnl: 0,
        dailyLossCount: 0,
        openPositions: config.risk.maxOpenPositions,
        lastLossTime: Date.now(),
        lastUpdated: Date.now(),
        startOfDayBalance: 0,
      };
    }
  }

  private async saveState(): Promise<void> {
    this.state.lastUpdated = Date.now();
    try {
      await redis.setJson(CacheKeys.riskState(), this.state, 86400);
    } catch (err) {
      if (config.trading.mode === 'live') {
        log.error({ err }, 'Failed to persist LIVE risk state; failing closed');
        throw new Error('Failed to persist live risk state; trading is disabled');
      }
      log.warn({ err }, 'Failed to persist risk state');
    }
  }

  private isSameDay(timestamp: number): boolean {
    const today = new Date();
    const stored = new Date(timestamp);
    return today.getUTCFullYear() === stored.getUTCFullYear()
      && today.getUTCMonth() === stored.getUTCMonth()
      && today.getUTCDate() === stored.getUTCDate();
  }

  private isValidState(value: RiskState): boolean {
    return Number.isFinite(value.dailyPnl)
      && Number.isFinite(value.dailyLossCount)
      && Number.isFinite(value.openPositions)
      && value.openPositions >= 0
      && Number.isFinite(value.lastLossTime)
      && Number.isFinite(value.lastUpdated);
  }

  private async countOpenPositions(): Promise<number> {
    try {
      const rows = await db.query<{ count: string }>(
        `SELECT COUNT(*) as count FROM positions WHERE status='OPEN' AND mode=$1`,
        [config.trading.mode],
      );
      return parseInt(rows[0]?.count ?? '0', 10);
    } catch (err) {
      log.error({ err }, 'Failed to count open positions; assuming max positions reached');
      if (config.trading.mode === 'live') throw err;
      return config.risk.maxOpenPositions;
    }
  }

  private async logRiskEvent(type: string, pnl: number): Promise<void> {
    try {
      await db.query(
        `INSERT INTO risk_events (event_type, severity, description, metadata) VALUES ($1,$2,$3,$4)`,
        [
          type,
          pnl < -100 ? 'high' : 'medium',
          `Position closed with PnL: $${pnl.toFixed(2)}`,
          JSON.stringify({ pnl, dailyPnl: this.state.dailyPnl }),
        ],
      );
    } catch (err) {
      log.warn({ err }, 'Failed to log risk event');
    }
  }

  private toFiniteNumber(value: string | number | null | undefined): number {
    const parsed = typeof value === 'number' ? value : Number(value ?? 0);
    return Number.isFinite(parsed) ? parsed : 0;
  }

  private errorMessage(error: unknown): string {
    return error instanceof Error ? error.message : 'Risk state unavailable; refusing trade';
  }
}

export const riskManager = new RiskManager();

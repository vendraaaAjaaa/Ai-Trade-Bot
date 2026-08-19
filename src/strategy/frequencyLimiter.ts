import type { StrategyMode, FrequencyState, LossStreakState, SystemStatus } from '../utils/types2';
import { redis } from '../redis/client';
import { createLogger } from '../utils/logger';
import { strategyManager } from './strategyModes';

const log = createLogger('frequency');
const LEGACY_FREQ_KEY = 'frequency:state';
const STREAK_KEY = 'streak:state';
const STATUS_KEY = 'system:status';
const LAST_TRADE_KEY = 'frequency:last_trade';

const LOSS_STREAK_THRESHOLD = 3;
const COOLDOWN_HOURS = 1.5;

export class FrequencyLimiter {

  async canTrade(mode: StrategyMode): Promise<{ allowed: boolean; reason: string }> {
    const [freq, streak, status] = await Promise.all([
      this.getFrequencyState(mode),
      this.getLossStreakState(),
      this.getSystemStatus(),
    ]);

    if (status === 'disabled') {
      return { allowed: false, reason: 'System is disabled' };
    }

    if (status === 'cooldown' || streak.inCooldown) {
      const remaining = Math.ceil((streak.cooldownUntil - Date.now()) / 60000);
      if (Date.now() < streak.cooldownUntil) {
        return { allowed: false, reason: `Loss streak cooldown — ${remaining}min remaining. Reason: ${streak.cooldownReason}` };
      }
      await this.exitCooldown();
    }

    if (status === 'observation') {
      return { allowed: false, reason: 'System in observation mode — reassessing market conditions' };
    }

    if (freq.isLimited) {
      return { allowed: false, reason: `Daily trade limit reached: ${freq.tradesToday}/${freq.maxTradesDay} for ${mode} mode` };
    }

    const tradesPct = freq.tradesToday / freq.maxTradesDay;
    if (tradesPct >= 0.8 && mode !== 'aggressive') {
      return { allowed: false, reason: `Near daily limit (${freq.tradesToday}/${freq.maxTradesDay}) — being extra selective` };
    }

    return { allowed: true, reason: `${freq.remainingToday} trades remaining today` };
  }

  /** Atomically records an executed trade for the current UTC day. */
  async recordTrade(): Promise<void> {
    const key = this.dailyTradeCountKey();
    const count = await redis.incr(key);
    // Two-day TTL is long enough to survive timezone/day-boundary transitions while
    // the date in the key guarantees a new UTC day starts at zero.
    if (count === 1) await redis.expire(key, 2 * 86400);
    await redis.set(LAST_TRADE_KEY, Date.now().toString(), 2 * 86400);
  }

  async recordLoss(): Promise<void> {
    const state = await this.loadStreakState();
    state.consecutiveLosses++;
    state.lastLossTime = Date.now();

    if (state.consecutiveLosses >= LOSS_STREAK_THRESHOLD) {
      state.inCooldown = true;
      state.cooldownUntil = Date.now() + COOLDOWN_HOURS * 60 * 60 * 1000;
      state.cooldownReason = `${state.consecutiveLosses} consecutive losses — enforcing cooldown`;
      state.observationMode = true;
      await this.setSystemStatus('cooldown');

      log.warn({
        consecutiveLosses: state.consecutiveLosses,
        cooldownUntil: new Date(state.cooldownUntil).toISOString(),
      }, 'LOSS STREAK: Entering cooldown mode');
    }

    await redis.setJson(STREAK_KEY, state, 86400);
  }

  async recordWin(): Promise<void> {
    const state = await this.loadStreakState();
    state.consecutiveLosses = 0;
    await redis.setJson(STREAK_KEY, state, 86400);
  }

  async getFrequencyState(mode: StrategyMode): Promise<FrequencyState> {
    const state = await this.loadFrequencyState();
    const maxTradesDay = strategyManager.getConfigFor(mode).maxTradesPerDay;
    const isLimited = state.tradesToday >= maxTradesDay;
    return {
      ...state,
      maxTradesDay,
      isLimited,
      remainingToday: Math.max(0, maxTradesDay - state.tradesToday),
    };
  }

  async getLossStreakState(): Promise<LossStreakState> {
    return this.loadStreakState();
  }

  async getSystemStatus(): Promise<SystemStatus> {
    const status = await redis.get(STATUS_KEY);
    return (status as SystemStatus) ?? 'trading';
  }

  async setSystemStatus(status: SystemStatus): Promise<void> {
    await redis.set(STATUS_KEY, status, 86400);
    log.info({ status }, 'System status changed');
  }

  async exitCooldown(): Promise<void> {
    const state = await this.loadStreakState();
    state.inCooldown = false;
    state.observationMode = false;
    state.cooldownReason = '';
    await redis.setJson(STREAK_KEY, state, 86400);
    await this.setSystemStatus('trading');
    log.info('Cooldown lifted — resuming trading');
  }

  private async loadFrequencyState(): Promise<Omit<FrequencyState, 'maxTradesDay' | 'isLimited' | 'remainingToday'>> {
    const [rawCount, rawLastTrade] = await Promise.all([
      redis.get(this.dailyTradeCountKey()),
      redis.get(LAST_TRADE_KEY),
    ]);

    if (rawCount !== null) {
      const tradesToday = Math.max(0, parseInt(rawCount, 10) || 0);
      const lastTradeTime = Math.max(0, Number(rawLastTrade) || 0);
      return { tradesToday, lastTradeTime, minIntervalMinutes: 5 };
    }

    // One-time compatibility migration from the old JSON counter.
    const legacy = await redis.getJson<FrequencyState>(LEGACY_FREQ_KEY);
    if (legacy && this.isToday(legacy.lastTradeTime || 0) && legacy.tradesToday > 0) {
      const key = this.dailyTradeCountKey();
      await redis.set(key, Math.trunc(legacy.tradesToday).toString(), 2 * 86400);
      await redis.set(LAST_TRADE_KEY, legacy.lastTradeTime.toString(), 2 * 86400);
      return { tradesToday: legacy.tradesToday, lastTradeTime: legacy.lastTradeTime, minIntervalMinutes: 5 };
    }

    return { tradesToday: 0, lastTradeTime: 0, minIntervalMinutes: 5 };
  }

  private async loadStreakState(): Promise<LossStreakState> {
    const saved = await redis.getJson<LossStreakState>(STREAK_KEY);
    return saved ?? {
      consecutiveLosses: 0, inCooldown: false, cooldownUntil: 0,
      cooldownReason: '', observationMode: false, lastLossTime: 0,
    };
  }

  private dailyTradeCountKey(now = new Date()): string {
    const day = `${now.getUTCFullYear()}-${String(now.getUTCMonth() + 1).padStart(2, '0')}-${String(now.getUTCDate()).padStart(2, '0')}`;
    return `frequency:trades:${day}`;
  }

  private isToday(timestamp: number): boolean {
    const stored = new Date(timestamp);
    const now = new Date();
    return stored.getUTCFullYear() === now.getUTCFullYear()
      && stored.getUTCMonth() === now.getUTCMonth()
      && stored.getUTCDate() === now.getUTCDate();
  }
}

export const frequencyLimiter = new FrequencyLimiter();

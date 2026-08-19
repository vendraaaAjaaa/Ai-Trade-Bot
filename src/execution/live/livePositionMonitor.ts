import { EventEmitter } from 'events';
import { config } from '../../config';
import { db } from '../../database/connection';
import { riskManager } from '../../risk/riskManager';
import { frequencyLimiter } from '../../strategy/frequencyLimiter';
import { createLogger } from '../../utils/logger';
import type { Position, TradingPair, TradeDirection } from '../../utils/types';
import { liveCircuitBreaker } from './liveCircuitBreaker';
import { liveExecutor, type BinancePositionRisk, type BinanceUserTrade } from './liveExecutor';

const log = createLogger('live-position-monitor');

interface LivePositionRow {
  id: string;
  pair: TradingPair;
  direction: TradeDirection;
  entry_price: string | number;
  current_price: string | number;
  quantity: string | number;
  leverage: number;
  margin: string | number;
  unrealized_pnl: string | number;
  realized_pnl: string | number;
  stop_loss: string | number;
  take_profit: string | number;
  liquidation_price: string | number;
  roe: string | number;
  status: 'OPEN' | 'CLOSED' | 'LIQUIDATED';
  opened_at: string | number;
  closed_at?: string | number | null;
  signal_id: string;
  fees: string | number;
  exchange_entry_order_id?: string | null;
  entry_client_order_id?: string | null;
  sl_order_id?: string | null;
  sl_client_order_id?: string | null;
  tp_order_id?: string | null;
  tp_client_order_id?: string | null;
}

export type LiveCloseReason = 'SL_HIT' | 'TP_HIT' | 'EXTERNAL_CLOSE' | 'EXCHANGE_FLAT_ON_STARTUP';

export class LivePositionMonitor extends EventEmitter {
  private timer: NodeJS.Timeout | null = null;
  private polling = false;
  private readonly intervalMs: number;

  constructor(intervalMs = 5000) {
    super();
    this.intervalMs = intervalMs;
  }

  async start(): Promise<void> {
    if (config.trading.mode !== 'live' || this.timer) return;

    await this.reconcileStartup();
    this.timer = setInterval(() => {
      this.poll().catch((err) => log.error({ err }, 'Live position reconciliation poll failed'));
    }, this.intervalMs);
    this.timer.unref?.();
    log.info({ intervalMs: this.intervalMs }, 'Live position reconciliation monitor started');
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  async getOpenPositions(): Promise<Position[]> {
    const rows = await this.getOpenRows();
    return rows.map((row) => this.rowToPosition(row));
  }

  async reconcileStartup(): Promise<void> {
    const rows = await this.getOpenRows();
    const byPair = new Map(rows.map((row) => [row.pair, row]));

    for (const pair of config.trading.pairs as TradingPair[]) {
      const exchange = await liveExecutor.getExchangePosition(pair);
      const amount = this.positionAmount(exchange);
      const dbPosition = byPair.get(pair);

      if (amount !== 0 && !dbPosition) {
        const direction: TradeDirection = amount > 0 ? 'LONG' : 'SHORT';
        await liveCircuitBreaker.trip({
          reason: 'Exchange has an orphan live position not present in database',
          pair,
          direction,
          quantity: Math.abs(amount),
          lastErrorMessage: 'Startup reconciliation detected exchange/DB state divergence',
        });
        log.error({ pair, amount }, 'CRITICAL: Orphan exchange position detected at startup');
        continue;
      }

      if (dbPosition && amount === 0) {
        await this.finalizeClosedPosition(dbPosition, 'EXCHANGE_FLAT_ON_STARTUP');
        continue;
      }

      if (dbPosition && amount !== 0) {
        await this.validateExchangeShape(dbPosition, exchange, amount);
        await this.updateMarkState(dbPosition, exchange);
      }
    }
  }

  async poll(): Promise<void> {
    if (this.polling || config.trading.mode !== 'live') return;
    this.polling = true;
    try {
      const rows = await this.getOpenRows();
      for (const row of rows) {
        await this.reconcilePosition(row);
      }
    } finally {
      this.polling = false;
    }
  }

  private async reconcilePosition(row: LivePositionRow): Promise<void> {
    const [exchange, stopOrder, takeProfitOrder] = await Promise.all([
      liveExecutor.getExchangePosition(row.pair),
      this.safeGetOrder(row.pair, row.sl_order_id ?? undefined, row.sl_client_order_id ?? undefined),
      this.safeGetOrder(row.pair, row.tp_order_id ?? undefined, row.tp_client_order_id ?? undefined),
    ]);

    const stopStatus = this.stringField(stopOrder, 'status');
    const tpStatus = this.stringField(takeProfitOrder, 'status');

    if (stopStatus === 'FILLED') {
      await this.finalizeClosedPosition(row, 'SL_HIT', stopOrder);
      return;
    }
    if (tpStatus === 'FILLED') {
      await this.finalizeClosedPosition(row, 'TP_HIT', takeProfitOrder);
      return;
    }

    const amount = this.positionAmount(exchange);
    if (amount === 0) {
      await this.finalizeClosedPosition(row, 'EXTERNAL_CLOSE');
      return;
    }

    await this.validateExchangeShape(row, exchange, amount);
    await this.updateMarkState(row, exchange);
  }

  private async validateExchangeShape(row: LivePositionRow, exchange: BinancePositionRisk | null, amount: number): Promise<void> {
    const actualDirection: TradeDirection = amount > 0 ? 'LONG' : 'SHORT';
    const expectedQuantity = this.num(row.quantity);
    const quantityDiff = Math.abs(Math.abs(amount) - expectedQuantity);
    const tolerance = Math.max(1e-8, expectedQuantity * 0.001);

    if (actualDirection !== row.direction || quantityDiff > tolerance) {
      await liveCircuitBreaker.trip({
        reason: 'Live exchange position diverged from persisted bot position',
        pair: row.pair,
        direction: row.direction,
        quantity: expectedQuantity,
        exchangeOrderId: row.exchange_entry_order_id ?? undefined,
        lastErrorMessage: `Exchange amount=${amount}, DB direction=${row.direction}, DB quantity=${expectedQuantity}`,
      });
      log.error({ pair: row.pair, amount, expectedQuantity, exchange }, 'CRITICAL: Live position shape divergence detected');
    }
  }

  private async updateMarkState(row: LivePositionRow, exchange: BinancePositionRisk | null): Promise<void> {
    if (!exchange) return;
    const currentPrice = this.num(exchange.markPrice, this.num(row.current_price));
    const unrealizedPnl = this.num(exchange.unRealizedProfit ?? exchange.unrealizedProfit, 0);
    const liquidationPrice = this.num(exchange.liquidationPrice, this.num(row.liquidation_price));
    const margin = this.num(row.margin);
    const roe = margin > 0 ? (unrealizedPnl / margin) * 100 : 0;

    await db.query(
      `UPDATE positions
       SET current_price=$1, unrealized_pnl=$2, liquidation_price=$3, roe=$4, updated_at=NOW()
       WHERE id=$5 AND mode='live' AND status='OPEN'`,
      [currentPrice, unrealizedPnl, liquidationPrice, roe, row.id],
    );
  }

  private async finalizeClosedPosition(row: LivePositionRow, reason: LiveCloseReason, exitOrder?: Record<string, unknown> | null): Promise<void> {
    const exitPrice = await this.determineExitPrice(row, exitOrder);
    const pnl = await this.determineRealizedPnl(row, exitOrder, exitPrice);
    const closedAt = Date.now();

    // Atomic state transition prevents duplicate poll cycles from accounting PnL twice.
    const updated = await db.query<{ id: string }>(
      `UPDATE positions
       SET current_price=$1, unrealized_pnl=0, realized_pnl=$2, status='CLOSED',
           closed_at=$3, close_reason=$4, updated_at=NOW()
       WHERE id=$5 AND mode='live' AND status='OPEN'
       RETURNING id`,
      [exitPrice, pnl, closedAt, reason, row.id],
    );
    if (updated.length === 0) return;

    try {
      await liveExecutor.cancelAllOpenOrders(row.pair);
    } catch (err) {
      log.warn({ err, pair: row.pair }, 'Failed to cancel sibling protective orders after live close');
    }

    try {
      await riskManager.onPositionClosed(pnl);
      if (pnl < 0) await frequencyLimiter.recordLoss();
      else await frequencyLimiter.recordWin();
    } catch (err) {
      await liveCircuitBreaker.trip({
        reason: 'Closed live position could not update risk/frequency state',
        pair: row.pair,
        direction: row.direction,
        quantity: this.num(row.quantity),
        exchangeOrderId: row.exchange_entry_order_id ?? undefined,
        lastErrorMessage: this.errorMessage(err),
      });
      log.error({ err, pair: row.pair, positionId: row.id }, 'CRITICAL: Post-close risk state update failed');
    }

    const position = this.rowToPosition({
      ...row,
      current_price: exitPrice,
      unrealized_pnl: 0,
      realized_pnl: pnl,
      status: 'CLOSED',
      closed_at: closedAt,
    });

    log.info({ id: row.id, pair: row.pair, reason, exitPrice, pnl }, 'Live position reconciled closed');
    this.emit('position_closed', { position, reason });
  }

  private async determineExitPrice(row: LivePositionRow, exitOrder?: Record<string, unknown> | null): Promise<number> {
    const avgPrice = this.num(exitOrder?.['avgPrice']);
    if (avgPrice > 0) return avgPrice;

    try {
      return await liveExecutor.getReferencePrice(row.pair);
    } catch {
      return this.num(row.current_price, this.num(row.entry_price));
    }
  }

  private async determineRealizedPnl(row: LivePositionRow, exitOrder: Record<string, unknown> | null | undefined, exitPrice: number): Promise<number> {
    const entryOrderId = row.exchange_entry_order_id ?? undefined;
    const exitOrderId = this.stringField(exitOrder, 'orderId');

    try {
      const tradeSets: BinanceUserTrade[][] = [];
      if (entryOrderId) tradeSets.push(await liveExecutor.getUserTrades(row.pair, { orderId: entryOrderId }));
      if (exitOrderId && exitOrderId !== entryOrderId) tradeSets.push(await liveExecutor.getUserTrades(row.pair, { orderId: exitOrderId }));

      if (!exitOrderId) {
        // Safe because LiveExecutor enforces one bot-managed live position per symbol.
        tradeSets.push(await liveExecutor.getUserTrades(row.pair, { startTime: this.num(row.opened_at) }));
      }

      const unique = new Map<string, BinanceUserTrade>();
      for (const trades of tradeSets) {
        for (const trade of trades) {
          const key = `${trade.orderId ?? ''}:${trade.time ?? ''}:${trade.price ?? ''}:${trade.qty ?? ''}`;
          unique.set(key, trade);
        }
      }

      if (unique.size > 0) {
        let net = 0;
        let hasRealized = false;
        for (const trade of unique.values()) {
          const realized = this.num(trade.realizedPnl, 0);
          if (Math.abs(realized) > 0) hasRealized = true;
          net += realized;
          if (!trade.commissionAsset || trade.commissionAsset === 'USDT') {
            net -= this.num(trade.commission, 0);
          }
        }
        if (hasRealized) return net;
      }
    } catch (err) {
      log.warn({ err, pair: row.pair, positionId: row.id }, 'Could not derive realized PnL from Binance user trades; using price-based fallback');
    }

    const entry = this.num(row.entry_price);
    const quantity = this.num(row.quantity);
    const gross = row.direction === 'LONG'
      ? (exitPrice - entry) * quantity
      : (entry - exitPrice) * quantity;
    return gross - this.num(row.fees, 0);
  }

  private async safeGetOrder(pair: TradingPair, orderId?: string, clientOrderId?: string): Promise<Record<string, unknown> | null> {
    if (!orderId && !clientOrderId) return null;
    try {
      return await liveExecutor.getOrder(pair, orderId, clientOrderId);
    } catch (err) {
      log.debug({ pair, orderId, clientOrderId, error: this.errorMessage(err) }, 'Protective order query unavailable');
      return null;
    }
  }

  private async getOpenRows(): Promise<LivePositionRow[]> {
    return db.query<LivePositionRow>(
      `SELECT id,pair,direction,entry_price,current_price,quantity,leverage,margin,
              unrealized_pnl,realized_pnl,stop_loss,take_profit,liquidation_price,roe,
              status,opened_at,closed_at,signal_id,fees,exchange_entry_order_id,
              entry_client_order_id,sl_order_id,sl_client_order_id,tp_order_id,tp_client_order_id
       FROM positions WHERE mode='live' AND status='OPEN' ORDER BY opened_at ASC`,
    );
  }

  private rowToPosition(row: LivePositionRow): Position {
    const closedAt = row.closed_at == null ? undefined : this.num(row.closed_at);
    return {
      id: row.id,
      pair: row.pair,
      direction: row.direction,
      entryPrice: this.num(row.entry_price),
      currentPrice: this.num(row.current_price),
      quantity: this.num(row.quantity),
      leverage: row.leverage,
      margin: this.num(row.margin),
      unrealizedPnl: this.num(row.unrealized_pnl),
      realizedPnl: this.num(row.realized_pnl),
      stopLoss: this.num(row.stop_loss),
      takeProfit: this.num(row.take_profit),
      liquidationPrice: this.num(row.liquidation_price),
      roe: this.num(row.roe),
      status: row.status,
      openedAt: this.num(row.opened_at),
      ...(closedAt !== undefined ? { closedAt } : {}),
      mode: 'live',
      signalId: row.signal_id,
      fees: this.num(row.fees),
    };
  }

  private positionAmount(exchange: BinancePositionRisk | null): number {
    return exchange ? this.num(exchange.positionAmt) : 0;
  }

  private stringField(value: Record<string, unknown> | null | undefined, key: string): string | undefined {
    const raw = value?.[key];
    if (typeof raw === 'string') return raw;
    if (typeof raw === 'number') return raw.toString();
    return undefined;
  }

  private num(value: unknown, fallback = 0): number {
    const parsed = typeof value === 'number' ? value : Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  }

  private errorMessage(error: unknown): string {
    return error instanceof Error ? error.message : 'Unknown live reconciliation error';
  }
}

export const livePositionMonitor = new LivePositionMonitor();

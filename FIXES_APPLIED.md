# Safety & Reliability Fixes Applied

This file summarizes the hardening performed on the uploaded repository. It is not a claim that the bot is production-ready or profitable. Run dry-run and Binance testnet validation before considering any real-funds use.

## Critical live-execution fixes

1. **Live position lifecycle + startup reconciliation**
   - Added `src/execution/live/livePositionMonitor.ts`.
   - Persists entry/SL/TP exchange order IDs and client order IDs.
   - Reconciles DB positions against Binance at startup and every 5 seconds.
   - Detects SL/TP fills and external/flat closes, closes the durable row once, updates realized PnL/risk/loss streak, and cancels sibling orders.
   - Trips the live breaker on orphan or direction/quantity-divergent exchange state.

2. **Idempotent/ambiguous order handling**
   - Entry/protective/close orders now have traceable client order IDs.
   - A failed/timeout entry is queried by client order ID instead of blindly retried.
   - Unresolved execution state returns `EXECUTION_STATE_UNKNOWN` and trips the circuit breaker.

3. **Binance request timing + account-mode guard**
   - Added server-time offset synchronization and explicit `recvWindow`.
   - Live startup rejects Binance Futures Hedge Mode; current execution semantics require One-way Mode.

4. **Per-symbol distributed execution lock**
   - Added tokenized Redis `SET NX EX` execution locks with compare-and-delete release.
   - Prevents two simultaneous signals for the same pair from both passing the DB precheck and opening duplicate exposure.

5. **Atomic global position-cap reservation**
   - Added an atomic bounded Redis counter for in-flight entry reservations.
   - Capacity = configured max open positions minus durable open positions.
   - Reservation release failure trips the breaker.

6. **Live persistence failures are no longer ignored**
   - Failure to persist a protected live position trips the breaker and reports state degradation.
   - Live signal DB persistence is fail-closed before execution is emitted, avoiding a known FK/persistence failure chain.

## Risk/state durability fixes

7. **Redis fail-closed in live mode**
   - Live startup refuses to continue when Redis is unhealthy.
   - Missing/expired risk cache reconstructs daily realized state/open-position count from PostgreSQL instead of resetting to zero.

8. **Dual-durable circuit breaker**
   - Breaker state is stored in PostgreSQL and Redis.
   - Any active durable/local copy wins.
   - Reset only succeeds if both durable stores can be updated.

9. **Redis eviction safety**
   - Docker Redis changed from `allkeys-lru` to `noeviction` and AOF persistence is enabled, so safety keys are not intentionally evicted under memory pressure.

10. **Concurrent close/open risk accounting**
    - Open-position count is rebuilt from the DB after opens.
    - Daily realized PnL/loss count/open positions are rebuilt from durable rows after closes, avoiding simple read-modify-write lost updates.

11. **Conservative shipped defaults**
    - Risk-at-stop per trade: `1%` default.
    - Daily realized-loss limit: `3%` default.
    - Default leverage: `3x`; default max leverage: `10x`.
    - Active strategy mode can impose a lower leverage cap.

## Signal/frequency fixes

12. **Live executed trades now increment frequency state**
    - Previously live execution could omit `frequencyLimiter.recordTrade()`.

13. **Frequency max uses strategy configuration**
    - Removed inconsistent hard-coded per-mode limits.
    - Atomic per-UTC-day trade counter added.

14. **Closed-candle deduplication**
    - REST polling and WebSocket delivery of the same candle no longer append duplicate OHLCV data or evaluate twice.
    - Out-of-order closed candles are ignored.
    - Initial/evaluation buffers exclude still-open candles.

## Dashboard/security fixes

15. **Socket.IO authentication**
    - Socket.IO no longer relies on CORS as access control.
    - Next.js server mints a short-lived HMAC socket token; the browser does not receive the long-lived dashboard bearer token.

16. **Live dashboard uses live state**
    - `/api/positions` uses reconciled live positions in live mode.
    - `/api/wallet` uses Binance account state in live mode.
    - Manual dashboard close explicitly returns `409` in live mode rather than operating on the dry-run executor.

17. **Telegram live status/report correctness**
    - Live `/status` and daily report use live wallet/risk/position data instead of dry-run wallet state.
    - Added a generic critical state-degradation operator alert.

## Replay realism fixes

18. **Removed same-candle entry look-ahead**
    - Signals are entered on the next candle open.

19. **Execution costs + conservative OHLC ambiguity**
    - Configured entry/exit adverse slippage and fees are included.
    - If the same OHLC candle touches both SL and TP, replay assumes SL first.

20. **Replay claims corrected**
    - UI/README now state replay is a confluence-engine replay, not the full live AI/regime/session/consensus pipeline.

## Validation performed in this environment

- Parsed/transpiled every implementation `.ts`/`.tsx` file with the globally available TypeScript compiler to catch syntax/transpile errors.
- Ran static safety assertions for the new live monitor, client-order IDs, time sync, One-way guard, execution-state breaker, atomic reservations/locks, dual-durable breaker, Socket.IO auth, live dashboard source, Redis no-eviction policy, replay next-open entry, and live frequency accounting.
- Inspected the diff against the uploaded original repository.

### Full Jest/build limitation

The uploaded ZIP did not contain `node_modules`, and this sandbox could not resolve `registry.npmjs.org`, so `npm ci`, the repository Jest suite, and a dependency-complete `tsc` build could not be executed here. Run these on a machine with npm registry access before deployment:

```bash
npm ci
npm run build
npm test -- --runInBand
npm run lint

cd dashboard
npm ci
npm run build
```

## Remaining known limitations

- Live lifecycle monitoring is currently **REST polling every 5 seconds**, not Binance User Data Stream. An authenticated user-data stream with REST reconciliation fallback is still recommended.
- Replay does not model the complete live AI pipeline, funding, partial fills, order-book impact, or real network/exchange latency.
- The dashboard has API/socket protection but is not a full end-user identity system; keep it private or behind an authenticated reverse proxy.
- Daily loss state is reconstructed from realized PnL/wallet state, not a full intraday equity high-watermark engine.
- No strategy/model can guarantee profitability. Operational safety improvements do not establish positive expectancy.

## XAUUSDT / Gold support addendum

- Added `XAUUSDT` to the backend TradingPair type/schema, default pair configuration, dashboard pair lists, replay/signal proxy validation, and dry-run restore validation.
- Added pair metadata so AI prompts identify XAU as **Gold / TradFi**, not cryptocurrency.
- Added a conservative pair-level `10x` leverage ceiling for XAUUSDT; the normal global and strategy caps can still reduce leverage further.
- Added startup `exchangeInfo` validation for all configured symbols. Missing, non-`TRADING`, non-perpetual, or non-USDT symbols fail closed before market streaming/execution starts.
- Binance symbol filters (tick size, quantity step, min notional) remain dynamically sourced from `exchangeInfo`, so XAU order formatting is not hard-coded.
- Added unit coverage for XAU configuration/type metadata. Full Jest/build still requires dependencies as described above.


## Telegram valid-only + persisted rejected signals

- Automatic Telegram no-trade/rejected-signal alerts were removed.
- Telegram signal alerts are now sent only after the signal survives the execution/risk path and an actual position object exists.
- `/signals` now reads a separate executable-signal cache, so manually requesting signals cannot surface a strategy-approved signal that execution later rejected.
- Rejected/no-trade decisions are persisted in PostgreSQL (`signal_rejections`) and exposed at `GET /api/signals/rejected`.
- Dashboard reloads the latest rejected decisions from PostgreSQL and still receives them in real time over Socket.IO.
- Rejection categories now distinguish confidence, RR, risk, and execution failures.
- Fixed route ordering so `/api/signals/history` and `/api/signals/rejected` cannot be mistaken for `/:pair`.

See `DEPLOY_FREE_24X7.md` for a zero-cost Oracle Cloud deployment path and its limitations.


## AI Validation Gate hardening (2026-08-19)

- Codex/Gemini reasoning is now an actual pre-consensus trade gate instead of metadata-only analysis.
- Codex-only operation is supported with dynamic weights: deterministic 65% + real Codex 35%.
- When both real CLIs respond: deterministic 55% + Codex 25% + Gemini 20%.
- If neither real CLI responds, deterministic rules remain usable in dry-run/replay; live mode fails closed by default (`AI_REQUIRE_REAL_CLI_LIVE=true`).
- Deterministic CLI fallbacks are not double-counted as independent AI votes.
- AI cache is now keyed by signal ID (`v3`) rather than only pair+direction, preventing a verdict from one setup being reused for a different setup.
- Codex invocation uses non-interactive `codex exec`; Gemini uses non-interactive `gemini -p`.
- AI rejections are persisted as category `ai` and remain web/dashboard-only; rejected setups are not sent to Telegram.
- Profit is not guaranteed. These gates are designed to reduce avoidable false positives and improve testability; thresholds must be validated out-of-sample before real funds.

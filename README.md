# AI Agentic Trading Automation Platform v2

This repository is an experimental AI trading framework and dry-run-first trading research bot for Binance USD-M Futures market analysis. It is testnet-first, uses deterministic execution safeguards, and includes live-trading guardrails, but it should not be treated as production-ready financial infrastructure.

Leveraged futures trading is high risk. Never start with real funds. Use dry-run and Binance testnet first, protect your exchange keys, and assume you are responsible for all losses and operational mistakes.


## Supported Markets

Default configured symbols:

- `BTCUSDT` — Bitcoin USDⓈ-M perpetual
- `ETHUSDT` — Ethereum USDⓈ-M perpetual
- `SOLUSDT` — Solana USDⓈ-M perpetual
- `XAUUSDT` — Gold USDⓈ-M perpetual (TradFi derivative, USDT-settled)

`XAUUSDT` is treated as a TradFi instrument rather than a cryptocurrency in AI prompts. The application applies a conservative **10x pair-level leverage cap** to Gold even if the global leverage setting is higher. At startup, every configured symbol is validated against the selected Binance Futures `exchangeInfo`; if a symbol is unavailable or not in `TRADING` state for that environment, startup fails closed instead of silently polling/trading an invalid market.

Product availability can vary by region and non-production environment. If your Binance testnet does not expose `XAUUSDT`, remove it from `TRADING_PAIRS` for testnet and validate Gold separately in an environment where Binance exposes the contract.

## Core Principles

- AI is used for reasoning, validation, confidence scoring, and anomaly detection.
- Execution remains deterministic, auditable, and rule-based.
- Every signal must pass the full AND-chain; any failed gate means no trade.
- Live trading requires explicit configuration and real-funds confirmation.

## Signal Pipeline

1. Frequency and cooldown check
2. Candle buffer validation
3. Market regime analysis
4. Session analysis
5. Market quality score
6. Regime and session hard gates
7. Quality gate
8. Confluence signal generation
9. Confidence gate
10. Multi-timeframe analysis
11. Patience engine evaluation
12. AI multi-agent validation
13. Consensus voting with vetoes
14. Consensus score gate
15. Risk-reward gate

Approved signals then pass through the risk manager before dry-run or live execution.

## Strategy Modes

| Mode | Trades/Day | Min Confidence | Min RR | Notes |
|------|------------|----------------|--------|-------|
| `scalping` | 5 | 72% | 1.5 | Momentum, London/NY sessions |
| `swing` | 5 | 75% | 2.0 | Trend following, institutional focus |
| `investing` | 1 | 70% | 2.5 | Longer-horizon research mode |
| `safe` | 1 | 90% | 2.5 | Most conservative mode |
| `aggressive` | 8 | 60% | 1.2 | Experimental, higher risk |

## Quick Start

```bash
cp .env.example .env
# Edit .env and set a strong server-only DASHBOARD_API_TOKEN before using the dashboard.

docker compose --profile dryrun up -d

# Manual backend
npm install
npm run dev

# Manual dashboard
cd dashboard
npm install
npm run dev
```

Backend health check:

```bash
curl http://localhost:3001/health
```

## Environment Validation

Configuration is validated at startup with Zod. Important defaults:

- `TRADING_MODE` defaults to `dryrun`.
- `BINANCE_TESTNET` defaults to `true`.
- Empty Binance keys are allowed only outside live mode.
- Live mode rejects empty or placeholder Binance credentials.
- Real-funds live mode requires:

```bash
TRADING_MODE=live
BINANCE_TESTNET=false
LIVE_TRADING_CONFIRMATION=I_UNDERSTAND_THIS_USES_REAL_FUNDS
```

Production or live mode also requires a non-placeholder `DASHBOARD_API_TOKEN` and explicit `CORS_ORIGINS`.

Dashboard proxy configuration:

- `BACKEND_API_URL` is read only by the Next.js server-side proxy. In Docker it should usually be `http://backend:3001`.
- `DASHBOARD_API_TOKEN` is server-only. It is shared by the backend API and the dashboard proxy, and must not use a `NEXT_PUBLIC_` prefix.
- `NEXT_PUBLIC_API_URL` is optional and browser-visible. It is only for Socket.IO/browser connectivity and must never contain secrets.
- Socket.IO uses a short-lived HMAC token minted by the Next.js server; the long-lived dashboard bearer token stays server-side. This is transport/API protection, not a multi-user login system.
- `DRYRUN_RESTORE_OPEN_POSITIONS=true` restores open dry-run positions from the database after restart.
- `DRYRUN_STRICT_RESTORE=false` skips invalid restored rows; set it to `true` to fail startup on any invalid restore row.

## Safety Checklist Before Live Mode

- Dry-run results have been reviewed over a meaningful sample.
- Binance testnet has been run with the same strategy mode and risk settings.
- `BINANCE_TESTNET=true` is used until you intentionally switch to real funds.
- API keys are futures keys with the minimum permissions required.
- `DASHBOARD_API_TOKEN` is strong, server-only, and not exposed through any `NEXT_PUBLIC_*` variable.
- `CORS_ORIGINS` contains only trusted dashboard origins.
- `MAX_DAILY_LOSS_PERCENT`, `MAX_OPEN_POSITIONS`, `MAX_POSITION_SIZE_PERCENT`, `MAX_POSITION_NOTIONAL_PERCENT`, and leverage limits are reviewed.
- The Binance Futures account is in **One-way Mode**. Live startup rejects Hedge Mode because this executor uses `positionSide=BOTH`/reduce-only semantics.
- Redis is healthy and configured for non-evicting safety state; the supplied Compose file uses AOF plus `noeviction`.
- Startup exchange↔database reconciliation is clean: there are no orphan or shape-divergent live positions.
- The live circuit breaker is clear, and any prior state-degradation/emergency-close failure has been manually inspected on Binance.
- You understand that stop-loss, take-profit, exchange outages, liquidation, slippage, and API failures can still lose money.

## Security Notes

- Backend `/api/*` endpoints require `Authorization: Bearer <DASHBOARD_API_TOKEN>`.
- Browser dashboard code calls relative `/api/backend/*` routes. The Next.js server proxy injects the bearer token server-side.
- The browser never receives `DASHBOARD_API_TOKEN` or any backend bearer token.
- The dashboard proxy has an allowlist of backend paths and does not forward arbitrary URLs.
- The health endpoint remains unauthenticated for container health checks.
- CORS is allowlist-based via `CORS_ORIGINS`; wildcard CORS is not used.
- Dashboard/API endpoints include security headers and in-memory rate limiting.
- Socket.IO connections require a short-lived server-minted token; CORS alone is not treated as authentication.
- Do not expose the backend or dashboard directly to the public internet. The dashboard has no end-user identity/login layer and should sit behind trusted network access or an authenticated reverse proxy.
- Do not commit `.env`, API keys, Telegram tokens, database passwords, or dashboard tokens.

## Risk Configuration

The shipped values are conservative **starting defaults**, not a profitability or safety guarantee:

- `MAX_POSITION_SIZE_PERCENT=1` is the maximum wallet-balance amount risked at the stop for a trade. It is based on entry-to-stop distance; despite the legacy variable name, it is a risk-at-stop percentage, not a notional percentage.
- `MAX_POSITION_NOTIONAL_PERCENT=10` caps gross position notional as a percentage of wallet balance.
- `MAX_DAILY_LOSS_PERCENT=3` caps realized daily loss relative to the reconstructed UTC start-of-day wallet balance.
- `DEFAULT_LEVERAGE=3` and `MAX_LEVERAGE=10` are defaults/caps; the active strategy mode can impose an even lower leverage limit, and the hard application cap remains 20.
- Live open-position capacity uses an atomic Redis reservation in addition to the durable open-position count, preventing concurrent signals from all consuming the same slot.
- Missing live Redis/DB risk state fails closed. Missing daily Redis state is reconstructed from durable position rows rather than silently resetting daily PnL to zero.
- Risk checks fail closed when balances, stop distance, leverage, caps, reservations, or signal numeric fields are invalid.


## Live Circuit Breaker

If live protective order placement fails, the executor attempts an immediate reduce-only emergency close. If that emergency close also fails, the result is `EMERGENCY_CLOSE_FAILED`, live trading is disabled by a persistent circuit breaker, and an urgent Telegram/operator alert is attempted.

The breaker is written to **both PostgreSQL and Redis**. Any active durable/local copy wins, so a partial write or partial reset cannot silently re-enable entries after restart. A manual reset succeeds only when both stores can be updated.

State-integrity failures after a protected entry (for example, position persistence, risk-state, frequency-state, or reservation-release failure) also trip the breaker. The alert states that manual exchange/account inspection is required and includes the relevant trade context when available. Alert delivery failures are logged but do not clear the breaker.

Read circuit breaker state:

```bash
curl -H "Authorization: Bearer $DASHBOARD_API_TOKEN" \
  http://localhost:3001/api/live/circuit-breaker
```

Reset only after manual exchange inspection:

```bash
curl -X POST -H "Authorization: Bearer $DASHBOARD_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"reason":"operator inspected Binance account and confirmed exposure is flat"}' \
  http://localhost:3001/api/live/circuit-breaker/reset
```

## Live Execution Reconciliation

Live execution now treats exchange state as something that must be reconciled, not inferred from a successful HTTP response:

- Every entry, stop, take-profit, emergency-close, and manual-close order uses a deterministic/traceable client order ID where applicable.
- An ambiguous entry request is queried by client order ID instead of being blindly retried. If execution still cannot be determined, the circuit breaker trips.
- Signed requests use a Binance server-time offset and an explicit `recvWindow`; time is synchronized at startup and periodically refreshed.
- The account must be in Binance Futures One-way Mode.
- Entry/SL/TP order identifiers are stored with the position row.
- Startup reconciliation compares configured Binance symbols against durable live position rows. Orphan exchange exposure or direction/quantity divergence trips the breaker.
- A live monitor polls exchange position/protective-order state every 5 seconds, closes durable rows when SL/TP/external closure is detected, recalculates realized PnL where possible, and updates risk/loss-streak state.
- Only one bot-managed live position per symbol is allowed so reconciliation remains deterministic.

The current monitor is deliberately **REST polling**, not a Binance User Data Stream implementation. This closes the prior lifecycle gap, but an event-driven user-data stream with REST reconciliation as a fallback would still be a worthwhile future improvement.

## Dry-Run Restore

Dry-run startup loads the persisted wallet and, by default, reconstructs open dry-run positions from DB rows where `mode='dryrun'` and `status='OPEN'`. Rows with invalid pair, direction, quantity, entry price, leverage, or timestamp are skipped unless `DRYRUN_STRICT_RESTORE=true`.

If the DB restore fails while the wallet has reserved margin, dry-run initialization fails closed because the process cannot safely know which positions are open. If no margin is reserved, dry-run can continue with an empty open-position set.

## Docker Profiles

Use compose profiles for the intended runtime:

```bash
docker compose --profile dryrun up -d
docker compose --profile testnet up -d
docker compose --profile production up -d
```

Postgres and Redis are not published to host ports by default. For local database inspection, use `docker compose exec postgres ...` or add a local-only override file that publishes ports on your machine.

## API Endpoints

Selected dashboard endpoints:

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | Unauthenticated health check |
| `/api/config` | GET | Runtime mode/config summary |
| `/api/signals` | GET | Latest signals |
| `/api/positions` | GET | Open positions from the active runtime mode (live = reconciled DB state, dry-run = simulator state) |
| `/api/positions/:id/close` | POST | Authenticated manual dry-run close; returns `409` in live mode |
| `/api/wallet` | GET | Active-mode wallet snapshot (live = Binance account, dry-run = simulator) |
| `/api/live/circuit-breaker` | GET | Authenticated live circuit breaker status |
| `/api/live/circuit-breaker/reset` | POST | Authenticated manual circuit breaker reset with reason |
| `/api/strategy/mode` | GET/POST | Get or set strategy mode |
| `/api/frequency/reset-cooldown` | POST | Authenticated cooldown reset |
| `/api/replay/start` | POST | Authenticated replay start |
| `/api/replay/stop` | POST | Authenticated replay stop |

All backend `/api/*` requests require the bearer token. Dashboard browser code should call `/api/backend/*`; the Next.js server proxy forwards only allowlisted routes and adds the token server-side. Socket.IO uses a separate short-lived HMAC token minted at `/api/socket-token`; the browser never needs the long-lived bearer secret.

## Known Limitations

- The system is not a guarantee of profitability.
- Dry-run fills, fees, liquidation, and slippage are approximations.
- Replay is a deterministic **confluence-engine** replay, not a replay of the full regime/session/patience/multi-agent/consensus live pipeline. It now enters on the next candle open, applies configured fees/adverse slippage, and resolves same-candle SL+TP ambiguity conservatively in favor of SL, but it still does not model funding, partial fills, order-book impact, or real latency.
- Live position lifecycle monitoring currently polls Binance REST every 5 seconds; it does not yet consume the authenticated Binance User Data Stream.
- Exchange connectivity, WebSocket gaps, and REST fallback behavior must be monitored.
- CLI AI agents depend on local Codex/Gemini CLI availability and authentication.
- Dashboard bearer/socket-token protection and the server-side proxy are suitable for trusted/private deployments, not a full multi-user identity system.
- Live-mode protective/emergency-close logic can still fail if Binance rejects orders, connectivity is down, or account state is inconsistent.
- Risk/day-state reconstruction is based on persisted realized PnL and wallet balance; it is not a full intraday equity/high-watermark drawdown engine.

## Development

```bash
npm run build
npm run lint
npm test
```

CI runs install, build, lint, and tests without real Binance, Redis, Postgres, Telegram, Codex, or Gemini credentials.


## AI validation gate (Codex / Gemini)

The AI layer is a **validator**, not a direct order generator. A candidate setup must pass the deterministic market filters, the AI validation gate, deterministic consensus, RR/risk checks, and the executor before it can become a Telegram-valid signal.

Runtime weighting is availability-aware:

- Codex + Gemini real CLI: deterministic `55%`, Codex `25%`, Gemini `20%`.
- Codex only: deterministic `65%`, Codex `35%`.
- Gemini only: deterministic `70%`, Gemini `30%`.
- Neither CLI: deterministic `100%` in dry-run/replay. Real live mode fails closed by default when `AI_REQUIRE_REAL_CLI_LIVE=true`.

A CLI deterministic fallback is deliberately **not** counted as a second independent AI opinion. The dashboard shows the real Codex/Gemini score when that CLI actually responded, or `fallback` otherwise.

Codex is invoked with non-interactive `codex exec`; Gemini uses non-interactive `gemini -p`. AI verdicts are cached per signal ID, not merely per pair/direction.

These controls improve consistency and testability; they do not guarantee profitability. Validate thresholds with dry-run and out-of-sample/replay evidence before using real funds.

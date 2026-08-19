# Free 24/7 Hosting Guide (Oracle Cloud Always Free)

Checked against Oracle Cloud Free Tier documentation in August 2026.

## Why Oracle Cloud for this bot

The bot needs a process that remains alive for Binance WebSocket/REST polling, Telegram polling, PostgreSQL, Redis, and the dashboard. Free PaaS services that scale to zero are therefore a poor fit. Oracle Cloud Always Free Compute is the closest fit for a continuously running zero-cost VM, subject to Oracle capacity, idle-instance reclamation rules, and no free-tier SLA.

A practical starting VM is an Ampere A1 Flex instance with **2 OCPUs and 6 GB RAM**, Ubuntu 24.04, and an Always Free-eligible boot volume. This stays under the current Always Free A1 allowance while leaving enough memory for Node.js, Next.js, PostgreSQL and Redis.

## 1. Provision the VM

Create an Oracle Cloud account, choose the home region carefully, and create an Always Free Ampere A1 VM. Add your SSH public key. In the VCN/security list, expose SSH (22) only to your IP where possible. For a simple first deployment, expose TCP 3000 for the dashboard and TCP 3001 for the authenticated backend/socket endpoint. For a public deployment, use a reverse proxy with TLS instead of leaving those application ports directly exposed.

## 2. Install Docker

On Ubuntu, install Docker Engine and the Docker Compose plugin using Docker's current Ubuntu installation instructions. Confirm:

```bash
docker --version
docker compose version
```

Add your user to the docker group if desired, then reconnect the SSH session.

## 3. Upload or clone the bot

```bash
git clone <your-repository-url> Ai-Trade-Bot
cd Ai-Trade-Bot
cp .env.example .env
```

If you have not pushed the patched version to GitHub yet, upload/extract the patched ZIP instead.

## 4. Configure `.env`

Generate strong secrets:

```bash
openssl rand -hex 32
openssl rand -hex 32
```

At minimum configure:

```env
NODE_ENV=production
TRADING_MODE=dryrun
BINANCE_TESTNET=true

DB_PASSWORD=<strong-random-password>
DASHBOARD_API_TOKEN=<another-strong-random-token>

TELEGRAM_BOT_TOKEN=<telegram-bot-token>
TELEGRAM_CHAT_ID=<your-chat-id>

TRADING_PAIRS=BTCUSDT,ETHUSDT,SOLUSDT,XAUUSDT

# Replace with the VM public IP for the first HTTP-only deployment.
NEXT_PUBLIC_API_URL=http://YOUR_SERVER_IP:3001
CORS_ORIGINS=http://YOUR_SERVER_IP:3000
```

Do **not** start with real-money mode. Keep `TRADING_MODE=dryrun`, then use Binance testnet before considering production.

## 5. Start the stack

```bash
docker compose --profile dryrun up -d --build
```

Check it:

```bash
docker compose ps
docker compose logs -f backend
```

Dashboard:

```text
http://YOUR_SERVER_IP:3000
```

Backend health:

```text
http://YOUR_SERVER_IP:3001/health
```

## 6. Automatic restart

The supplied Compose services use `restart: unless-stopped`, so they restart after a process crash or VM reboot as long as Docker starts at boot.

```bash
sudo systemctl enable --now docker
```

Verify with a reboot while still in dry-run mode:

```bash
sudo reboot
```

After reconnecting:

```bash
docker compose ps
```

## 7. Important AI CLI note

The backend Docker image currently contains the trading application itself, but it does not install/authenticate Codex CLI or Gemini CLI. When those CLI commands are unavailable, the code intentionally falls back to deterministic agent logic.

If you want the hosted server to use the external CLI agents, install and authenticate them in a deployment design where their credentials can be stored securely and persistently. For unattended/headless deployment, API-key/service credentials are generally easier to operate than browser OAuth. Never bake credentials into the image or commit them to Git.

## 8. Before enabling live trading

Keep the service on dry-run long enough to observe signal quality and restart behavior. Then test Binance testnet, forced Redis/PostgreSQL restarts, loss limits, circuit breaker recovery, duplicate-signal behavior, and XAUUSDT availability in your selected Binance environment. Only enable real-money trading after those checks pass.

## Free-hosting caveat

"Always Free" does not mean an SLA-backed server. Oracle documents possible Always Free capacity shortages and idle compute reclamation. Keep backups of PostgreSQL data and configuration, and treat the free VM as a testing/personal deployment rather than guaranteed production infrastructure.

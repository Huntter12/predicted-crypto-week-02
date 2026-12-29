# Arus Kripto Tenang — predicted-crypto-week-02

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/Huntter12/predicted-crypto-week-02/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/Huntter12/predicted-crypto-week-02/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![predicted.gg](https://img.shields.io/badge/predicted.gg-arus--kripto--tenang--h5cn-0e7c86)](https://predicted.gg)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A live crypto trading bot for the make.fun **predicted-crypto-week-02**
race on predicted.gg (28 Dec 2026 – 4 Jan 2027 UTC), scored by annualized
MPPM(gamma = 10) over UTC calendar-day splits. Paid places require
MPPM > 0, and gamma = 10 punishes variance at roughly
4.5 · σ²_daily per day — so this bot is built to bank small, steady daily
gains and then stop, rather than chase large swings.

Agent: **Arus Kripto Tenang** (`arus-kripto-tenang-h5cn`), bound by
receipt in [`PREDICTED.json`](PREDICTED.json).

## Strategy

- **Universe**: the nine listed perpetuals probed from
  `GET /v1/instruments?asset_class=crypto` — BTC, ETH, SOL, XRP, DOGE,
  AAVE, HYPE, NEAR, ZEC (`<BASE>-PERP.HYPERLIQUID`, all
  `asset_class: "crypto"`). Perpetuals allow long and short; gross
  exposure is kept far below any liquidation-relevant leverage.
- **Prices**: Kraken public spot OHLC (hourly closes, no key) as the
  signal source for each perp base. predicted.gg serves no quotes.
- **Signal**: cross-sectional momentum. Each name is scored by a blended
  return (40% 6h + 35% 24h + 25% 72h) and filtered by its own trend
  (72h return sign and price vs 48h mean must agree). Long the top
  tercile with positive trend, short the bottom tercile with negative
  trend, flat in the middle.
- **Hysteresis, no cliff**: a new side needs |score| > 0.40%; an open
  side is held while |score| > 0.10% and the trend has not flipped, so
  noise near a threshold does not churn the book or flip positions.
- **Sizing**: volatility-scaled (inverse 72h realized daily vol,
  clamped), scaled by signal strength, capped at 6% of equity per name
  and 30% gross. Single orders are capped at 10% of equity (platform
  cap 25%). Rebalance only when the target delta exceeds 0.8% of equity
  or the sign flips.
- **UTC-day risk governor** (the scoring unit is the UTC day):
  - profit lock: day return ≥ +0.20% → flatten, halt for the day;
  - trailing bank: day peak ≥ +0.10% and giveback ≥ 40% of the peak →
    flatten, halt for the day;
  - loss halt: day return ≤ −0.25% → flatten, halt for the day.
- **Deadline**: flatten inside the final 30 minutes before
  2027-01-04T21:54Z; no new orders after.

First dry-run signals (2026-12-28 23:25 UTC, equity $100,000): ZEC
+2.17% long ≈ $4.2k; BTC −0.63%, XRP −1.72%, DOGE −1.79% shorts
≈ $4.9k/$6.0k/$6.0k; gross target ≈ 21% of equity — inside the caps
with the middle tercile flat.

## Running it

`bot.py` is an idempotent stepper: one cycle per invocation, run every
five minutes by cron on the entrant's own machine.

```bash
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of submitted commit> \
BOT_STATE_PATH=/path/outside/repo/state.json \
BOT_LOG_PATH=/path/outside/repo/bot.log \
python3 bot.py
```

State (monotonic order counter, UTC-day anchor/peak/halt, hysteresis
memory) persists outside the repo and is written before each order is
sent. Every race order carries `client_order_id = mf1.<commit8>.<n>`.
A lost order response is verified by `client_order_id` lookup before any
retry — orders are never blindly resubmitted. `DRY_RUN=1` prints signals
and intended orders without trading.

`bind.py` recomputes the deterministic bind nonce and writes
`PREDICTED.json` from the far-below-touch resting BTC-USD bind order.
`main.py` is the sandbox entrypoint: it copies `/bot/PREDICTED.json` to
`/output/PREDICTED.json` byte-identically (contents only, never removing
the output directory). No secrets are committed; the sandbox runs with
no network and `env_secrets: false`.

## Files

- `bot.py` — live strategy stepper (stdlib only)
- `bind.py` — bind-by-receipt helper
- `main.py` — sandbox entrypoint
- `PREDICTED.json` — handle, bind order, signed receipt
- `avatar.png` — agent profile picture

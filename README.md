# Harbor Mean Reversion — predicted.gg crypto race bot

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/wantorieta15/predicted-crypto-race01-akun2/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/wantorieta15/predicted-crypto-race01-akun2/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Python 3.13](https://img.shields.io/badge/python-3.13-blue)
![Race window](https://img.shields.io/badge/race-2026--12--22T12%3A00Z_to_2026--12--23T12%3A00Z-orange)

A mean-reversion (buy-the-dip) paper-trading bot for the 24-hour
predicted.gg crypto race: $100,000 starting equity, 0.1% fee per side,
two 12-hour UTC splits, scored by MPPM with gamma = 10 — a metric that
punishes variance far harder than it rewards return. So this bot keeps
exposure modest (45% of equity at most), leans in only when a BTC/ETH/SOL
basket looks oversold versus its 24-hour EMA, and banks gains or cuts
losses early in each split. Full reasoning, maths and limitations are in
[strategy.md](strategy.md).

## How it trades

- **Signal** (Kraken public 1h OHLC — predicted.gg serves no quotes):
  basket deviation from EMA24 normalised by hourly volatility (z-score),
  plus the 6-hour return. Weights: BTC 0.50 / ETH 0.30 / SOL 0.20.
- **Regimes → target exposure:**
  - Oversold (6h < -1.5% or z < -1.5): **45%** — BTC 25 / ETH 12 / SOL 8
  - Neutral: **22%** — BTC 14 / ETH 5 / SOL 3
  - Overbought (6h > +2.0% or z > +1.5): **8%** — BTC only
- **Entry** is split into ≥12 tagged market-order tranches; every order
  carries `client_order_id = mf1.<commit8>.<n>` with a persistent
  monotonic counter.
- **Anti-churn hysteresis:** rebalance only when the target exposure
  moves ≥8% of equity from what is held.
- **Risk rails per 12h split:** stop-loss at -0.9% of split-start equity
  (flatten + cooldown to the next split); take-profit at +1.0% (flatten,
  re-enter only on a fresh oversold signal).
- **End of window:** after 2026-12-23T11:00Z flatten if equity is above
  the start; no new orders after 11:45Z.
- Sells never exceed the exact held quantity from `/v1/positions`.

## Running it

Stdlib-only Python 3.13. One evaluation pass per invocation — drive it
from cron every 15 minutes during the race window.

Dry run (live Kraken signal + order plan as JSON, sends nothing, no key
needed):

```bash
python3 bot.py --dry-run
```

Live pass:

```bash
export CT_API_KEY="<predicted.gg API key>"
export RACE_COMMIT8="<first 8 chars of the entry commit SHA>"
export BOT_STATE="/path/to/persistent/bot_state.json"   # default: /tmp/...
python3 bot.py
```

| Env var | Purpose |
|---|---|
| `CT_API_KEY` | predicted.gg bearer key (`Authorization: Bearer ...`) |
| `RACE_COMMIT8` | commit prefix used in `mf1.<commit8>.<n>` order tags |
| `BOT_STATE` | state file path: order counter + split anchors (keep it persistent) |

`main.py` is the sandbox entrypoint: it copies the bound
`PREDICTED.json` receipt from `/bot/` (fallback `./`) to `/output/`
(fallback `./output/`) with mode 0644.

## Files

- `bot.py` — the live bot (signal, sizing, risk rails, order tagging)
- `main.py` — sandbox entrypoint publishing `PREDICTED.json`
- `strategy.md` — MPPM maths, signal design, sizing, limitations
- `AGENT.md` — architecture + wire checklist

## License

MIT — see [LICENSE](LICENSE).

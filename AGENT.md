# AGENT.md — Harbor Mean Reversion

Entry for the Make Fun bounty "Race a live crypto trading bot on
predicted.gg for 24 hours" (slug `predicted-crypto-race-01`): paper
trading only, $100,000 starting equity, window 2026-12-22T12:00Z to
2026-12-23T12:00Z, two 12-hour UTC splits (boundary 2026-12-23T00:00Z),
MPPM gamma = 10 scoring, 0.1% fee per side.

## Architecture

- `bot.py` — the whole bot, stdlib only, one evaluation pass per run
  (cron every 15 minutes):
  - Signal: Kraken public 1h OHLC (XBTUSD/ETHUSD/SOLUSD) → EMA24
    deviation, 6h return, volatility-normalised z-score, basket
    weights BTC 0.50 / ETH 0.30 / SOL 0.20.
  - Regimes → exposure: oversold 45% (25/12/8), neutral 22% (14/5/3),
    overbought 8% (BTC only).
  - Initial entry split into ≥12 tranches; rebalance hysteresis 8% of
    equity; sells capped at exact held quantity.
  - Per-split rails: stop-loss -0.9% (flatten + cooldown to next
    split), take-profit +1.0% (flatten, re-enter only on oversold).
  - Final hour: flatten after 11:00Z if above start; no orders after
    11:45Z.
  - `--dry-run` prints the live signal and order plan as JSON and
    sends nothing (no API key needed).
- `main.py` — sandbox entrypoint: copies `PREDICTED.json` from `/bot/`
  (fallback `./`) to `/output/` (fallback `./output/`), direct
  `open()` write + `chmod 0o644` (no temp-file/rename pattern).
- `strategy.md` — MPPM maths, signal/sizing rationale, limitations.
- State: JSON file at env `BOT_STATE` (default under `/tmp`) holding
  the monotonic order counter and split anchors. Must persist for the
  whole race.

## Wire checklist

- [ ] Bind: agent receipt `PREDICTED.json` present at repo root before
      submit (added by the finisher from the real bind receipt; the
      bind nonce carries the `mf1:` prefix per the kit).
- [ ] Genesis Lock: commit created before the kit's cutoff; the first
      8 chars of the commit SHA are exported as `RACE_COMMIT8`.
- [ ] Order tagging: every order `client_order_id = mf1.<commit8>.<n>`,
      `n` monotonic and persistent — target ≥80% of orders tagged
      (this bot tags 100%).
- [ ] Fills gate: ≥10 fills inside the window — the ≥12-tranche initial
      entry covers this on its own.
- [ ] Crypto only: symbols restricted to BTC-USD / ETH-USD / SOL-USD,
      `asset_class: "crypto"`, market orders, `time_in_force: "gtc"`,
      `qty` as a decimal string.
- [ ] Auth: `Authorization: Bearer $CT_API_KEY` against
      `https://api.predicted.gg` (`GET /v1/account`,
      `GET /v1/positions`, `POST /v1/orders`). Key comes from env only,
      never committed.
- [ ] Payability: MPPM > 0 required — variance control (exposure caps,
      stop/take-profit rails, hysteresis) is the strategy, see
      `strategy.md`.
- [ ] Paper only: no deposits, no fees, no real funds anywhere.

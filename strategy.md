# Harbor Mean Reversion — strategy notes

A buy-the-dip bot for the 24-hour predicted.gg crypto race
(2026-12-22T12:00Z to 2026-12-23T12:00Z, two 12-hour UTC splits, $100,000
paper equity, 0.1% fee per side). It trades BTC-USD, ETH-USD and SOL-USD
only, and every order carries `client_order_id = mf1.<commit8>.<n>`.

## The score decides the shape: MPPM with gamma = 10

The race is scored by the Manipulation-Proof Performance Measure (MPPM)
of Goetzmann, Ingersoll, Spiegel and Welch, annualised, with risk
aversion gamma = 10:

```
MPPM = (1 / ((1 - gamma) * dt)) * ln( mean( ((1 + r_t) / (1 + r_f,t))^(1 - gamma) ) )
```

With gamma = 10 the exponent is `1 - gamma = -9`, so each period's gross
return is raised to the power -9 before averaging. That is brutally
asymmetric: a -1% period contributes `(0.99)^-9 ≈ 1.0946` to the mean,
while a +1% period contributes `(1.01)^-9 ≈ 0.9143`. Losses move the
average roughly 9% more than equal-sized gains, and the effect compounds
with size — a single -3% hour contributes `(0.97)^-9 ≈ 1.315`, which
takes about four separate +1% hours just to neutralise. In plain terms:
at gamma = 10, variance is not a side cost, it is the main cost. A bot
that swings ±2% to finish +0.5% will score below a bot that drifts
quietly to +0.3%, and any bot that finishes with MPPM ≤ 0 is not paid at
all. So the correct posture for 24 hours is: small exposure, enter only
when the odds are tilted, cut losses early, bank gains early, and never
churn.

## Signal: stretch from EMA24, normalised by volatility

predicted.gg serves no quotes, so the bot reads 1-hour candles from
Kraken's public OHLC endpoint (XBTUSD, ETHUSD, SOLUSD; close = column 4).
For each asset it computes:

- **EMA24** — exponential moving average of the last 24 hourly closes,
  smoothing factor `k = 2 / (24 + 1) = 0.08`, seeded with the simple mean.
- **Deviation** — `(price - EMA24) / EMA24`, the signed stretch.
- **6-hour return** — `price / close[-7] - 1`.
- **Hourly volatility** — population standard deviation of the last 24
  hourly returns.
- **z-score** — `deviation / (vol_1h * sqrt(6))`. A deviation that built
  up over roughly six hours has a natural scale of `vol_1h * sqrt(6)`,
  so this z says how unusual the current stretch is *for this market's
  current temper*, not in absolute percent. A -1% deviation in a sleepy
  market (vol_1h = 0.15%) is z ≈ -2.7, a genuine dislocation; the same
  -1% in a storm (vol_1h = 0.6%) is z ≈ -0.68, just weather.

The three assets are combined into one basket signal with weights
BTC 0.50 / ETH 0.30 / SOL 0.20 — BTC leads, SOL is the noisiest and gets
the smallest vote. Regimes:

| Regime | Condition (basket) | Target exposure |
|---|---|---|
| Oversold | 6h return < -1.5% **or** z < -1.5 | **45%** — BTC 25 / ETH 12 / SOL 8 |
| Neutral | otherwise | **22%** — BTC 14 / ETH 5 / SOL 3 |
| Overbought | 6h return > +2.0% **or** z > +1.5 | **8%** — BTC only |

The thresholds are deliberately asymmetric: it takes a smaller dip
(-1.5%) to lean in than a rally (+2.0%) to back off, because the whole
premise is mean reversion — stretched-down prices have historically
snapped back more reliably over hours than stretched-up prices have kept
climbing, and because at gamma = 10 the cost of being fully invested
into a continuing slide dwarfs the cost of missing the last leg of a
rally.

## Why 45 / 22 / 8

Exposure is sized against the stop-loss, not against hope. With a -0.9%
split stop (below), a 45% position needs the basket to fall a further
2.0% after entry to trip the stop — a real move, not noise, given typical
hourly vol of 0.2–0.4%. At 22% neutral exposure the basket must fall
4.1% to trip it, which essentially means "only a crash stops us out",
while a routine +1% basket drift still adds +0.22% to equity. At 8%
overbought exposure the bot keeps a toe in BTC (so a melt-up is not
missed entirely and fills keep accruing) but a -2% reversal costs only
-0.16% of equity. Full 100% exposure was rejected outright: at gamma = 10
one bad hour at full size can erase the entire race's score, and there
are only 24 hours — no time to recover from a variance event.

## Fees and churn control

Fees are 0.1% per side, so a round trip on the full 45% oversold book
costs 0.09% of equity before any price move — about a tenth of the
take-profit target. Churn is therefore taxed twice: once in fees, once
in MPPM variance. Two defences:

- **Hysteresis band:** after the initial entry, the bot only rebalances
  when the target exposure differs from the held exposure by at least 8%
  of equity. A regime flicker between neutral (22%) and a borderline
  reading does nothing; only a genuine regime change (22% → 45%, or
  45% → 8%) trades.
- **Tranche entries:** the initial entry is split into at least 12 tagged
  market orders (proportional to target weight, minimum 2 per symbol),
  which both satisfies the ≥10-fills gate with margin and averages the
  entry price across the sequence instead of staking it on one tick.
  Rebalances use up to 3 tranches per symbol. Sells are always capped at
  the exact held quantity read from `/v1/positions` — the bot never
  sells what it does not hold.

Evaluation runs every 15 minutes (cron). That cadence is slow on
purpose: the signal is built from hourly candles, so reacting faster
would mostly trade noise and pay fees for it.

## Risk rails per split

Each 12-hour split (boundary 2026-12-23T00:00Z) anchors its own
start equity, and two rails are checked on every pass:

- **Stop-loss -0.9%:** if split equity falls 0.9% below the split start,
  flatten everything and cool down — no re-entry until the next split.
  At gamma = 10 a -0.9% split is already expensive; letting it become
  -2% while "waiting for the bounce" is how MPPM goes negative and the
  entry becomes unpayable. The second split gets a clean anchor and a
  fresh chance.
- **Take-profit +1.0%:** if the split gains 1.0%, flatten and lock.
  Re-entry in the same split is allowed only if a fresh oversold signal
  appears — banking a good split beats defending it against mean
  reversion in the other direction. +1.0% in 12 hours annualises to an
  enormous MPPM; the marginal value of squeezing +1.2% is small next to
  the risk of handing it back.

End-of-window: after 2026-12-23T11:00Z, if equity is above the $100,000
start, flatten and keep the result. No new orders after 11:45Z, so
nothing is left half-filled against the close.

## Honest limitations

- **Mean reversion can catch a falling knife.** In a genuine downtrend
  (news-driven, cascading liquidations) "oversold" keeps getting more
  oversold; the 45% cap and the -0.9% stop bound the damage but do not
  prevent a losing split.
- **Kraken prices are a proxy.** Fills happen on predicted.gg at its own
  marks; if those diverge from Kraken, the signal and the sizing are
  both slightly off. The bot sizes from Kraken prices and caps sells by
  held quantity, so divergence causes small over/under-weights, not
  errors.
- **Hourly candles, 15-minute checks.** Intra-hour spikes are invisible
  until the next candle closes. A flash crash and recovery inside one
  hour will be missed in both directions — accepted, since chasing it
  would require a streaming feed and far more churn.
- **24 hours is mostly luck.** The strategy tilts the odds — buy
  dislocations, keep variance low, bank gains — but a single macro
  headline can dominate any 24-hour sample. The design goal is a
  positive expected MPPM with a thin left tail, not a guarantee.
- **State is a single JSON file** (env `BOT_STATE`). If it is lost, the
  order counter restarts and split anchors reset; the counter restarting
  risks duplicate `client_order_id` values, so the state file must live
  on persistent disk for the whole race.

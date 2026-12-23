#!/usr/bin/env python3
"""Harbor Mean Reversion — live paper-trading bot for predicted.gg.

Strategy in one paragraph
-------------------------
This bot does NOT chase momentum. It measures how far a BTC/ETH/SOL basket
has stretched away from its own 24-hour exponential moving average (EMA24)
and how far it has moved in the last 6 hours, normalises the stretch by
recent hourly volatility (a simple z-score), and only leans in when the
basket looks oversold. Exposure is deliberately modest — 45% of equity at
most, 22% when neutral, 8% (BTC only) when overbought — because the race
score is MPPM with gamma=10, which punishes variance far harder than it
rewards raw return. A tight -0.9% per-split stop-loss and a +1.0%
take-profit lock keep any single 12-hour split from giving back its gains.

Wire details (verified against the race kit):
  * API base https://api.predicted.gg, header Authorization: Bearer $CT_API_KEY
  * GET  /v1/account, GET /v1/positions
  * POST /v1/orders {client_order_id, symbol, asset_class:"crypto",
                     side, qty:"<decimal string>", type:"market",
                     time_in_force:"gtc"}
  * Every order is tagged client_order_id = "mf1.<commit8>.<n>" where
    commit8 comes from env RACE_COMMIT8 and n is a monotonically increasing
    counter persisted in the state file (env BOT_STATE).
  * predicted.gg serves no quotes, so prices come from Kraken's public
    OHLC endpoint (1h candles): XBTUSD / ETHUSD / SOLUSD.

Modes:
  python3 bot.py --dry-run   # live Kraken signal + order plan, sends nothing
  python3 bot.py             # one live evaluation / rebalance pass

Stdlib only. No third-party imports.
"""

import argparse
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_BASE = "https://api.predicted.gg"
KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60"

# Race window (UTC). Two 12h splits, boundary at 2026-12-23T00:00Z.
WINDOW_START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
SPLIT_BOUNDARY = datetime(2026, 12, 23, 0, 0, tzinfo=timezone.utc)
WINDOW_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
FLATTEN_AFTER = datetime(2026, 12, 23, 11, 0, tzinfo=timezone.utc)
NO_ORDERS_AFTER = datetime(2026, 12, 23, 11, 45, tzinfo=timezone.utc)

INITIAL_EQUITY = 100_000.0
FEE_RATE = 0.001            # 0.1% per side
STOP_LOSS = -0.009          # -0.9% from split-start equity -> flatten + cooldown
TAKE_PROFIT = 0.010         # +1.0% split gain -> flatten and lock
REBALANCE_BAND = 0.08       # only trade if target moves >= 8% of equity
MIN_NOTIONAL = 50.0         # skip dust orders below $50

# symbol -> (kraken pair, basket weight for the signal)
ASSETS = {
    "BTC-USD": ("XBTUSD", 0.50),
    "ETH-USD": ("ETHUSD", 0.30),
    "SOL-USD": ("SOLUSD", 0.20),
}

# Catatan sizing: posisi sengaja dijaga jauh di bawah equity penuh karena
# sinyal mean-reversion hanya unggul tipis dan sering salah timing; ukuran
# kecil membuat ayunan harga lawan arah tidak menggerus skor, sementara
# tambahan eksposur saat oversold tetap memberi ruang ikut pemulihan.
# Target exposure per regime, as fraction of equity per symbol.
TARGETS = {
    "oversold":   {"BTC-USD": 0.25, "ETH-USD": 0.12, "SOL-USD": 0.08},  # 45%
    "neutral":    {"BTC-USD": 0.14, "ETH-USD": 0.05, "SOL-USD": 0.03},  # 22%
    "overbought": {"BTC-USD": 0.08, "ETH-USD": 0.00, "SOL-USD": 0.00},  #  8%
}


# --------------------------------------------------------------------------
# Market data (Kraken public OHLC, 1h candles)
# --------------------------------------------------------------------------

def fetch_closes(pair):
    """Return hourly closes (oldest -> newest) for a Kraken pair."""
    url = KRAKEN_OHLC.format(pair=pair)
    payload = None
    last_exc = None
    for attempt in range(5):
        req = urllib.request.Request(url, headers={"User-Agent": "harbor-mean-reversion/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError:
            raise
        except Exception as exc:
            last_exc = exc
            time.sleep(1.5 * (attempt + 1))
    if payload is None:
        raise RuntimeError(f"Kraken fetch failed after retries: {last_exc}")
    if payload.get("error"):
        raise RuntimeError(f"Kraken error for {pair}: {payload['error']}")
    result = payload.get("result") or {}
    candles = None
    for value in result.values():          # first list value is the candle series
        if isinstance(value, list):
            candles = value
            break
    if not candles:
        raise RuntimeError(f"Kraken returned no candles for {pair}")
    # Candle layout: [time, open, high, low, close, vwap, volume, count]
    return [float(c[4]) for c in candles]


def ema(values, span):
    """Exponential moving average of the last `span` values (seeded by SMA)."""
    window = values[-span:]
    if not window:
        raise ValueError("ema of empty series")
    k = 2.0 / (span + 1.0)
    acc = sum(window) / len(window)
    for v in window:
        acc = v * k + acc * (1.0 - k)
    return acc


def asset_signal(closes):
    """Per-asset stretch statistics from hourly closes."""
    price = closes[-1]
    ema24 = ema(closes, 24)
    deviation = (price - ema24) / ema24                    # signed stretch vs EMA24
    ret_6h = price / closes[-7] - 1.0 if len(closes) >= 7 else 0.0
    hourly = [closes[i] / closes[i - 1] - 1.0
              for i in range(max(1, len(closes) - 24), len(closes))]
    vol_1h = statistics.pstdev(hourly) if len(hourly) > 1 else 0.0
    # A deviation built up over ~6 hours has sigma ~= vol_1h * sqrt(6).
    sigma_dev = vol_1h * math.sqrt(6.0)
    z = deviation / sigma_dev if sigma_dev > 0 else 0.0
    return {
        "price": price,
        "ema24": ema24,
        "deviation_pct": deviation * 100.0,
        "ret_6h_pct": ret_6h * 100.0,
        "vol_1h_pct": vol_1h * 100.0,
        "z_score": z,
    }


def basket_signal():
    """Weighted basket signal + regime classification."""
    per_asset = {}
    prices = {}
    for symbol, (pair, _w) in ASSETS.items():
        closes = fetch_closes(pair)
        sig = asset_signal(closes)
        per_asset[symbol] = sig
        prices[symbol] = sig["price"]

    def weighted(key):
        return sum(ASSETS[s][1] * per_asset[s][key] for s in ASSETS)

    basket = {
        "ret_6h_pct": weighted("ret_6h_pct"),
        "deviation_pct": weighted("deviation_pct"),
        "z_score": weighted("z_score"),
        "vol_1h_pct": weighted("vol_1h_pct"),
    }
    if basket["ret_6h_pct"] < -1.5 or basket["z_score"] < -1.5:
        regime = "oversold"
    elif basket["ret_6h_pct"] > 2.0 or basket["z_score"] > 1.5:
        regime = "overbought"
    else:
        regime = "neutral"
    return regime, basket, per_asset, prices


# --------------------------------------------------------------------------
# State (monotonic order counter + split bookkeeping)
# --------------------------------------------------------------------------

def state_path():
    return os.environ.get("BOT_STATE", "/tmp/harbor_mean_reversion_state.json")


def load_state():
    try:
        with open(state_path(), "r", encoding="utf-8") as fh:
            state = json.load(fh)
        if isinstance(state, dict):
            return state
    except (OSError, ValueError):
        pass
    return {"counter": 0, "split": None, "split_start_equity": None,
            "cooldown_split": None, "tp_locked": False}


def save_state(state):
    path = state_path()
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.chmod(path, 0o644)


def current_split(now):
    return 0 if now < SPLIT_BOUNDARY else 1


# --------------------------------------------------------------------------
# predicted.gg API
# --------------------------------------------------------------------------

def api(method, path, body=None):
    key = os.environ.get("CT_API_KEY", "")
    if not key:
        raise RuntimeError("CT_API_KEY env var is not set")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    # predicted.gg occasionally drops a connection without responding;
    # retrying is safe because every order carries a unique client_order_id
    # and the venue answers a repeated id with the first order.
    last_exc = None
    for attempt in range(5):
        req = urllib.request.Request(
            API_BASE + path, data=data, method=method,
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json",
                     "User-Agent": "harbor-mean-reversion/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError:
            raise
        except Exception as exc:  # RemoteDisconnected, URLError, timeout
            last_exc = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"api {method} {path} failed after retries: {last_exc}")


def _first_number(obj, keys):
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, (int, float)):
                return float(v)
            if isinstance(v, str):
                try:
                    return float(v)
                except ValueError:
                    pass
        for v in obj.values():
            found = _first_number(v, keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _first_number(v, keys)
            if found is not None:
                return found
    return None


def account_equity(account):
    equity = _first_number(account, ["equity", "portfolio_value", "account_value",
                                     "total_equity", "balance", "cash"])
    return equity if equity is not None else INITIAL_EQUITY


def parse_positions(payload):
    """Defensively extract {symbol: qty} from /v1/positions.

    The exact envelope is not assumed: the payload may be a bare list or a
    dict wrapping the list under positions/data/items, and each row may
    carry qty under qty / quantity / amount / size, with the symbol under
    symbol / instrument / ticker. Short rows (side == "short" or a negative
    qty) are kept signed so flatten logic never oversells a long.
    """
    rows = payload
    if isinstance(payload, dict):
        for key in ("positions", "data", "items", "results"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        else:
            rows = [payload] if payload else []
    positions = {}
    if not isinstance(rows, list):
        return positions
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = row.get("symbol") or row.get("instrument") or row.get("ticker")
        if not symbol:
            continue
        symbol = str(symbol).upper().replace("/", "-")
        if symbol in ("BTC", "ETH", "SOL"):
            symbol += "-USD"
        qty = None
        for key in ("qty", "quantity", "amount", "size", "position_qty"):
            if row.get(key) is not None:
                try:
                    qty = float(row[key])
                except (TypeError, ValueError):
                    qty = None
                break
        if qty is None:
            continue
        if str(row.get("side", "")).lower() in ("short", "sell") and qty > 0:
            qty = -qty
        positions[symbol] = positions.get(symbol, 0.0) + qty
    return {s: q for s, q in positions.items() if abs(q) > 1e-12}


def fmt_qty(qty):
    """Decimal string for the wire: up to 6dp, no trailing zeros, never sci notation."""
    text = f"{abs(qty):.6f}".rstrip("0").rstrip(".")
    return text if text else "0"


# --------------------------------------------------------------------------
# Order planning
# --------------------------------------------------------------------------

def tranche_counts(targets):
    """Split the initial entry into >= 12 tagged tranches.

    Counts are proportional to target weight with a floor of 2 per held
    symbol, then topped up on the largest position until the total is 12.
    Spreading the entry also averages the fill price across the tranche
    sequence instead of betting the whole entry on one tick.
    """
    held = {s: w for s, w in targets.items() if w > 0}
    if not held:
        return {}
    total = sum(held.values())
    counts = {s: max(2, round(12 * w / total)) for s, w in held.items()}
    while sum(counts.values()) < 12:
        biggest = max(held, key=lambda s: held[s])
        counts[biggest] += 1
    return counts


def plan_orders(regime, equity, positions, prices, state, initial_entry):
    """Return a list of planned orders [{symbol, side, qty, notional}]."""
    targets = TARGETS[regime]
    orders = []
    if initial_entry:
        counts = tranche_counts(targets)
        for symbol, weight in targets.items():
            if weight <= 0 or symbol not in counts:
                continue
            notional_total = equity * weight
            n = counts[symbol]
            for i in range(n):
                # Last tranche absorbs rounding so tranches sum to the target.
                share = notional_total / n if i < n - 1 else notional_total - (notional_total / n) * (n - 1)
                if share < MIN_NOTIONAL:
                    continue
                orders.append({"symbol": symbol, "side": "buy",
                               "qty": share / prices[symbol], "notional": share})
        return orders

    # Rebalance: trade the delta between target notional and held notional,
    # in up to 3 tranches per symbol. Sells are capped at the held quantity.
    for symbol, weight in targets.items():
        held_qty = positions.get(symbol, 0.0)
        held_notional = held_qty * prices[symbol]
        delta = equity * weight - held_notional
        if abs(delta) < MIN_NOTIONAL:
            continue
        side = "buy" if delta > 0 else "sell"
        qty_total = abs(delta) / prices[symbol]
        if side == "sell":
            qty_total = min(qty_total, max(held_qty, 0.0))
            if qty_total <= 0:
                continue
        n = 3 if abs(delta) >= 3 * MIN_NOTIONAL else 1
        for i in range(n):
            qty = qty_total / n if i < n - 1 else qty_total - (qty_total / n) * (n - 1)
            orders.append({"symbol": symbol, "side": side, "qty": qty,
                           "notional": qty * prices[symbol]})
    # Symbols held but no longer in the target map at all: sell out fully.
    for symbol, held_qty in positions.items():
        if symbol not in targets and held_qty > 0 and symbol in prices:
            orders.append({"symbol": symbol, "side": "sell", "qty": held_qty,
                           "notional": held_qty * prices[symbol]})
    return orders


def flatten_orders(positions, prices):
    """Sell every long position at its exact held quantity (never more)."""
    orders = []
    for symbol, qty in sorted(positions.items()):
        if qty > 0:
            orders.append({"symbol": symbol, "side": "sell", "qty": qty,
                           "notional": qty * prices.get(symbol, 0.0)})
    return orders


def tag_orders(orders, state, persist):
    """Attach mf1.<commit8>.<n> client_order_ids; advance the counter."""
    commit8 = os.environ.get("RACE_COMMIT8", "00000000")[:8]
    n = int(state.get("counter", 0))
    tagged = []
    for order in orders:
        n += 1
        tagged.append({**order, "qty": fmt_qty(order["qty"]),
                       "notional": round(order["notional"], 2),
                       "client_order_id": f"mf1.{commit8}.{n}"})
    if persist:
        state["counter"] = n
    return tagged


def send_orders(tagged):
    sent = []
    for order in tagged:
        body = {
            "client_order_id": order["client_order_id"],
            "symbol": order["symbol"],
            "asset_class": "crypto",
            "side": order["side"],
            "qty": order["qty"],
            "type": "market",
            "time_in_force": "gtc",
        }
        try:
            resp = api("POST", "/v1/orders", body)
            sent.append({**order, "status": "sent", "response": resp})
        except Exception as exc:  # keep going: one rejected tranche must not strand the rest
            sent.append({**order, "status": "error", "error": str(exc)})
    return sent


# --------------------------------------------------------------------------
# Main evaluation pass
# --------------------------------------------------------------------------

def evaluate(dry_run):
    now = datetime.now(timezone.utc)
    regime, basket, per_asset, prices = basket_signal()
    state = load_state()
    split = current_split(now)

    if dry_run:
        equity = INITIAL_EQUITY
        positions = {}
    else:
        equity = account_equity(api("GET", "/v1/account"))
        positions = parse_positions(api("GET", "/v1/positions"))

    # Split bookkeeping: a new split resets the stop/take-profit anchor and
    # clears any stop-loss cooldown from the previous split.
    if state.get("split") != split:
        state["split"] = split
        state["split_start_equity"] = equity
        if state.get("cooldown_split") is not None and state["cooldown_split"] != split:
            state["cooldown_split"] = None
        state["tp_locked"] = False
    split_start = state.get("split_start_equity") or equity
    split_return = equity / split_start - 1.0 if split_start else 0.0

    action = "hold"
    reason = ""
    orders = []

    if now >= NO_ORDERS_AFTER and now <= WINDOW_END:
        action, reason = "hold", "past 11:45Z cutoff: no new orders"
    elif now >= FLATTEN_AFTER and equity > INITIAL_EQUITY and positions:
        action, reason = "flatten", "final hour and equity above start: lock it in"
        orders = flatten_orders(positions, prices)
    elif state.get("cooldown_split") == split:
        action, reason = "hold", "stop-loss cooldown until next split"
        if positions:
            action, reason = "flatten", "stop-loss cooldown: still holding, flatten"
            orders = flatten_orders(positions, prices)
    elif split_return <= STOP_LOSS and positions:
        action = "flatten"
        reason = f"stop-loss: split return {split_return * 100:.2f}% <= -0.90%"
        orders = flatten_orders(positions, prices)
        state["cooldown_split"] = split
    elif split_return >= TAKE_PROFIT and positions:
        action = "flatten"
        reason = f"take-profit: split return {split_return * 100:.2f}% >= +1.00%"
        orders = flatten_orders(positions, prices)
        state["tp_locked"] = True
    elif state.get("tp_locked") and regime != "oversold":
        action, reason = "hold", "take-profit locked: re-entry only on oversold"
    else:
        if state.get("tp_locked") and regime == "oversold":
            state["tp_locked"] = False
        targets = TARGETS[regime]
        target_exposure = sum(targets.values())
        held_notional = sum(q * prices.get(s, 0.0) for s, q in positions.items())
        held_exposure = held_notional / equity if equity else 0.0
        initial_entry = held_notional < MIN_NOTIONAL
        if not initial_entry and abs(target_exposure - held_exposure) < REBALANCE_BAND:
            action = "hold"
            reason = (f"hysteresis: target {target_exposure * 100:.0f}% vs held "
                      f"{held_exposure * 100:.1f}% differs by < 8% of equity")
        else:
            orders = plan_orders(regime, equity, positions, prices, state, initial_entry)
            action = "enter" if initial_entry else "rebalance"
            reason = (f"regime {regime}: target exposure {target_exposure * 100:.0f}% "
                      f"vs held {held_exposure * 100:.1f}%")

    tagged = tag_orders(orders, state, persist=not dry_run)
    result = {
        "strategy": "Harbor Mean Reversion",
        "mode": "dry-run" if dry_run else "live",
        "now_utc": now.isoformat(),
        "split": split,
        "regime": regime,
        "basket": {k: round(v, 4) for k, v in basket.items()},
        "per_asset": {s: {k: round(v, 4) for k, v in sig.items()}
                      for s, sig in per_asset.items()},
        "prices": prices,
        "equity": round(equity, 2),
        "split_start_equity": round(split_start, 2),
        "split_return_pct": round(split_return * 100.0, 4),
        "positions": positions,
        "target_exposure_pct": round(sum(TARGETS[regime].values()) * 100.0, 1),
        "targets_pct": {s: round(w * 100.0, 1) for s, w in TARGETS[regime].items()},
        "action": action,
        "reason": reason,
        "planned_orders": tagged,
        "planned_order_count": len(tagged),
        "estimated_fee_usd": round(sum(o["notional"] for o in tagged) * FEE_RATE, 2),
    }
    if not dry_run:
        result["sent_orders"] = send_orders(tagged) if tagged else []
        save_state(state)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Harbor Mean Reversion predicted.gg bot")
    parser.add_argument("--dry-run", action="store_true",
                        help="compute signal + order plan from live Kraken data, send nothing")
    args = parser.parse_args(argv)
    print(json.dumps(evaluate(dry_run=args.dry_run), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

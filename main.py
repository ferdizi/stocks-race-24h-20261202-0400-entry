"""STOCKS-2 -- tokenized-stock trend rider (stocks-race-24h-20261202-0400).

Long-only, per-asset trail-breakout rides on NVDAX/TSLAX with a fast
regime gate, scale-in top-ups, tranche exits, and a late filler that only
fires while the race guardrail (20 trades) is still unmet. Integer money
throughout (micro-USDC), deterministic, stdlib only.

Design notes (measured on the kit dev window, 1,440 bars):
- NVDA/TSLA carry the tradeable moves (1-min sigma 9.4 / 5.0 bps);
  QQQ/SPY sigma (2.1 / 1.4 bps) sits below the ~30-42 bps round-trip
  cost, so they are excluded.
- The window grinds up in Q2 (NVDA +2.74%, TSLA +1.94%) then drops in
  Q4: money comes from riding the grind early with size, not from
  high-frequency flipping (1-bar momentum, EMA crosses and dip-buying
  all lose net of the 10 bps fee + 5 bps slippage + impact).
- The regime gate uses fast EMAs (20/50) so the first ride can start
  around bar 50 instead of bar 250: the slow 200-bar gate left the
  whole first quarter untraded.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOLS = ("NVDAX", "TSLAX")

BPS = 10_000
MIN_NOTIONAL = 1_000_000          # $1, in micro-USDC
MAX_SLIP_BPS = 300

# Per-symbol parameters; the dev grid patches these (trail / entry / hold).
PARAMS = {
    "NVDAX": {
        "trail": 250,            # breakout lookback, closes only, excl. current
        "gap_bps": 5,            # close must clear the trail high by this much
        "entry": 500_000_000,    # $500 core buy
        "topup": 100_000_000,    # $100 scale-in
        "topup_max": 4,          # buys per ride, core included
        "topup_step_bps": 50,    # close must clear last buy close by this much
        "hold": 180,             # max bars per ride
        "exit_bps": 200,         # trailing stop from the ride peak
        "tranche": 55_000_000,   # $55 exit tranche per bar
        "cooldown": 30,          # bars after an exit completes
    },
    "TSLAX": {
        "trail": 250,
        "gap_bps": 3,
        "entry": 500_000_000,
        "topup": 100_000_000,
        "topup_max": 4,
        "topup_step_bps": 50,
        "hold": 180,
        "exit_bps": 200,
        "tranche": 55_000_000,
        "cooldown": 30,
    },
}

# Regime gate: fast EMA above slow EMA, with this many bars of history.
REGIME_FAST = 20
REGIME_SLOW = 50
REGIME_HIST = 50

# Late filler (race-guardrail insurance): from this bar, only while fewer
# than 20 trades have filled in total.
LATE_START = 400
FILLER_BUY = 100_000_000       # $100 per filler buy, max 3 buys
FILLER_MAX_BUYS = 3
FILLER_BAND_BPS = 20           # buy below EMA-20 by this, sell above by this
FILLER_SELL = 105_000_000      # $105 exit tranche per bar
FILLER_AGE_MAX = 30            # bars before a filler lot ages out


def _ema_update(ema, close, n):
    """Integer EMA, fixed point x1000, k = 2 / (n + 1)."""
    if ema is None:
        return close * 1000
    return (close * 1000 * 2 + ema * (n - 1)) // (n + 1)


class _Asset:
    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.ema20 = None
        self.mode = "flat"       # flat | ride | exiting | filler
        self.peak = 0
        self.entry_idx = 0
        self.ride_buys = 0
        self.last_buy_close = 0
        self.cooldown_until = -1
        self.filler_buys = 0
        self.filler_start = 0

    def note_close(self, close):
        self.closes.append(close)
        self.ema_fast = _ema_update(self.ema_fast, close, REGIME_FAST)
        self.ema_slow = _ema_update(self.ema_slow, close, REGIME_SLOW)
        self.ema20 = _ema_update(self.ema20, close, 20)

    def trail_high(self, n):
        """Highest close of the last n closes, current bar excluded."""
        if len(self.closes) <= n:
            return None
        return max(self.closes[-n - 1:-1])

    def regime_ok(self):
        if len(self.closes) < REGIME_HIST:
            return False
        return self.ema_fast > self.ema_slow


_STATE = {s: _Asset() for s in SYMBOLS}
_TOTAL_FILLED = [0]


def _qty_for_value(state, symbol, target_quote):
    """Quantity of symbol worth target_quote micro-USDC at its latest close."""
    info = state.symbols[symbol]
    price = state.close(symbol)
    if price is None or price <= 0:
        return 0
    quote_scale = state.hello["capital"]["quote_scale"]
    qty = target_quote * 10 ** (info["qty_scale"] + info["price_scale"])
    qty //= price * 10 ** quote_scale
    return qty


def _sell_order(state, symbol, target_quote):
    """A sell of target_quote value, or the whole holding if smaller."""
    holding = state.positions.get(symbol)
    if holding is None or holding.qty <= 0:
        return None
    value = state.value(symbol, holding.qty)
    if value <= target_quote:
        return {"side": "sell", "symbol": symbol, "qty": holding.qty,
                "max_slippage_bps": MAX_SLIP_BPS}
    qty = _qty_for_value(state, symbol, target_quote)
    if qty <= 0:
        return {"side": "sell", "symbol": symbol, "qty": holding.qty,
                "max_slippage_bps": MAX_SLIP_BPS}
    if qty >= holding.qty:
        return {"side": "sell", "symbol": symbol, "qty": holding.qty,
                "max_slippage_bps": MAX_SLIP_BPS}
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": MAX_SLIP_BPS}


def _buy_order(state, symbol, size):
    size = min(size, state.weight_room(symbol), state.cash)
    if size < MIN_NOTIONAL:
        return None
    return {"side": "buy", "symbol": symbol, "notional_quote_units": size,
            "max_slippage_bps": MAX_SLIP_BPS}


def on_batch(state, batch):
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            _TOTAL_FILLED[0] += 1

    idx = state.seq - state.warmup_bars
    for symbol in SYMBOLS:
        close = state.close(symbol)
        if close is not None:
            _STATE[symbol].note_close(close)

    if state.warming_up:
        return []

    orders = []
    for symbol in SYMBOLS:
        asset = _STATE[symbol]
        params = PARAMS[symbol]
        close = state.close(symbol)
        if close is None:
            continue
        holding = state.positions.get(symbol)

        # A mode whose position is gone: the ride/filler ended with the
        # last fill. A completed ride exit starts the cooldown.
        if holding is None and asset.mode in ("ride", "exiting", "filler"):
            if asset.mode == "exiting":
                asset.cooldown_until = idx + params["cooldown"]
            asset.mode = "flat"
            asset.ride_buys = 0
            asset.filler_buys = 0

        if asset.mode == "exiting" and holding is not None:
            order = _sell_order(state, symbol, params["tranche"])
            if order is not None:
                orders.append(order)
            continue

        if asset.mode == "ride" and holding is not None:
            # Exit trigger: trailing stop from the ride peak, or hold-max.
            if (close * BPS < asset.peak * (BPS - params["exit_bps"])
                    or idx - asset.entry_idx >= params["hold"]):
                asset.mode = "exiting"
                order = _sell_order(state, symbol, params["tranche"])
                if order is not None:
                    orders.append(order)
                continue
            if close > asset.peak:
                asset.peak = close
            # Scale in while the ride climbs.
            if (asset.ride_buys < params["topup_max"]
                    and close * BPS > asset.last_buy_close * (BPS + params["topup_step_bps"])):
                order = _buy_order(state, symbol, params["topup"])
                if order is not None:
                    orders.append(order)
                    asset.ride_buys += 1
                    asset.last_buy_close = close
            continue

        if asset.mode == "filler" and holding is not None:
            # Add up to FILLER_MAX_BUYS while the price stays below the band.
            below = close * 1000 * BPS < asset.ema20 * (BPS - FILLER_BAND_BPS)
            if below and asset.filler_buys < FILLER_MAX_BUYS:
                order = _buy_order(state, symbol, FILLER_BUY)
                if order is not None:
                    orders.append(order)
                    asset.filler_buys += 1
                continue
            # Sell a tranche once the price is back above EMA-20, or age out.
            above = close * 1000 * BPS > asset.ema20 * (BPS + FILLER_BAND_BPS)
            aged = idx - asset.filler_start >= FILLER_AGE_MAX
            if above or aged:
                order = _sell_order(state, symbol, FILLER_SELL)
                if order is not None:
                    orders.append(order)
            continue

        if asset.mode == "flat" and holding is not None:
            # Defensive: adopt an unexpected holding as a ride.
            asset.mode = "ride"
            asset.peak = close
            asset.entry_idx = idx
            asset.ride_buys = 1
            asset.last_buy_close = close
            continue

        if asset.mode == "flat" and holding is None:
            # Tight entry: regime + trail-high breakout, not in cooldown.
            if idx < asset.cooldown_until:
                continue
            trail_high = asset.trail_high(params["trail"])
            if (trail_high is not None and asset.regime_ok()
                    and close * BPS > trail_high * (BPS + params["gap_bps"])):
                order = _buy_order(state, symbol, params["entry"])
                if order is not None:
                    orders.append(order)
                    asset.mode = "ride"
                    asset.peak = close
                    asset.entry_idx = idx
                    asset.ride_buys = 1
                    asset.last_buy_close = close
                    continue
            # Late filler: cheap mean-reversion buys, guardrail insurance.
            if (idx >= LATE_START and _TOTAL_FILLED[0] < 20
                    and asset.ema20 is not None
                    and close * 1000 * BPS < asset.ema20 * (BPS - FILLER_BAND_BPS)):
                order = _buy_order(state, symbol, FILLER_BUY)
                if order is not None:
                    orders.append(order)
                    asset.mode = "filler"
                    asset.filler_buys = 1
                    asset.filler_start = idx
            continue

    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)

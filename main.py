"""STOCKS-1: tokenized-stocks breakout bot (agent-fun/bars-replay/v1).

Per-asset trail/band/gap breakout rides with scale-in top-ups, tranche
exits, a wide-band filler and a late-filler for the 20-trade guardrail.
Long only, integer micro-USDC, deterministic, stdlib only. History is kept
per asset from the bars the harness sends; the decision-bar index is the
batch seq (warm-up adjusted) -- never any fill timestamp.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BPS = 10_000
START_CASH = 1_000_000_000  # micro-USDC

# Per-asset parameters, scaled to each asset's 1-min sigma (NVDA 9.4 bps,
# TSLA 5.0, QQQ 2.1, SPY 1.4) against a ~42 bps full-size round trip.
# Final (S8): NVDA/TSLA only. QQQ/SPY excluded — their regime rides
# measured losing (-$1.70/-$1.57) and their sigma is far below cost.
PARAMS = {
    "NVDAX": {"trail": 250, "gap_bps": 5, "hold": 180, "entry": 450_000_000,
              "topup": 100_000_000, "filler": True, "enabled": True},
    "TSLAX": {"trail": 250, "gap_bps": 3, "hold": 180, "entry": 450_000_000,
              "topup": 100_000_000, "filler": True, "enabled": True},
    "QQQX": {"trail": 200, "gap_bps": 3, "hold": 240, "entry": 200_000_000,
             "topup": 100_000_000, "filler": False, "enabled": False},
    "SPYX": {"trail": 200, "gap_bps": 2, "hold": 240, "entry": 200_000_000,
             "topup": 100_000_000, "filler": False, "enabled": False},
}
SYMS = ["NVDAX", "TSLAX", "QQQX", "SPYX"]
TRANCHE = 55_000_000        # EXIT / filler sell tranche, micro-USDC
TOPUP_STEP_BPS = 60         # add on every +60 bps from last buy decision
TOPUP_MAX = 3               # buys per ride, entry included
EXIT_TRAIL_BPS = 200        # 2% trailing exit from peak close
COOLDOWN = 30               # bars after an EXIT completes before re-entry
FILLER_DIP_BPS = 20         # buy this far below EMA-20 (wide: costs are 42 bps)
FILLER_RISE_BPS = 20        # sell tranche this far above EMA-20
FILLER_MAX = 3              # filler buys, $100 each
FILLER_AGE = 30             # bars, then sell all filler
LATE_START = 400            # late-filler starts at this tradeable bar
LATE_TRADE_CAP = 20         # late-filler only while filled trades < 20
MAX_SLIP_BPS = 300
REGIME_MODE = 1  # 0 off; 1: entry needs EMA-50 > EMA-200 (+200 bars history); 2: entry needs close > close 360 bars ago
FILLER_MODE = 2  # 0 off; 1 on (early + late while filled<20); 2 late-only (from LATE_START while filled<20)


class Asset:
    """Per-asset history and ride state."""

    def __init__(self):
        self.closes = []
        self.ema20 = None
        self.ema50 = None
        self.ema200 = None
        self.mode = "FLAT"      # FLAT | RIDE | EXIT | FILL
        self.entry_idx = -1
        self.peak = 0
        self.last_buy_close = 0
        self.ride_buys = 0
        self.cooldown_until = -1
        self.fill_buys = 0
        self.fill_first_idx = -1

    def trail_high(self, trail):
        # Highest close of the last `trail` bars, excluding the current bar.
        hist = self.closes[:-1]
        if len(hist) < trail:
            return None
        return max(hist[-trail:])


def qty_for_value(state, sym, amount):
    """Quantity of sym worth `amount` micro-USDC at its latest close."""
    close = state.close(sym)
    if close is None or close <= 0:
        return 0
    return amount * 10 ** (8 + 7) // (close * 10 ** 6)


def sell_order(state, sym, qty):
    return {"side": "sell", "symbol": sym, "qty": qty,
            "max_slippage_bps": MAX_SLIP_BPS}


def buy_order(state, sym, notional):
    return {"side": "buy", "symbol": sym,
            "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIP_BPS}


def tranche_sell(state, sym):
    """One $105 tranche, or the whole position if it is worth <= $105."""
    held = state.positions.get(sym)
    if held is None or held.qty <= 0:
        return None
    val = state.value(sym, held.qty)
    if val <= TRANCHE:
        return sell_order(state, sym, held.qty)
    return sell_order(state, sym, qty_for_value(state, sym, TRANCHE))


ASSETS = {s: Asset() for s in SYMS}
TOTAL_FILLED = [0]


def on_batch(state, batch):
    idx = state.seq - state.warmup_bars
    # Record history first (also during warm-up: history is the point).
    for sym in SYMS:
        close = state.close(sym)
        if close is None:
            continue
        a = ASSETS[sym]
        a.closes.append(close)
        if a.ema20 is None:
            a.ema20 = close
        else:
            a.ema20 = (a.ema20 * 19 + close) // 20
        if a.ema50 is None:
            a.ema50 = close
        else:
            a.ema50 = (a.ema50 * 49 + close) // 50
        if a.ema200 is None:
            a.ema200 = close
        else:
            a.ema200 = (a.ema200 * 199 + close) // 200
    # Count filled orders reported in this batch (wire data, for the
    # late-filler gate). Rejected fills do not count.
    for f in batch.get("fills", []):
        if f.get("status") == "filled":
            TOTAL_FILLED[0] += 1
    if state.warming_up:
        return []

    orders = []
    cash_left = state.cash

    def try_buy(sym, notional):
        nonlocal cash_left
        room = state.weight_room(sym)
        n = min(notional, room, cash_left)
        if n < 1_000_000:
            return 0
        orders.append(buy_order(state, sym, n))
        cash_left -= n
        return n

    for sym in SYMS:
        a = ASSETS[sym]
        p = PARAMS[sym]
        if not p.get("enabled", True):
            continue
        close = state.close(sym)
        if close is None:
            continue
        held = state.positions.get(sym)
        held_qty = held.qty if held is not None else 0

        # --- EXIT mode: one tranche per bar until flat. ---
        if a.mode == "EXIT":
            if held_qty > 0:
                o = tranche_sell(state, sym)
                if o is not None:
                    orders.append(o)
                if held_qty <= 0:
                    pass
                # Detect completion from the position value: if the tranche
                # just sent empties it, next batch's account shows it.
                if state.value(sym, held_qty) <= TRANCHE:
                    a.mode = "FLAT"
                    a.cooldown_until = idx + COOLDOWN
                    a.ride_buys = 0
                    a.fill_buys = 0
            else:
                a.mode = "FLAT"
                a.cooldown_until = idx + COOLDOWN
                a.ride_buys = 0
                a.fill_buys = 0
            continue

        # --- RIDE: trailing exit / hold-max / top-up. ---
        if a.mode == "RIDE":
            if close > a.peak:
                a.peak = close
            if close * BPS < a.peak * (BPS - EXIT_TRAIL_BPS) or \
                    idx - a.entry_idx >= p["hold"]:
                a.mode = "EXIT"
                o = tranche_sell(state, sym)
                if o is not None:
                    orders.append(o)
                if state.value(sym, held_qty) <= TRANCHE:
                    a.mode = "FLAT"
                    a.cooldown_until = idx + COOLDOWN
                    a.ride_buys = 0
                    a.fill_buys = 0
                continue
            if a.ride_buys < TOPUP_MAX and held_qty > 0 and \
                    close * BPS >= a.last_buy_close * (BPS + TOPUP_STEP_BPS):
                n = try_buy(sym, p["topup"])
                if n > 0:
                    a.ride_buys += 1
                    a.last_buy_close = close
            continue

        # --- FILL mode: ride the dip back to EMA, or age out. ---
        if a.mode == "FILL":
            if held_qty <= 0:
                a.mode = "FLAT"
                a.fill_buys = 0
                continue
            if close * BPS >= a.ema20 * (BPS + FILLER_RISE_BPS):
                o = tranche_sell(state, sym)
                if o is not None:
                    orders.append(o)
                if state.value(sym, held_qty) <= TRANCHE:
                    a.mode = "FLAT"
                    a.fill_buys = 0
                continue
            if idx - a.fill_first_idx >= FILLER_AGE:
                orders.append(sell_order(state, sym, held_qty))
                a.mode = "FLAT"
                a.fill_buys = 0
                continue
            if a.fill_buys < FILLER_MAX and \
                    close * BPS <= a.ema20 * (BPS - FILLER_DIP_BPS):
                n = try_buy(sym, 100_000_000)
                if n > 0:
                    a.fill_buys += 1
            continue

        # --- FLAT: breakout entry, else filler / late-filler. ---
        if held_qty > 0:
            # Position without a mode (should not happen): exit it.
            a.mode = "EXIT"
            o = tranche_sell(state, sym)
            if o is not None:
                orders.append(o)
            continue
        if idx < a.cooldown_until:
            continue
        trail_high = a.trail_high(p["trail"])
        regime_ok = True
        if REGIME_MODE == 1:
            # EMA-200 needs real history to mean anything: no entries
            # before 200 bars (also the race window's cold start).
            regime_ok = len(a.closes) >= 200 and a.ema50 is not None and \
                a.ema200 is not None and a.ema50 > a.ema200
        elif REGIME_MODE == 2:
            regime_ok = len(a.closes) > 360 and close > a.closes[-361]
        if regime_ok and trail_high is not None and \
                close * BPS >= trail_high * (BPS + p["gap_bps"]):
            n = try_buy(sym, p["entry"])
            if n > 0:
                a.mode = "RIDE"
                a.entry_idx = idx
                a.peak = close
                a.last_buy_close = close
                a.ride_buys = 1
            continue
        filler_on = False
        if p["filler"]:
            if FILLER_MODE == 2:
                filler_on = idx >= LATE_START and \
                    TOTAL_FILLED[0] < LATE_TRADE_CAP
            elif FILLER_MODE == 1:
                filler_on = idx < LATE_START or \
                    TOTAL_FILLED[0] < LATE_TRADE_CAP
        if filler_on and a.ema20 is not None and \
                close * BPS <= a.ema20 * (BPS - FILLER_DIP_BPS):
            n = try_buy(sym, 100_000_000)
            if n > 0:
                a.mode = "FILL"
                a.fill_buys = 1
                a.fill_first_idx = idx
            continue
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)

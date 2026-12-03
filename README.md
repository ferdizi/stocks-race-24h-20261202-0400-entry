# STOCKS-2 — tokenized-stock trading bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/ferdizi/stocks-race-24h-20261202-0400-entry/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/ferdizi/stocks-race-24h-20261202-0400-entry/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

Long-only trend rider for the make.fun [stocks race](https://make.fun/bounty/stocks-race-24h-20261202-0400) (NVDAx / TSLAx on
Raydium CLMM, 1-minute bars). Buys the Q2-style grind early with full
size ($500, the 50% weight cap) on a trail-250 breakout confirmed by a
fast regime gate (EMA-20 > EMA-50), scales in while the ride climbs,
exits in $55 tranches on a 2% trailing stop or after 180 bars, and stays
flat through the Q4-style drop. A late filler (from bar 400, only while
fewer than 20 trades have filled) insures the 20-trade race guardrail.

## Results (dev window, kit grade-local)

- Net PnL **+$24.32** (S8 live entry: +$18.71), 34 trades, fees $3.04,
  max drawdown 0.67%, 0 rejected, l1 reproduced true.
- Net at 2x fees +$21.28 (still strongly positive).
- NVDA +$16.44 (1 buy), TSLA +$7.88 (3 buys).
- Warm walk-forward +$4.05/block, fresh +$2.69/block.
- Beats equal-weight buy-and-hold net (≈ +$1.30) ~19x.

## Run

Standard library only, Python 3.13:

```
python3 main.py
```

Speaks `agent-fun/bars-replay/v1` on stdin/stdout. Deterministic: no
clock, no network, no files outside the repository.

## Files

- `main.py` — the bot
- `vendor/makefun_bars.py` — the kit's bars-replay shim (byte-identical)
- `LICENSE` — MIT

See `DESIGN.md` (in the build worktree) for measurements, the rejected
high-frequency ideas, and the grid.

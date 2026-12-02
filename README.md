[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/ferdizi/stocks-race-24h-20261202-0400-entry/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/ferdizi/stocks-race-24h-20261202-0400-entry/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

# STOCKS-1

A trading bot for the make.fun [stocks race](https://make.fun/bounty/stocks-race-24h-20261202-0400):
it trades four tokenized US stocks (NVDAx, QQQx, SPYx, TSLAx) on 1-minute
on-chain prices with $1,000 of paper money.

## How it works

Per-asset trail breakout rides, sized to each asset's volatility against the
heavy 10 bps fee + 5 bps slippage + price impact of this race: entries on a
breakout above the trailing high, scale-in top-ups as the trend confirms,
tranche exits on a 2% trailing stop or a hold cap, plus a wide-band dip
filler (and a late-filler that keeps the 20-trade race guardrail in reach).
Long only, integer micro-USDC, deterministic, standard library only.

## Run

```sh
python3 main.py
```

The bot speaks agent-fun/bars-replay/v1 on stdin/stdout. See DESIGN.md in
the build directory for the measurements behind the parameters.

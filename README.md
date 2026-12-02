# btc-race-24h-bot

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/yyzasd/btc-race-24h-bot/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/yyzasd/btc-race-24h-bot/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

A BTC trend bot for the make.fun 24-hour race: a trend-confirmed core long in cbBTC with a wide trailing stop. It trades 1-minute Orca Whirlpool bars through the bars-replay/v1 protocol, in pure-stdlib Python with integer-only, deterministic logic.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=rma1sy1g&utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>

## Strategy

`main.py` speaks `agent-fun/bars-replay/v1` on stdin/stdout (one JSON line per
1-minute bar, one reply per batch) using the kit's Python shim, vendored
byte-identical under `vendor/`. It is long-only, holds a single cbBTC
position, and every order fills at the next bar's open with a 4 bps fee,
2 bps slippage and constant-product price impact, so a full round trip costs
roughly 26 bps.

Backtesting on the kit's dev window showed 1-minute bars are mostly noise
(1-bar return stdev ~7.5 bps) with only a faint short-term momentum (lag-1
autocorrelation ~+0.11) and a slow upward drift, and that fast trend-following
exits lose far more to whipsaw than they save. This race's guardrails need
only 1 trade and a maximum drawdown of 25% or less, so the bot is a pure
trend core with no scalp layer (small round trips would only burn fees here):

- **Core entry.** A long position entered in two stages once the trend
  confirms: half in when the 15-bar return tops +10 bps, scaled to 88% of
  equity when the 30-bar return tops +15 bps.
- **Core exit.** It stays long through the usual chop and only leaves on a
  very wide 500 bps trailing stop from the entry peak, which caps the damage
  of a real crash while almost never firing in ordinary trading. After a
  stop-out it re-enters only when the trend gate passes again.

Everything is integer arithmetic on the bars' own integer prices (no floats,
no clock, no randomness, no network), so two runs on the same data produce
the same orders byte for byte. Sizes are capped by the harness's own weight
room and minimum notional, read from `hello`, so an order is never sent that
the harness must refuse for cash or weight.

## Local validation

On the kit's frozen 24-hour dev window (1,440 bars) the bot scores
**+$30.20 net PnL with 2 trades and 1.72% maximum drawdown** (dev gate: PnL
above $0), measured with the kit's own grader. The same bot scores +$17.86
with 2 trades and 2.91% maximum drawdown on the 4-hour race's dev window, a
different period, so the trend core is not fitted to one window alone.

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot . --driver process
```

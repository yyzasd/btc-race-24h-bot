"""cbBTC trend trader for the make.fun 24-hour race.

The bot talks agent-fun/bars-replay/v1 (the kit's Python shim lives under
vendor/) and trades one asset, Coinbase Wrapped BTC, against USDC on
one-minute bars. It starts with 1,000 USDC of paper money and is long only:
a single position, no shorts, no leverage. An order decided on the bar that
closes at minute t fills at the next bar's open, paying a 4 bps fee, 2 bps
of modelled slippage and the constant-product price impact of its own size,
so a full round trip costs about 26 bps. That cost is the whole game: a
trade has to catch a move bigger than it, and 1-minute bars are mostly
noise (one-bar return stdev near 7.5 bps) with only a faint short-term
momentum (lag-1 autocorrelation near +0.11) plus a slow upward drift.

The shape that survives that noise is a slow trend core and nothing else.
This race asks for only one filled trade and a drawdown no deeper than 25%,
so there is no reason to pay for small round trips the way a race with a
trade-count guardrail would: every extra trade is pure cost. The bot
therefore buys in two steps once the trend confirms -- half the cash when
the 15-bar return clears +10 bps, up to 88% of equity when the 30-bar
return clears +15 bps -- then sits through the ordinary chop and only
leaves on a 500 bps trailing stop measured from the highest close since
entry. That stop is wide enough to almost never fire in normal trading and
narrow enough to cap a real crash. After a stop-out the bot waits ten bars
and needs the entry gate to pass again before it comes back.

All arithmetic is exact integer math on the bars' own integer prices: no
floats, no wall clock, no randomness, no network, no environment. Two runs
on the same bars therefore send the same orders byte for byte. Order sizes
are always capped by the harness's own weight room and minimum notional,
read from the hello message, so the bot never sends an order the harness
has to refuse for cash or weight. State only moves when a fill confirms
it, so a rejected order can never leave the books believing a trade
happened.
"""

import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
)
import makefun_bars

# Strategy numbers. bps means basis points: 10,000 bps is 100%.
FULL_WEIGHT_PCT = 88     # target weight of equity once the core is fully in
HALF_WEIGHT_PCT = 50     # first step: share of cash committed on entry
ENTRY1_BARS = 15         # first gate looks back this many bars ...
ENTRY1_BPS = 10          # ... and needs a return above this many bps
ENTRY2_BARS = 30         # second gate looks back this many bars ...
ENTRY2_BPS = 15          # ... and needs a return above this many bps
TRAIL_BPS = 500          # trailing stop: sell if the close falls this far off the peak
REENTRY_WAIT = 10        # bars to sit out after a stop-out before re-entering
SLIP_BPS = 100           # refuse any fill more than this far from the latest close
FIRST_BAR = 15           # earliest bar the core may enter on


class TrendBot:
    """A fill-driven state machine for one long cbBTC position.

    `mode` is flat, entering, long or exiting. It only moves when a fill
    arrives, never when an order is merely sent, so the books always match
    what the harness actually filled.
    """

    def __init__(self):
        self.symbol = None
        self.min_notional = 100_000_000
        self.closes = []            # close of every batch seen, by seq
        self.mode = "flat"
        self.stage = 0              # 0 = no core, 1 = half in, 2 = fully in
        self.peak = 0               # highest close since the core entry
        self.last_exit = -10 ** 9   # seq of the last stop-out
        self.pending = {}           # client_id -> (kind, info) of orders sent
        self.filled = 0
        self.rejected = 0

    def hello(self, state):
        msg = state.hello
        self.symbol = msg["symbols"][0]["symbol"]
        fees = msg.get("fees", {})
        if fees.get("min_notional_quote_units") is not None:
            self.min_notional = int(fees["min_notional_quote_units"])
        print(
            "[bot] symbol=%s capital=%s warmup=%d min_notional=%d"
            % (
                self.symbol,
                msg["capital"]["quote_units"],
                state.warmup_bars,
                self.min_notional,
            ),
            file=sys.stderr,
        )

    def apply_fills(self, batch):
        for fill in batch.get("fills", []):
            cid = fill.get("client_id")
            if cid is None or cid.startswith("_"):
                continue  # the harness's own flatten closes, not ours
            kind, info = self.pending.pop(cid, (None, None))
            if kind is None:
                continue
            if fill.get("status") != "filled":
                self.rejected += 1
                if kind == "core-buy":
                    self.mode = "flat"
                elif kind == "core-sell":
                    self.mode = "long"  # still holding: try the exit again
                # a refused scale-up leaves stage 1 alone: it retries
                continue
            self.filled += 1
            if kind == "core-buy":
                self.mode = "long"
                self.stage = info["stage"]
                self.peak = info["entry_close"]
            elif kind == "core-scale":
                self.mode = "long"
                self.stage = 2
                if info["entry_close"] > self.peak:
                    self.peak = info["entry_close"]
            elif kind == "core-sell":
                self.mode = "flat"
                self.stage = 0
                self.last_exit = info["seq"]

    def trend_up(self, k, bars, bps):
        """True when the close is up more than `bps` over the last `bars`
        bars. Exact integer cross-multiplication, no floats."""
        if k < bars:
            return False
        then = self.closes[k - bars]
        now = self.closes[k]
        return (now - then) * 10000 > bps * then

    def held_qty(self, state):
        pos = state.positions.get(self.symbol)
        return pos.qty if pos is not None else 0

    def buy(self, state, notional, kind, info):
        """Build a buy order capped by cash, weight room and the minimum
        notional. Returns None when no legal buy of that size fits."""
        room = state.weight_room(self.symbol)
        notional = min(notional, state.cash, room)
        if notional < self.min_notional:
            return None
        cid = state.client_id()
        self.pending[cid] = (kind, info)
        return {
            "side": "buy",
            "client_id": cid,
            "symbol": self.symbol,
            "notional_quote_units": notional,
            "max_slippage_bps": SLIP_BPS,
        }

    def sell_all(self, state, k):
        """One order selling the whole position. Returns None when empty."""
        qty = self.held_qty(state)
        if qty <= 0:
            self.mode = "flat"
            self.stage = 0
            return None
        cid = state.client_id()
        self.pending[cid] = ("core-sell", {"seq": k})
        self.mode = "exiting"
        return {
            "side": "sell",
            "client_id": cid,
            "symbol": self.symbol,
            "qty": qty,
            "max_slippage_bps": SLIP_BPS,
        }

    def batch(self, state, batch):
        self.apply_fills(batch)
        close = state.close(self.symbol)
        if close is None:
            return []
        self.closes.append(close)
        k = state.seq
        if state.warming_up:
            return []
        if close <= 0:
            # A degenerate bar (no usable price): keep the history aligned
            # but trade nothing on it.
            return []

        # Trailing stop first: track the peak while long, and leave on a
        # wide retracement from it. The sell waits for its fill to confirm
        # before the bot believes it is flat.
        if self.mode == "long" and close > self.peak:
            self.peak = close
        if self.mode == "long" and close * 10000 < self.peak * (10000 - TRAIL_BPS):
            order = self.sell_all(state, k)
            return [order] if order is not None else []

        # First step in: half the cash once the short trend confirms, after
        # the warm-up bars and the post-exit wait.
        if (
            self.mode == "flat"
            and self.stage == 0
            and k >= FIRST_BAR
            and k - self.last_exit >= REENTRY_WAIT
            and self.trend_up(k, ENTRY1_BARS, ENTRY1_BPS)
        ):
            order = self.buy(
                state,
                state.cash * HALF_WEIGHT_PCT // 100,
                "core-buy",
                {"stage": 1, "entry_close": close},
            )
            if order is not None:
                self.mode = "entering"
                return [order]

        # Second step: scale to the full target once the longer trend
        # confirms too, sized off the remaining room to the target weight.
        if self.mode == "long" and self.stage == 1 and self.trend_up(
            k, ENTRY2_BARS, ENTRY2_BPS
        ):
            room = state.equity * FULL_WEIGHT_PCT // 100 - state.value(
                self.symbol, self.held_qty(state)
            )
            order = self.buy(
                state,
                min(state.cash * 90 // 100, room),
                "core-scale",
                {"stage": 2, "entry_close": close},
            )
            if order is not None:
                return [order]

        return []

    def done(self, state, done):
        print(
            "[bot] done cash=%d equity=%d filled=%d rejected=%d"
            % (state.cash, state.equity, self.filled, self.rejected),
            file=sys.stderr,
        )


def main():
    bot = TrendBot()
    makefun_bars.run(bot.batch, on_hello=bot.hello, on_done=bot.done)


if __name__ == "__main__":
    main()

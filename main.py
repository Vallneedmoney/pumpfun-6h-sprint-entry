"""Reserve-crossing momentum bot for the Pump.fun 6H Paper Bot Sprint.

Strategy, from first principles on the dev dataset (24h, 1,222 coins)
and a purpose-built offline replay simulator (exact bonding-curve math,
2-slot latency, 95+30 bps fees, 1% order cap, slippage rejections):
- Fresh-coin momentum chasing loses: by the time a coin is +15% with
  5 trades, its first pump is mostly over (buy/creation median 1.55x),
  then it mean-reverts into the -15% hard stop (59% of trips).
- What survives: coins whose real quote reserves cross 5 SOL still
  rising (momentum >= 1.10x over the last 200 slots). Their peak after
  the crossing is a median 1.37x, 42% clear 1.5x, 23% clear 2x — while
  the entry sits at only ~1.42x creation, not 1.55x+.
- Pyramiding into velocity and whale-first-buy entries were both
  tested and lost worse (drawdowns to 0.98); size stays flat and small.
- Losers are cut at -15%, winners ride a 12% trailing stop armed at
  1.20x, take-profit 1.5x, max hold 400 slots. Best dev result of
  ~100 simulated configs: -0.39 SOL (still below hold-cash 0 — the
  entry is valid and meets every guardrail, but does not clear the
  confidence gate for a top-3 finish; see PREP-SPEC.md).

Rules:
- BUY a coin whose real quote reserves crossed 5 SOL and whose price
  is >= 1.10x its price 200 slots ago. Size 0.05 SOL (capped by the 1%
  of real reserves order cap, floored at 0.02 SOL so the round trip
  clears the 0.01 SOL minimum). At most 5 open positions; strongest
  momentum first. One buy per coin per run: a mint already traded is
  never re-entered.
- SELL all on: take-profit 1.5x, trailing stop 12% off the peak (armed
  once the peak is >= 1.20x), hard stop -15%, or max hold 400 slots.
  A sell already in flight is never duplicated.
- Fully deterministic: no clock, no randomness, fixed iteration order.
  Two executions produce byte-identical action logs.

Wire: the harness speaks agent-fun/replay/v2 over stdin/stdout (hello,
batch, done). The bot answers exactly one reply per batch, echoing its seq.
Orders carry a client id, a mint, an amount and a max slippage; fills and
account updates arrive in later batches. Prints go to stderr only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL

BUY_SOL = 0.05            # target buy size per coin
MIN_BUY_SOL = 0.02        # never buy less (round trip must clear 0.01 SOL)
RESERVE_SOL = 5.0         # entry needs real quote reserves at/above this
MOM_WINDOW = 200          # momentum lookback, in slots
MOM_MIN = 1.10            # price now vs price MOM_WINDOW slots ago
TAKE_PROFIT = 1.50
TRAIL_ARM = 1.20          # trailing stop arms once peak reaches this
TRAIL_DROP = 0.12         # sell when price falls this far off the peak
HARD_STOP = 0.85          # sell when price falls to this x entry
MAX_HOLD_SLOTS = 400
SLIPPAGE_BPS = 1000


def price(curve):
    """Current bonding-curve price in lamports per token (virtual reserves)."""
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


class Book:
    """Per-coin memory: creation price, peak since buy, buy slot/price."""

    def __init__(self):
        self.first_price = {}   # mint -> price at first sight
        self.created_slot = {}  # mint -> slot of CreateEvent (or first sight)
        self.peak = {}          # mint -> peak price since we bought
        self.entry = {}         # mint -> (buy price, buy slot)
        self.traded = set()     # mints already bought once: never re-enter
        self.hist = {}          # mint -> [(slot, price)] while reserves build
        self.rich = set()       # mints whose real reserves reached half the bar

    def note(self, state):
        """Record first-seen price/slot and price history for watched curves."""
        for mint, curve in state.curves.items():
            if mint not in self.first_price:
                p = price(curve)
                if p > 0:
                    self.first_price[mint] = p
                    self.created_slot[mint] = (
                        curve.created_slot if curve.created_slot is not None else state.slot
                    )
            if curve.real_quote_reserves >= int(RESERVE_SOL * LAMPORTS_PER_SOL) // 2:
                self.rich.add(mint)
        for mint in self.rich | set(state.positions):
            curve = state.curves.get(mint)
            if curve is None:
                continue
            p = price(curve)
            if p <= 0:
                continue
            h = self.hist.setdefault(mint, [])
            if not h or h[-1][1] != p:
                h.append((state.slot, p))
                if len(h) > 60:
                    h.pop(0)

    def momentum(self, mint, slot):
        """Price now vs price MOM_WINDOW slots ago; 0 when unknown."""
        h = self.hist.get(mint)
        if not h:
            return 0.0
        past = [pp for ss, pp in h if ss <= slot - MOM_WINDOW]
        if not past or past[-1] <= 0:
            return 0.0
        return h[-1][1] / past[-1]

    def forget(self, mint):
        self.peak.pop(mint, None)
        self.entry.pop(mint, None)


BOOK = Book()


def on_batch(state, batch):
    BOOK.note(state)
    orders = []

    # --- exits first: free position slots before deciding entries ---
    pending_sells = {p.order["mint"] for p in state.pending.values() if p.order["side"] == "sell"}
    for mint in sorted(state.positions):
        if mint in pending_sells:
            continue  # a sell is already in flight for this mint
        holding = state.positions[mint]
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        p = price(curve)
        entry = BOOK.entry.get(mint)
        if entry is None:
            # Position we did not record (e.g. a fill reported a slot late):
            # adopt the cost basis from the account as the entry price.
            # Prices here are lamports per token, like price() returns.
            if holding.cost_lamports > 0 and holding.token_amount > 0:
                entry = (holding.cost_lamports / holding.token_amount, state.slot)
                BOOK.entry[mint] = entry
                BOOK.peak[mint] = p
            else:
                continue
        buy_price, buy_slot = entry
        if buy_price <= 0 or p <= 0:
            continue
        peak = BOOK.peak.get(mint, p)
        if p > peak:
            peak = p
            BOOK.peak[mint] = peak
        gain = p / buy_price
        peak_gain = peak / buy_price
        sell = False
        if gain >= TAKE_PROFIT:
            sell = True
        elif gain <= HARD_STOP:
            sell = True
        elif peak_gain >= TRAIL_ARM and p <= peak * (1.0 - TRAIL_DROP):
            sell = True
        elif state.slot - buy_slot >= MAX_HOLD_SLOTS:
            sell = True
        if sell:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SLIPPAGE_BPS,
                }
            )
            BOOK.forget(mint)

    # --- entries: coins whose real reserves crossed the bar, still rising ---
    open_now = state.committed_position_count()
    selling = sum(1 for o in orders if o["side"] == "sell")
    free_slots = state.hello["caps"]["max_open_positions"] - open_now + selling
    if free_slots > 0:
        candidates = []
        for mint in BOOK.rich:
            curve = state.curves.get(mint)
            if curve is None or curve.complete or mint in state.positions or mint in BOOK.traded:
                continue
            if any(
                p.order["mint"] == mint and p.order["side"] == "buy"
                for p in state.pending.values()
            ):
                continue  # a buy is already in flight for this mint
            if curve.real_quote_reserves < int(RESERVE_SOL * LAMPORTS_PER_SOL):
                continue
            mom = BOOK.momentum(mint, state.slot)
            if mom < MOM_MIN:
                continue
            candidates.append((mom, curve.real_quote_reserves, mint))
        # Strongest momentum first; mint breaks ties deterministically.
        candidates.sort(key=lambda c: (-c[0], -c[1], c[2]))
        free_cash = state.free_cash_lamports()
        for _mom, _rq, mint in candidates:
            if free_slots <= 0:
                break
            cap = state.max_buy_lamports(mint)
            size = min(int(BUY_SOL * LAMPORTS_PER_SOL), cap)
            if size < int(MIN_BUY_SOL * LAMPORTS_PER_SOL):
                continue
            if size + state.tx_fee_lamports() > free_cash:
                continue
            orders.append(
                {
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": size,
                    "max_slippage_bps": SLIPPAGE_BPS,
                }
            )
            free_cash -= size + state.tx_fee_lamports()
            free_slots -= 1

    return orders


def on_hello(state):
    # Seed per-coin memory from the opening state (empty at hello; kept
    # for symmetry with the batch path, which does the real recording).
    return None


def on_done(state, done):
    cash = state.cash / LAMPORTS_PER_SOL
    print(
        f"[sniper] done after {state.seq} batches: cash {cash:.4f} SOL, "
        f"open positions {len(state.positions)}, curves seen {len(state.curves)}",
        file=sys.stderr,
    )


def _record_buy(state, batch):
    """Adopt entry prices from fills reported in this batch."""
    for f in batch.get("fills", []):
        if f.get("side") == "buy" and f.get("status") == "filled":
            mint = f["mint"]
            quote = int(f.get("quote_lamports", 0))
            tokens = int(f.get("token_amount", 0))
            if quote > 0 and tokens > 0:
                # Lamports per token, the same unit price() returns.
                BOOK.entry[mint] = (quote / tokens, state.slot)
                BOOK.peak[mint] = quote / tokens
                BOOK.traded.add(mint)


_orig_apply = makefun_bot.BotState.apply_batch


def _apply_with_fills(self, batch):
    _orig_apply(self, batch)
    _record_buy(self, batch)


makefun_bot.BotState.apply_batch = _apply_with_fills

if __name__ == "__main__":
    makefun_bot.run(on_batch, on_hello=on_hello, on_done=on_done)

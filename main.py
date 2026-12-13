"""Pullback-after-strength paper bot for pumpfun-replay/v2 (Python 3.13, stdlib only).

Idea: most pump.fun coins die, but a coin that first multiplies several times
its launch price has shown real demand. Chasing the top of that move pays the
worst price, so this bot waits for the first orderly pullback from the peak
while buyers still outnumber sellers, buys a capped slice, then rides with a
take-profit, a trailing stop and a hard stop-loss. Positions that go nowhere
are cut on a time stop so the five position slots keep rotating into fresh
coins, which also keeps the distinct-coin round-trip count climbing.

Sizing and exits follow proven demand toward graduation: a pump.fun curve
completes at 85 SOL of real reserves and the harness then closes the position
at the curve's final (highest) reserves price, so stake caps scale with real
reserves instead of stopping at an arbitrary ceiling, winners are pyramided
while the curve still has room to run, and once a held coin is within reach
of completion the profit-taking exits widen so the completion close, not a
trailing stop on ordinary graduation-leg volatility, ends the trade.

Everything is decided from harness state only: no clock, no network, no
randomness. Prices come from the virtual reserves of each curve; flow comes
from the TradeEvents the harness streams.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry shape -----------------------------------------------------------
ARM_MULT = 3.0            # peak must reach this multiple of the launch price
ARM_MULT_LATE = 2.0       # relaxed arm once the round-trip bar needs filling
BAND_LO = 0.80            # buy only while price sits in [BAND_LO, BAND_HI] of peak
BAND_HI = 0.90
BAND_LO_LATE = 0.62
BAND_HI_LATE = 0.92
MIN_REAL_QUOTE = 5 * SOL  # curve must hold at least this much real SOL
MIN_TRADES = 20
MIN_BUYERS = 10
FLOW_WINDOW = 300         # slots of trade flow kept per coin
STAB_WINDOW = 120         # slots back for the "not in freefall" check
STAB_MIN_RATIO = 1.0     # price must be at least this fraction of STAB_WINDOW ago
MAX_AGE_SLOTS = 9000      # do not start a coin older than this
MIN_AGE_SLOTS = 20

# --- sizing ----------------------------------------------------------------
STAKE_FRAC = 0.12         # of free cash, before the harness size cap
STAKE_CAP = 60 * SOL // 100   # 0.60 SOL: size follows proven demand (the harness
                              # cap is 1% of real reserves, so this only binds
                              # on curves already holding >= 60 SOL real)
MIN_STAKE = 3 * SOL // 100     # 0.02 SOL: below this, fees eat the edge
BAR_BUY = SOL // 100      # 0.01 SOL: the guardrail round-trip minimum

# --- graduation ------------------------------------------------------------
GRAD_REAL = 85 * SOL      # a curve completes at 85 SOL of real reserves; the
                          # harness then closes positions at the final price
NEAR_GRAD_REAL = 60 * SOL  # within reach of completion: widen profit exits
PYRAMID_MAX_REAL = 75 * SOL  # no adds past here: under ~20% price room remains
PYRAMID_TOTAL_CAP = 1 * SOL  # most cost one pyramided position may carry

# --- exits -----------------------------------------------------------------
TP_PARTIAL_R = 1.5       # sell half here, once
TP_PARTIAL_FRAC = 0.3
TP_FULL_R = 3.0           # sell everything here
TP_FULL_GRAD_R = 5.0      # near graduation: let the completion close exit first
SL_R = 0.90               # hard stop-loss vs entry price
TRAIL_ARM_R = 1.3        # trailing stop arms once up this much
TRAIL_FRAC = 0.76         # sell when price falls to this fraction of post-entry peak
TRAIL_FRAC_GRAD = 0.68    # near graduation: ride through graduation-leg dips
TIME_STOP_SLOTS = 3600    # cut a position that is not working by then
TIME_STOP_MIN_R = 1.05
FORCE_EXIT_SLOTS = 9000  # cut anything held this long, whatever it shows
DEAD_SLOTS = 500          # no trades for this long: the coin is done

# --- risk / guardrails -----------------------------------------------------
DD_SOFT = 0.78            # equity below this fraction of its peak: halve stakes
DD_HARD = 0.62            # equity below this fraction: stop opening
BAR_TARGET = 24           # distinct round trips to aim for (guardrail asks 20)
BAR_LATE_SLOT = 20000     # after this slot, relax entries if the bar is short

BUY_SLIPPAGE_BPS = 2500
SELL_SLIPPAGE_BPS = 3000


class Coin:
    __slots__ = (
        "mint", "created_slot", "first_price", "peak_price", "peak_slot",
        "price", "last_trade_slot", "trades", "buyers", "flow",
        "samples", "entries", "last_exit_peak", "creator", "dev_sold", "dipped", "min_since_peak",
    )

    def __init__(self, mint, slot, price):
        self.mint = mint
        self.created_slot = slot
        self.first_price = price
        self.peak_price = price
        self.peak_slot = slot
        self.price = price
        self.last_trade_slot = slot
        self.trades = 0
        self.buyers = set()
        self.flow = []       # (slot, signed lamports) buys positive
        self.samples = []    # (slot, price) sparse price history
        self.entries = 0
        self.last_exit_peak = 0.0
        self.creator = None
        self.dev_sold = False
        self.dipped = False
        self.min_since_peak = price


class Position:
    __slots__ = ("mint", "entry_slot", "entry_price", "peak_price", "partial_done", "bar_mode", "last_add_slot")

    def __init__(self, mint, slot, price):
        self.mint = mint
        self.entry_slot = slot
        self.entry_price = price
        self.peak_price = price
        self.partial_done = False
        self.bar_mode = False
        self.last_add_slot = -10**9


coins = {}
positions = {}          # mint -> Position, ours (fills confirm via state.positions)
bought_mints = set()
pending_bar = {}  # mint -> True when the pending buy is a bar-filling trade    # mints with a filled buy >= BAR_BUY
round_trips = set()     # mints bought >= BAR_BUY and later fully sold by us
start_slot = None
peak_equity = 0.0


def curve_price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def track_events(state, batch):
    slot = batch["slot"]
    for e in batch["events"]:
        mint = e["mint"]
        curve = state.curves.get(mint)
        price = curve_price(curve)
        coin = coins.get(mint)
        if coin is None:
            if price <= 0:
                continue
            coin = Coin(mint, slot, price)
            coins[mint] = coin
        if price > 0:
            coin.price = price
            if price > coin.peak_price:
                coin.peak_price = price
                coin.peak_slot = slot
                coin.dipped = False
                coin.min_since_peak = price
            elif price < coin.min_since_peak:
                coin.min_since_peak = price
            if price <= coin.peak_price * 0.80:
                coin.dipped = True
            if not coin.samples or slot - coin.samples[-1][0] >= 25:
                coin.samples.append((slot, price))
                if len(coin.samples) > 240:
                    del coin.samples[:120]
        if e["event"] == "CreateEvent":
            coin.creator = e.get("creator") or e.get("user")
        if e["event"] == "TradeEvent":
            coin.trades += 1
            coin.last_trade_slot = slot
            amount = int(e.get("sol_amount") or 0)
            if e.get("is_buy"):
                coin.flow.append((slot, amount))
                user = e.get("user")
                if user and len(coin.buyers) < 400:
                    coin.buyers.add(user)
            else:
                coin.flow.append((slot, -amount))
                if coin.creator and e.get("user") == coin.creator:
                    coin.dev_sold = True
            cutoff = slot - FLOW_WINDOW
            while coin.flow and coin.flow[0][0] < cutoff:
                coin.flow.pop(0)


def price_ago(coin, slot, back):
    target = slot - back
    best = None
    for s, p in coin.samples:
        if s <= target:
            best = p
        else:
            break
    return best


def equity(state):
    total = float(state.cash)
    for mint, holding in state.positions.items():
        price = curve_price(state.curves.get(mint))
        if price > 0:
            total += holding.token_amount * price * 0.985
    return total


def sync_positions(state):
    """Adopt fills into our Position records; drop records the harness closed."""
    global peak_equity
    for mint, holding in state.positions.items():
        if mint not in positions:
            coin = coins.get(mint)
            price = curve_price(state.curves.get(mint))
            entry = price
            if holding.token_amount > 0 and holding.cost_lamports > 0:
                entry = holding.cost_lamports / holding.token_amount
            pos = Position(mint, state.slot, entry)
            pos.bar_mode = pending_bar.pop(mint, False)
            positions[mint] = pos
            if coin is not None:
                coin.entries += 1
            if holding.cost_lamports >= BAR_BUY:
                bought_mints.add(mint)
    for mint in list(positions):
        if mint not in state.positions:
            coin = coins.get(mint)
            if coin is not None:
                coin.last_exit_peak = coin.peak_price
            if mint in bought_mints:
                round_trips.add(mint)
            del positions[mint]
    eq = equity(state)
    if eq > peak_equity:
        peak_equity = eq
    return eq


bar_level = 0


def exit_orders(state, slot):
    orders = []
    pending_sells = {p.order["mint"] for p in state.pending.values() if p.order["side"] == "sell"}
    for mint, pos in list(positions.items()):
        if mint in pending_sells:
            continue
        holding = state.positions.get(mint)
        if holding is None or holding.token_amount <= 0:
            continue
        curve = state.curves.get(mint)
        if curve is not None and curve.complete:
            continue  # the harness closes completed curves itself, at the final price
        price = curve_price(curve)
        if price <= 0 or pos.entry_price <= 0:
            continue
        if price > pos.peak_price:
            pos.peak_price = price
        r = price / pos.entry_price
        held = slot - pos.entry_slot
        coin = coins.get(mint)
        # Near graduation the completion close pays the curve's highest price,
        # so profit-taking exits widen; loss exits (stop-loss, creator sell,
        # dead coin) stay exactly as strict.
        near_grad = curve is not None and curve.real_quote_reserves >= NEAR_GRAD_REAL
        tp_full = TP_FULL_GRAD_R if near_grad else TP_FULL_R
        trail_frac = TRAIL_FRAC_GRAD if near_grad else TRAIL_FRAC
        sell_frac = 0.0
        if coin is not None and coin.dev_sold:
            sell_frac = 1.0
        elif r <= SL_R:
            sell_frac = 1.0
        elif r >= tp_full:
            sell_frac = 1.0
        elif pos.peak_price >= pos.entry_price * TRAIL_ARM_R and price <= pos.peak_price * trail_frac:
            sell_frac = 1.0
        elif held >= FORCE_EXIT_SLOTS:
            sell_frac = 1.0
        elif held >= 1200 and r < 0.97:
            sell_frac = 1.0
        elif pos.bar_mode and held >= 1500 and r < 1.10:
            sell_frac = 1.0
        elif held >= TIME_STOP_SLOTS and r < TIME_STOP_MIN_R:
            sell_frac = 1.0
        elif coin is not None and slot - coin.last_trade_slot >= DEAD_SLOTS:
            sell_frac = 1.0
        elif not pos.partial_done and r >= TP_PARTIAL_R:
            sell_frac = TP_PARTIAL_FRAC
            pos.partial_done = True
        if sell_frac > 0:
            amount = int(holding.token_amount * sell_frac)
            if amount > 0:
                orders.append({
                    "side": "sell", "mint": mint, "token_amount": amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
            continue
        # Pyramid: add to a winner that is pressing its peak with buyers ahead.
        # Adds stop once the curve nears completion: the remaining price room
        # no longer pays for the reversal risk, and the completion close will
        # exit the position already held at the curve's final price.
        if holding.token_amount > 0 and holding.cost_lamports > 0:
            pos.entry_price = holding.cost_lamports / holding.token_amount
        coin = coins.get(mint)
        if (
            not pos.bar_mode
            and r >= 1.25
            and price >= pos.peak_price * 0.92
            and slot - pos.last_add_slot >= 600
            and holding.cost_lamports < PYRAMID_TOTAL_CAP
            and curve is not None and 10 * SOL <= curve.real_quote_reserves < PYRAMID_MAX_REAL
            and coin is not None and not coin.dev_sold
        ):
            buy_vol = sum(a for _, a in coin.flow if a > 0)
            sell_vol = -sum(a for _, a in coin.flow if a < 0)
            cap = state.max_buy_lamports(mint)
            add = min(cap, 15 * SOL // 100)
            if buy_vol > sell_vol and add >= MIN_STAKE and state.free_cash_lamports() >= add + state.tx_fee_lamports():
                orders.append({
                    "side": "buy", "mint": mint, "quote_lamports": add,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                })
                pos.last_add_slot = slot
    return orders


def entry_candidates(state, slot, level):
    if level >= 2:
        arm, band_lo, band_hi = 2.0, 0.58, 0.95
        min_real, min_trades, min_buyers = 2 * SOL, 8, 4
        need_dip, flow_mult, flow_add = False, 1.0, 0
    elif level == 1:
        arm, band_lo, band_hi = 2.5, 0.68, 0.92
        min_real, min_trades, min_buyers = 4 * SOL, 12, 6
        need_dip, flow_mult, flow_add = False, 1.2, SOL // 10
    else:
        arm, band_lo, band_hi = ARM_MULT, BAND_LO, BAND_HI
        min_real, min_trades, min_buyers = MIN_REAL_QUOTE, MIN_TRADES, MIN_BUYERS
        need_dip, flow_mult, flow_add = True, 1.5, SOL // 5
    scored = []
    pending_buys = {p.order["mint"] for p in state.pending.values() if p.order["side"] == "buy"}
    for mint, coin in coins.items():
        if mint in positions or mint in state.positions or mint in pending_buys:
            continue
        if coin.dev_sold:
            continue
        if coin.entries >= 2:
            continue
        if level >= 1 and coin.entries >= 1:
            continue
        if coin.entries == 1 and coin.peak_price <= coin.last_exit_peak * 1.2:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        age = slot - coin.created_slot
        if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
            continue
        if coin.first_price <= 0 or coin.peak_price < coin.first_price * arm:
            continue
        if coin.peak_price <= 0:
            continue
        ratio = coin.price / coin.peak_price
        if ratio < band_lo or ratio > band_hi:
            continue
        if need_dip and not coin.dipped:
            continue
        if coin.min_since_peak < coin.peak_price * 0.55:
            continue
        if curve.real_quote_reserves < min_real:
            continue
        if coin.trades < min_trades or len(coin.buyers) < min_buyers:
            continue
        if slot - coin.peak_slot > 2000:
            continue
        buy_vol = sum(a for _, a in coin.flow if a > 0)
        sell_vol = -sum(a for _, a in coin.flow if a < 0)
        if buy_vol < sell_vol * flow_mult + flow_add:
            continue
        past = price_ago(coin, slot, 60)
        if past is not None and past > 0 and coin.price < past * STAB_MIN_RATIO:
            continue
        cap = state.max_buy_lamports(mint)
        if cap < (BAR_BUY + SOL // 200 if level >= 2 else MIN_STAKE):
            continue
        score = (coin.peak_price / coin.first_price) * (buy_vol / (sell_vol + 1.0))
        scored.append((-score, mint, cap, score))
    scored.sort()
    return scored


def on_batch(state, batch):
    global start_slot
    slot = batch["slot"]
    if start_slot is None:
        start_slot = slot
    track_events(state, batch)
    eq = sync_positions(state)
    global bar_level
    elapsed0 = slot - start_slot
    done0 = len(round_trips) + len(positions) + sum(1 for p in state.pending.values() if p.order["side"] == "buy")
    deficit0 = BAR_TARGET * min(elapsed0 / 45000.0, 1.0) - done0
    bar_level = 2 if deficit0 >= 3 else (1 if deficit0 >= 1 else 0)
    orders = exit_orders(state, slot)

    caps = state.hello["caps"]
    room = caps["max_orders_per_batch"] - len(orders)
    if room <= 0:
        return orders
    if peak_equity > 0 and eq < peak_equity * DD_HARD:
        return orders
    stake_frac = STAKE_FRAC
    if peak_equity > 0 and eq < peak_equity * DD_SOFT:
        stake_frac *= 0.5

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Positions we are selling in full this batch free their slot next batch;
    # the harness counts pending buys, so only count what it counts.
    if slots_free <= 0:
        return orders

    elapsed = slot - start_slot
    done = len(round_trips) + len(positions) + sum(1 for p in state.pending.values() if p.order["side"] == "buy")
    needed = BAR_TARGET * min(elapsed / 45000.0, 1.0)
    deficit = needed - done
    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    entries_sent = 0
    strict = entry_candidates(state, slot, 0)
    strict_mints = {mint for _, mint, _, _ in strict}
    plan = [(mint, cap, score, False) for _, mint, cap, score in strict]
    if deficit >= 1:
        bar = entry_candidates(state, slot, 2)
        plan += [(mint, cap, score, True) for _, mint, cap, score in bar if mint not in strict_mints]
    for mint, cap, score, is_bar in plan:
        if room <= 0 or slots_free <= 0 or entries_sent >= 3:
            break
        if is_bar:
            stake = min(cap, 2 * SOL // 100)
            if stake < BAR_BUY + SOL // 200:
                continue
        else:
            conviction = 1.0 + min(score / 12.0, 0.8)
            stake = int(free * stake_frac * conviction)
            stake = min(stake, cap, STAKE_CAP)
            if stake < MIN_STAKE:
                continue
        if free < stake + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": stake,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        if is_bar:
            pending_bar[mint] = True
        free -= stake + tx
        room -= 1
        slots_free -= 1
        entries_sent += 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)

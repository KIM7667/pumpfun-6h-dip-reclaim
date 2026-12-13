# Strategy notes

Bot: dip-and-reclaim pullback with winner pyramiding, for
`pumpfun-replay/v2` on `pumpfun-forward-6h` (10 SOL paper capital, 2-slot
latency, 5 open positions, 1% of real reserves per order).

## Signals (per coin, from streamed TradeEvents and curve reserves)

- Launch price, running peak price and the minimum since the peak.
- A "dipped" flag once price trades at or below 80% of the peak.
- Rolling 300-slot signed SOL flow (buys positive), distinct buyers,
  trade count, real SOL reserves, and a creator-sold flag.

## Entry (strict track)

- Peak >= 3.0x launch price, peak within the last 2,000 slots.
- Dipped, then reclaimed into 80-90% of the peak; the post-peak minimum
  stayed above 55% of the peak (broken coins are skipped).
- Buy flow >= 1.5x sell flow + 0.2 SOL over the flow window; price at or
  above its level 60 slots ago.
- Real reserves >= 5 SOL, >= 20 trades, >= 10 distinct buyers, creator
  has not sold, coin age 20-9,000 slots.

Stake: 12% of free cash scaled by flow conviction (up to +80%), capped
by the harness size cap and 0.35 SOL; minimum 0.03 SOL.

## Bar track

The guardrail asks for round trips of at least 0.01 SOL on at least 20
coins. The bot paces toward 24 by slot 45,000: when behind pace it adds
small 0.02 SOL trades on fresh coins under relaxed filters (2x arm,
58-95% band, 2 SOL reserves), tagged so they recycle out after 1,500
slots unless clearly working.

## Exits

- Stop-loss at 0.90x blended entry; immediate exit on a creator sell.
- Sell 30% at 1.5x; trailing stop at 76% of the post-entry peak once up
  30%; full take-profit at 3x.
- Early cut: still below 0.97x after 1,200 slots. Time stop at 3,600
  slots unless up 5%; force exit at 9,000 slots; dead-coin exit after
  500 slots without a trade.

## Pyramiding

A strict position up at least 25%, pressing within 8% of its peak with
buy flow ahead and at least 10 SOL of real reserves, gets one 0.15 SOL
add per 600 slots, up to 0.6 SOL total cost.

## Risk

Equity (cash plus positions marked at curve price) halves stakes below
78% of its peak and stops new entries below 62%, keeping max drawdown
well inside the 50% guardrail. Orders are never duplicated while a fill
is pending, and at most 3 entries go out per batch.

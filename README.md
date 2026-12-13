# Dip-and-Reclaim Pullback Bot

![bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)
![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/KIM7667/pumpfun-6h-dip-reclaim/rank.svg)
![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/KIM7667/pumpfun-6h-dip-reclaim/reward.svg)

A deterministic paper-trading bot for the make.fun pumpfun-replay bounty
[Pump.fun 6h Free Paper Replay: Top 10 Bots Share $2 (Dec 13)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750),
written in pure-stdlib Python 3.13 (`main.py` + the kit's vendored shim in
`vendor/makefun_bot.py`).

## Strategy

Most pump.fun coins die, but a coin that first multiplies several times its
launch price has shown real demand. Chasing the top of that move pays the
worst price, so the bot waits for a dip from the peak and a reclaim back
toward it while buyers still outnumber sellers, then buys a capped slice.

- Entry: peak at least 3x the launch price, a dip to 80% of the peak or
  below, then a reclaim into the 80-90% band with buy flow ahead of sell
  flow, at least 5 SOL of real reserves and a broad buyer base. Coins the
  creator has sold are never entered.
- Sizing: a fraction of free cash scaled by flow conviction, never above
  the harness size cap; winners pressing their peak are pyramided once
  they are up 25% with buyers still ahead.
- Exits: hard stop-loss, a partial take-profit, a trailing stop off the
  post-entry peak, an early cut for positions still under water after
  1,200 slots, time stops, and an immediate exit if the creator sells.
- Guardrails: small bar-filling trades on fresh coins keep the distinct
  round-trip count pacing ahead of the 20-coin minimum, and new entries
  stop if equity drawdown approaches the limit.

Everything is decided from harness state only: no clock, no network, no
randomness, so both graded executions produce the same action log.

See `STRATEGY.md` for the full parameter list.

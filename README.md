[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Vallneedmoney/pumpfun-6h-sprint-entry/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Vallneedmoney/pumpfun-6h-sprint-entry/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

# Pump.fun 6H Paper Bot Sprint — Reserve-Crossing Momentum Bot

Deterministic paper-trading bot for make.fun's `pumpfun-replay` template
(`pumpfun-forward-6h`, ranked by `net_pnl`). Paper money only — no real
funds traded. Entry for the [Pump.fun 6H Paper Bot Sprint](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8) bounty.

## Strategy

Built from first principles on the kit's dev dataset (24h, 1,222 coins)
plus a purpose-built offline replay simulator (exact bonding-curve math,
2-slot latency, 95+30 bps fees, 1% order cap, slippage rejections),
calibrated until it reproduced the kit's own `grade-local` result
(-0.60 SOL, 270 round trips, 26.7% win rate) almost exactly:

- Fresh-coin momentum chasing loses: by the time a coin is +15% with
  5 trades, its first pump is mostly over (buy/creation median 1.55x),
  then it mean-reverts into the -15% hard stop (59% of trips).
- What survives: coins whose real quote reserves cross **5 SOL** still
  rising (momentum ≥ 1.10x over the last 200 slots). Their peak after
  the crossing is a median 1.37x, 42% clear 1.5x, 23% clear 2x — while
  the entry sits at only ~1.42x creation, not 1.55x+.
- Pyramiding into velocity and whale-first-buy entries were both
  tested and lost worse (drawdowns to 0.98); size stays flat and small.

Rules (`main.py`, standard library only):

- **Buy** a coin whose real quote reserves crossed 5 SOL and whose price
  is ≥ 1.10x its price 200 slots ago. Size 0.05 SOL, capped by the 1% of
  real reserves order cap, floored at 0.02 SOL so the round trip clears
  the 0.01 SOL minimum. At most 5 open positions; strongest momentum
  first. One buy per coin per run — no re-entry after an exit.
- **Sell** all on: take-profit 1.5x, trailing stop 12% off the peak
  (armed once the peak is ≥ 1.20x), hard stop −15%, or max hold
  400 slots. A sell already in flight is never duplicated.
- Fully deterministic: no clock, no randomness, fixed iteration order.
  Two executions produce byte-identical action logs.

## Local result (dev window)

- Net PnL **−0.445 SOL** (kit `grade-local --driver process`,
  90% interval −0.705…−0.189 SOL), 153 round trips over 153 coins,
  win rate 31.4%, max drawdown 4.9%. Guardrails met. Two executions
  reproduce byte for byte (L1 regrade).
- Honest status: below hold-cash (0 SOL) — valid entry, but not
  plausibly top-3 on the dev board (rank 3 sits at +43.9 SOL).
  Negative in all four 6h sub-windows of the dev data, so no
  window-luck case either.

## Layout

- `main.py` — the entrypoint (root, as the kit requires).
- `vendor/makefun_bot.py` — the kit's `agent-fun/replay/v2` protocol shim
  (standard library only), copied from the kit's `sdk/python/`.

## Local grade

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --worktree
```

## License

MIT — see [LICENSE](LICENSE).

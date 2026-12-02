# Stocks Race 24h — entry v1

Long-biased core + dip top-ups. Python 3.13, standard library only.

## Idea

One-minute stock bars move a few bps while a round trip costs about 30 bps
(10 bps fee + 5 bps slippage each way, plus pool impact), so fast signals
lose money on the dev window — the house momentum, EMA-cross and
RSI-Bollinger baselines all finish negative. The money is in multi-hour
drift, so the core stays long and rarely trades.

- **Core ($800):** NVDAX $300, TSLAX $300, QQQX $100, SPYX $100, bought in
  two tranches — half on the first bar, half on a 15-minute dip of 15 bps or
  at bar 240. Core lots are never sold by the bot; the harness flattens
  them at the end.
- **Top-ups ($25 each, max 6 per symbol):** bought when the 15-minute
  return dips to −25 bps or worse, sold at +60 bps or after 240 bars.
  They clear the 20-trade guardrail at near-zero expected cost instead of
  churning the core.

## Dev window (exact replay of the fill model)

- Net PnL: **+$5.75**
- Filled trades: **48** (guardrail: min 20)
- Max drawdown: **1.6%** (guardrail: max 25%)
- All four symbols traded.

## Files

- `main.py` — the bot (entrypoint, `python3 -P -s main.py`).
- `vendor/makefun_bars.py` — the kit's bars-replay/v1 shim, byte-for-byte.
- `.makefun/freshness.json` — beacon root, created by `makefun init`.

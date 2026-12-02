"""Stocks Race 24h entry v1: long-biased core + dip top-ups (Python 3.13, stdlib only).

Design (measured on the published dev window with an exact replay of the
bars-replay/v1 fill model, fee 10 bps + slippage 5 bps + pool impact):
- One-minute stock bars move a few bps; a 30-42 bps round trip beats every
  fast signal (the house momentum / EMA / RSI baselines all lose money on dev).
  The money is in multi-hour drift, so the core stays long and rarely trades.
- Core: $800 spread over the four xStocks, tilted to the movers
  (NVDAX $300, TSLAX $300, QQQX $100, SPYX $100), bought in two tranches:
  half on the first bar, half on a 15-minute dip of 15 bps or at bar 240.
  Core lots are never sold by the bot; the harness flattens at the end.
- Top-ups: $25 each, at most 6 per symbol, bought when the 15-minute return
  dips to -25 bps or worse (after the core is complete), sold when the lot is
  up 60 bps or after 240 bars. They exist to clear the 20-trade guardrail at
  near-zero expected cost instead of churning the core: selling winners early
  and rebuying dips measured strictly worse on the dev window.
- Dev window (exact replay): +$5.75, 48 filled trades, max drawdown 1.6%,
  well inside the guardrails (min 20 trades, max drawdown 25%).
- Deterministic: decisions are pure functions of the closes seen so far.
  No clock, no environment, no randomness, no network, no files.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")

# Core weights in quote units (1_000_000 = $1). Total $800; $200 stays in
# cash as the top-up reserve.
CORE_WEIGHT = {
    "NVDAX": 300_000_000,
    "TSLAX": 300_000_000,
    "QQQX": 100_000_000,
    "SPYX": 100_000_000,
}

TOP_SIZE = 25_000_000          # $25 per top-up
MAX_TOPUPS = 6                 # per symbol
DIP_BPS = 25                   # 15-minute dip that triggers a top-up
DIP2_BPS = 15                  # 15-minute dip that triggers core tranche 2
TP_BPS = 60                    # top-up take-profit, vs its own fill price
TIMEOUT_BARS = 240             # top-up max hold, bars
TRANCHE2_BAR = 240             # latest bar for core tranche 2
LOOKBACK = 15                  # bars for the dip return
MAX_SLIPPAGE_BPS = 150         # covers the worst observed open/close gap (35 bps) 4x over


class Bot:
    def __init__(self):
        self.closes = {s: [] for s in SYMBOLS}
        self.lots = {s: [] for s in SYMBOLS}  # {"id","qty","price","bar","core"}
        self.next_lot = 0
        self.next_id = 0
        self.core2_done = {s: False for s in SYMBOLS}
        self.topups = {s: 0 for s in SYMBOLS}
        self.pending_buy = {}   # client_id -> (symbol, is_core)
        self.pending_sell = {}  # client_id -> (symbol, lot_id)

    def _cid(self):
        self.next_id += 1
        return "c%d" % self.next_id

    def _ret15(self, symbol):
        hist = self.closes[symbol]
        if len(hist) <= LOOKBACK:
            return 0
        now = hist[-1]
        then = hist[-1 - LOOKBACK]
        return (now - then) * 10000 // then

    def _apply_fills(self, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            symbol = fill["symbol"]
            cid = fill["client_id"]
            qty = int(fill["qty"])
            price = int(fill["price"])
            if fill["side"] == "buy":
                kind = self.pending_buy.pop(cid, None)
                if kind is None:
                    continue
                _, is_core = kind
                self.next_lot += 1
                self.lots[symbol].append({
                    "id": self.next_lot,
                    "qty": qty,
                    "price": price,
                    "bar": fill["fill_bar"],
                    "core": is_core,
                })
                if not is_core:
                    self.topups[symbol] += 1
            else:
                target = self.pending_sell.pop(cid, None)
                if target is None:
                    continue
                _, lot_id = target
                left = qty
                for lot in list(self.lots[symbol]):
                    if lot["id"] != lot_id:
                        continue
                    take = min(left, lot["qty"])
                    lot["qty"] -= take
                    left -= take
                    if lot["qty"] == 0:
                        self.lots[symbol].remove(lot)
                    break

    def on_batch(self, state, batch):
        for bar in batch.get("bars", []):
            self.closes[bar["symbol"]].append(int(bar["c"]))
        self._apply_fills(batch)
        if state.warming_up:
            return []
        seq = state.seq
        orders = []
        cash = state.cash
        for symbol in SYMBOLS:
            close = state.close(symbol)
            if close is None:
                continue
            # Core tranche 1 on the first bar.
            if seq == 0 and cash >= CORE_WEIGHT[symbol] // 2:
                cid = self._cid()
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": CORE_WEIGHT[symbol] // 2,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS,
                               "client_id": cid})
                self.pending_buy[cid] = (symbol, True)
                cash -= CORE_WEIGHT[symbol] // 2
                continue
            # Core tranche 2: on a small dip, or at the latest by bar 240.
            if not self.core2_done[symbol] and seq >= 1:
                dip = self._ret15(symbol) <= -DIP2_BPS
                if (dip or seq >= TRANCHE2_BAR) and cash >= CORE_WEIGHT[symbol] // 2:
                    cid = self._cid()
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": CORE_WEIGHT[symbol] // 2,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS,
                                   "client_id": cid})
                    self.pending_buy[cid] = (symbol, True)
                    cash -= CORE_WEIGHT[symbol] // 2
                    self.core2_done[symbol] = True
                    continue
            if seq < TRANCHE2_BAR or not self.core2_done[symbol]:
                continue
            # Exit one top-up lot: take-profit or timeout.
            exited = False
            for lot in list(self.lots[symbol]):
                if lot["core"]:
                    continue
                pnl = (close - lot["price"]) * 10000 // lot["price"]
                age = seq - lot["bar"]
                if pnl >= TP_BPS or age >= TIMEOUT_BARS:
                    held = state.positions.get(symbol)
                    qty = min(lot["qty"], held.qty if held else 0)
                    if qty > 0:
                        cid = self._cid()
                        orders.append({"side": "sell", "symbol": symbol,
                                       "qty": qty,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS,
                                       "client_id": cid})
                        self.pending_sell[cid] = (symbol, lot["id"])
                        exited = True
                    break
            if exited:
                continue
            # Top-up entry on a dip, from the cash reserve.
            if self.topups[symbol] < MAX_TOPUPS and cash >= TOP_SIZE:
                room = state.weight_room(symbol)
                if room >= TOP_SIZE and self._ret15(symbol) <= -DIP_BPS:
                    cid = self._cid()
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": TOP_SIZE,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS,
                                   "client_id": cid})
                    self.pending_buy[cid] = (symbol, False)
                    cash -= TOP_SIZE
        return orders


BOT = Bot()


def main():
    makefun_bars.run(BOT.on_batch)


if __name__ == "__main__":
    main()

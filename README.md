# 🪙 Crypto Funding-Rate / Basis Carry Monitor

A perpetual swap never expires, so it's tethered to spot by a **funding rate**
paid between longs and shorts every 8 hours. That funding is a market-neutral
carry: hold spot and short the perp (or the reverse) and you collect the stream
while the price risk cancels out. This app **detects that carry across venues,
costs it honestly after fees, gates it against depeg/exploit risk, and backtests
it against just holding the coin.**

> ⚠️ **Educational project, not financial advice.**

---

## The honest result, up front

Two things this is built to refuse to hide:

1. **Net, never gross.** A 33% headline funding APR is *not* a 33% trade. After
   four lots of taker fees to get in and out, slippage, and (on the short-spot
   side) borrow, the edge shrinks — and a lot of "positive funding" venues land
   on **SKIP** because costs eat the whole thing.
2. **Market-neutral means boring.** In the bundled backtest the carry returns
   **~1.20× (≈20% APR on a 2× book)** while buy-and-hold returns **~1.73×** over
   the same run. The carry *underperforms* the bull market — on purpose. It has
   no directional risk, and almost all of its P&L is funding collected
   (**≈$28k**) minus fees (**≈$7.7k**), with basis P&L landing near **$0**. If a
   delta-neutral carry ever *beats* a raging bull, the backtest is lying to you.

---

## What it does

- **Cross-venue board** — ranks every venue by **net APR after fees**, picks the
  side you'd actually trade (long-spot/short-perp when funding's positive, the
  reverse when it's negative), and labels each `ENTER` / `HOLD` / `SKIP`.
- **Risk gate** — paste recent headlines; a classifier flags
  `safe` / `elevated` / `danger` for the events that actually break a carry
  (depeg, exchange insolvency, withdrawal halt, exploit, liquidation cascade). A
  `danger` verdict **vetoes** the trade regardless of how rich the funding is.
- **Sizing** — turns the best net edge into a delta-neutral notional under
  leverage and capital-fraction limits, with the expected dollar carry.
- **Backtest** — replays the carry over a funding+price history, collecting
  funding each settlement and paying taker fees on every entry/exit, versus HODL.
- **Liquidation stress** — shocks the short perp leg and shows when a squeeze
  blows through margin *before* the basis converges — the carry's real tail risk.

---

## How it stays honest

- **Net carry, costed four ways.** Funding is annualised then charged for taker
  fees (both legs, in and out), slippage, and borrow on the short-spot side.
- **Basis P&L can't be farmed.** In the synthetic history the basis is a small,
  mean-zero process *independent* of the funding sign, so a delta-neutral book's
  basis P&L nets to ≈0 instead of secretly trading mean-reversion. The money has
  to come from funding minus costs.
- **Hysteresis, not churn.** The backtest enters above a funding band and exits
  below it, so it doesn't flip-flop on noise and rack up phantom fees.
- **The short leg is not risk-free.** The stress test is there precisely because
  "market-neutral" is only true while both legs survive.

---

## Project structure

```
09-crypto-funding-arb/
├── app.py                # Streamlit UI: board, gate, sizing, backtest, stress
├── requirements.txt
├── .env.example          # optional ANTHROPIC_API_KEY for the LLM gate
├── smoke_test.py         # offline end-to-end check (synthetic data)
├── Dockerfile
└── fundingarb/
    ├── feeds.py          # synthetic board + ccxt live funding board
    ├── carry.py          # funding→APR, net-carry-after-fees, sizing
    ├── risk_gate.py      # depeg/exploit gate (heuristic + Claude backends)
    └── backtest.py       # funding+price replay vs HODL + liquidation stress
```

---

## Run it locally

```bash
cd 09-crypto-funding-arb

python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS/Linux

pip install -r requirements.txt

python smoke_test.py            # offline sanity check (no internet, no keys)
streamlit run app.py            # UI at http://localhost:8501
```

Leave the source on **Demo (synthetic)** for a guaranteed first run, then switch
to **Live (ccxt)** to pull real funding rates (`BTC/USDT`, `ETH/USDT`). No
exchange API keys are needed — funding and mark prices are public.

---

## The risk gate (offline by default)

The gate has two backends behind one interface:

- **Heuristic** (default): a transparent keyword scan over the headlines. No key,
  no network, deterministic — which is what keeps the demo free-tier-hostable and
  the smoke test reproducible.
- **Claude** (optional): set `ANTHROPIC_API_KEY` and the gate uses Claude with
  schema-validated, evidence-cited verdicts. Falls back to caution on any API
  error, never inventing a veto it can't justify.

```bash
cp .env.example .env       # then add your key, or leave it blank to stay offline
```

---

## Use it from code

```python
from fundingarb.feeds import make_synthetic_board
from fundingarb.carry import CarryOpportunity, size_trade
from fundingarb.risk_gate import make_gate
from fundingarb.backtest import make_synthetic_history, run_backtest

# Cross-venue board, costed net of fees
quotes = make_synthetic_board("BTC", seed=7)
opps = sorted(
    (CarryOpportunity(q.venue, q.symbol, q.spot, q.perp, q.funding_rate,
                      fee_bps=4, slippage_bps=2, holding_days=30) for q in quotes),
    key=lambda o: o.net_apr, reverse=True,
)
best = opps[0]
print(best.venue, f"{best.net_apr:.1%} net APR", best.signal)

# Gate it, then size it
gate = make_gate("heuristic")                       # or "llm" / "auto"
if not gate.classify(["funding turns positive on BTC perps"]).veto:
    print(size_trade(100_000, best, max_leverage=3))

# Backtest vs HODL
res = run_backtest(make_synthetic_history(seed=3), capital=100_000)
print(res.summary)
```

---

## Hosting (free, no card)

- **Streamlit Community Cloud** — point it at `app.py`; copy `requirements.txt`
  to the repo root if the app lives in this subfolder.
- **Hugging Face Spaces** (Streamlit SDK) — same app, free tier.
- **Docker** (`Dockerfile` included) — reads `$PORT`, runs on Render/Railway/Fly.

Everything runs on synthetic data with zero keys, so the default demo is free to
host. The ccxt and Claude paths are strictly opt-in.

---

## Relationship to the rest of the repo

This is project **#09** in `../project-specs/`. It shares the cost-honest,
anti-overfit philosophy of the **#08 backtesting framework** and reuses the same
dual-backend (heuristic + Claude) gate pattern as the **#01 pairs-trading** LLM
regime gate.

## Honest limitations

- The backtest runs on a synthetic funding+price path; swap in a real history
  with the same `spot / perp / funding` columns and it works unchanged.
- One symbol at a time; a real desk monitors a whole universe and nets margin
  across venues.
- Funding is highest exactly when tail risk is highest (the carry is short
  volatility) — the gate mitigates this but cannot eliminate it.
- The liquidation model is a single-shock approximation, not a full margin engine.
- Past funding doesn't predict future funding.

## License
MIT — do whatever you like, no warranty.

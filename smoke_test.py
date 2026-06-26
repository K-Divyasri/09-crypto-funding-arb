"""End-to-end offline check — no internet, no API keys.

    python smoke_test.py

Exercises the whole pipeline on synthetic data: build a cross-venue board, cost
the carry, run the risk gate (heuristic), size a trade, run the backtest, and
fire the liquidation-stress scenario. Asserts the numbers are aligned and sane.
"""

from fundingarb.backtest import (liquidation_stress, make_synthetic_history,
                                 run_backtest)
from fundingarb.carry import CarryOpportunity, funding_to_apr, size_trade
from fundingarb.feeds import make_synthetic_board
from fundingarb.risk_gate import make_gate


def main() -> None:
    # --- 1. Board + carry math ------------------------------------------- #
    quotes = make_synthetic_board("BTC", seed=7)
    assert len(quotes) >= 3, "expected a multi-venue board"

    opps = [
        CarryOpportunity(q.venue, q.symbol, q.spot, q.perp, q.funding_rate,
                         fee_bps=4.0, slippage_bps=2.0, holding_days=30.0)
        for q in quotes
    ]
    opps.sort(key=lambda o: o.net_apr, reverse=True)
    best = opps[0]
    print("=== Net carry board (BTC) ===")
    for o in opps:
        print(f"  {o.venue:8s}  funding/8h={o.funding_rate*1e4:+6.2f}bp  "
              f"gross={o.funding_apr:+7.1%}  net={o.net_apr:+7.1%}  {o.signal}")

    # Net APR must be strictly below gross once costs bite.
    assert best.net_apr < best.funding_apr + 1e-9, "net should not exceed gross"
    assert funding_to_apr(0.0001, 8.0) > 0, "annualisation sign wrong"

    # --- 2. Risk gate (heuristic, offline) ------------------------------- #
    gate = make_gate("heuristic")
    safe = gate.classify(["BTC perps trade at a premium", "open interest rises"])
    danger = gate.classify(["USDC depeg fears spread", "Exchange halts withdrawals"])
    print(f"\nRisk gate - safe: {safe.risk_level}, danger: {danger.risk_level} "
          f"(veto={danger.veto})")
    assert safe.risk_level == "safe"
    assert danger.risk_level == "danger" and danger.veto, "depeg/halt must veto"

    # --- 3. Sizing ------------------------------------------------------- #
    sizing = size_trade(100_000.0, best, max_leverage=3.0)
    print(f"\nSizing best ({best.venue}): {sizing}")
    assert sizing["notional"] >= 0.0

    # --- 4. Backtest ----------------------------------------------------- #
    hist = make_synthetic_history(n_intervals=365 * 3, seed=3)
    res = run_backtest(hist, capital=100_000.0, notional_mult=2.0, fee_bps=4.0)
    print("\n=== Backtest summary ===")
    for k, v in res.summary.items():
        print(f"  {k:20s} {v}")
    assert len(res.equity) == len(hist), "equity length mismatch"
    assert res.fees_paid >= 0.0, "fees can't be negative"
    assert abs(res.equity.iloc[0] - 1.0) < 0.05, "equity should start near 1x"
    assert res.summary["intervals"] == len(hist)

    # --- 5. Liquidation stress ------------------------------------------ #
    stress = liquidation_stress(capital=100_000.0, notional_mult=2.0,
                                perp_shock=0.30)
    print(f"\nLiquidation stress @30% shock: liquidated={stress['liquidated']}, "
          f"loss=${stress['short_leg_loss']:,.0f}")
    assert "liquidated" in stress

    print("\nAll smoke-test assertions passed. [OK]")


if __name__ == "__main__":
    main()

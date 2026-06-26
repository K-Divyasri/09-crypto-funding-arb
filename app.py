"""Streamlit dashboard for the funding-rate carry monitor.

    streamlit run app.py

A live (or synthetic) cross-venue funding board, ranked by *net* carry after
fees; a sizing panel; the depeg/exploit risk gate; and a historical backtest
versus HODL with a liquidation-stress check.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from fundingarb.backtest import (liquidation_stress, make_synthetic_history,
                                 run_backtest)
from fundingarb.carry import CarryOpportunity, size_trade
from fundingarb.feeds import make_synthetic_board
from fundingarb.risk_gate import make_gate

st.set_page_config(page_title="Funding Carry Monitor", page_icon="🪙", layout="wide")
st.title("🪙 Crypto Funding-Rate / Basis Carry Monitor")
st.caption(
    "Funding pays a market-neutral carry — but only after fees, and only until "
    "something depegs. This shows the net edge, sizes it, and gates it. "
    "Educational, not financial advice."
)

with st.sidebar:
    st.header("Board")
    source = st.radio("Source", ["Demo (synthetic)", "Live (ccxt)"], index=0)
    if source == "Live (ccxt)":
        symbol = st.text_input("Symbol", "BTC/USDT").strip().upper()
    else:
        symbol = st.text_input("Symbol", "BTC").strip().upper()
        seed = st.number_input("Random seed", 0, 9999, 7)
        spot_px = st.number_input("Demo spot price", 100.0, 1_000_000.0, 65_000.0)

    st.header("Cost assumptions")
    fee_bps = st.slider("Taker fee (bp / fill)", 0.0, 10.0, 4.0, 0.5)
    slippage_bps = st.slider("Slippage (bp / fill)", 0.0, 10.0, 2.0, 0.5)
    borrow_apr = st.slider("Spot borrow APR (short-spot side)", 0.0, 0.30, 0.05, 0.01)
    holding_days = st.slider("Expected holding (days)", 1, 180, 30)

    st.header("Account")
    capital = st.number_input("Capital ($)", 1_000.0, 10_000_000.0, 100_000.0,
                              step=1_000.0)

    st.header("Risk gate")
    gate_mode = st.selectbox("Backend", ["auto", "heuristic", "llm"], index=0,
                             help="auto uses Claude if ANTHROPIC_API_KEY is set, "
                                  "else the offline keyword heuristic.")


@st.cache_data(show_spinner=False)
def _board(source, symbol, **kw):
    if source == "Live (ccxt)":
        from fundingarb.feeds import load_ccxt_board
        return load_ccxt_board(symbol)
    return make_synthetic_board(symbol, seed=kw["seed"], spot=kw["spot"])


# --------------------------------------------------------------------------- #
# Load the board
# --------------------------------------------------------------------------- #
try:
    if source == "Live (ccxt)":
        quotes = _board(source, symbol)
    else:
        quotes = _board(source, symbol, seed=int(seed), spot=float(spot_px))
except Exception as exc:  # noqa: BLE001
    st.error(f"Could not load the board: {exc}")
    st.stop()

opps = [
    CarryOpportunity(
        venue=q.venue, symbol=q.symbol, spot=q.spot, perp=q.perp,
        funding_rate=q.funding_rate, interval_hours=8.0,
        fee_bps=fee_bps, slippage_bps=slippage_bps,
        borrow_apr=borrow_apr, holding_days=float(holding_days),
    )
    for q in quotes
]
opps.sort(key=lambda o: o.net_apr, reverse=True)

# --------------------------------------------------------------------------- #
# Board table
# --------------------------------------------------------------------------- #
st.subheader(f"📊 Net carry board — {symbol}")
st.caption(
    "Ranked by **net APR after fees, slippage and borrow** — not the gross "
    "funding headline. ENTER needs a real edge (≥ 3% net); HOLD is thin; SKIP "
    "is gross-positive but eaten by costs."
)

rows = []
for o in opps:
    rows.append({
        "Venue": o.venue,
        "Spot": round(o.spot, 2),
        "Perp": round(o.perp, 2),
        "Basis (bp)": round(o.basis * 1e4, 1),
        "Funding / 8h (bp)": round(o.funding_rate * 1e4, 2),
        "Gross APR": f"{o.funding_apr:.1%}",
        "Net APR": f"{o.net_apr:.1%}",
        "Direction": "long spot / short perp" if o.direction == "long_spot_short_perp"
                     else "short spot / long perp",
        "Signal": o.signal,
    })
board_df = pd.DataFrame(rows)
st.dataframe(board_df, use_container_width=True, hide_index=True)

best = opps[0]
c1, c2, c3 = st.columns(3)
c1.metric("Best venue", best.venue, best.signal)
c2.metric("Best net APR", f"{best.net_apr:.1%}",
          f"gross {best.funding_apr:.1%}")
c3.metric("Cost drag", f"{(best.funding_apr - best.net_apr) if best.net_apr else 0:.1%}",
          "fees + slippage + borrow", delta_color="inverse")

# --------------------------------------------------------------------------- #
# Risk gate
# --------------------------------------------------------------------------- #
st.subheader("🛡️ Risk gate")
st.caption(
    "The carry's real risk isn't a thin number — it's the depeg/exploit/insolvency "
    "event that strands the trade. Paste recent headlines (one per line) and the "
    "gate classifies the danger before you size anything."
)
default_news = (
    "BTC funding turns positive as perps trade at a premium\n"
    "Exchange reports record open interest in BTC perpetuals\n"
    "Analysts note basis widening across major venues"
)
news = st.text_area("Recent headlines", default_news, height=120)
headlines = [ln.strip() for ln in news.splitlines() if ln.strip()]

gate = make_gate(gate_mode)
verdict = gate.classify(headlines)

badge = {"safe": "🟢 SAFE", "elevated": "🟡 ELEVATED", "danger": "🔴 DANGER",
         "none": "⚪ no headlines"}.get(verdict.risk_level, verdict.risk_level)
gc1, gc2 = st.columns([1, 2])
gc1.metric("Risk level", badge, f"{verdict.confidence:.0%} conf · {verdict.source}")
with gc2:
    if verdict.evidence:
        st.write("**Evidence:**")
        for e in verdict.evidence:
            st.write(f"- {e}")
    else:
        st.write("No risk keywords matched in the headlines.")

if verdict.veto:
    st.error("Gate VETO — danger risk above conviction threshold. No trade.")

# --------------------------------------------------------------------------- #
# Sizing
# --------------------------------------------------------------------------- #
st.subheader("📐 Size the trade (best venue)")
max_lev = st.slider("Max leverage per leg", 1.0, 10.0, 3.0, 0.5)
sizing = size_trade(capital, best, max_leverage=max_lev)

if verdict.veto:
    st.warning("Sizing suppressed: the risk gate vetoed this trade.")
elif sizing["notional"] == 0:
    st.info(f"No size — {sizing['reason']} on the best venue.")
else:
    s1, s2, s3 = st.columns(3)
    s1.metric("Notional / leg", f"${sizing['notional']:,.0f}")
    s2.metric("Expected carry", f"${sizing['expected_carry']:,.0f}",
              f"over {holding_days}d")
    s3.metric("Net APR", f"{sizing['net_apr']:.1%}", sizing["direction"])

st.divider()

# --------------------------------------------------------------------------- #
# Backtest
# --------------------------------------------------------------------------- #
st.subheader("⏪ Backtest — carry vs HODL")
st.caption(
    "Replays a delta-neutral carry over a synthetic funding+price history, "
    "collecting funding each settlement and paying taker fees on every entry and "
    "exit. The honest question: did the funding survive the costs?"
)

bc1, bc2, bc3 = st.columns(3)
bt_seed = bc1.number_input("History seed", 0, 9999, 3)
bt_years = bc2.slider("Years", 1, 5, 3)
bt_notional_mult = bc3.slider("Notional × capital / leg", 1.0, 5.0, 2.0, 0.5)

hist = make_synthetic_history(n_intervals=int(bt_years * 365 * 3), seed=int(bt_seed))
res = run_backtest(hist, capital=capital, notional_mult=bt_notional_mult,
                   fee_bps=fee_bps)

fig = go.Figure()
fig.add_trace(go.Scatter(x=res.equity.index, y=res.equity.values,
                         name="Carry (delta-neutral)", line=dict(color="#2E86DE")))
fig.add_trace(go.Scatter(x=res.hodl.index, y=res.hodl.values,
                         name="HODL spot", line=dict(color="#999", dash="dash")))
fig.update_layout(height=420, yaxis_title="Equity (× start)",
                  xaxis_title="funding interval", legend=dict(orientation="h"))
st.plotly_chart(fig, use_container_width=True)

m = res.summary
r1, r2, r3, r4 = st.columns(4)
r1.metric("Carry final", f"{m['final_carry_x']:.3f}×", f"{m['realised_apr']:.1%} APR")
r2.metric("HODL final", f"{m['final_hodl_x']:.3f}×")
r3.metric("Funding collected", f"${m['funding_collected']:,.0f}")
r4.metric("Fees paid", f"${m['fees_paid']:,.0f}", delta_color="inverse")
st.caption(
    f"Basis P&L over the run: ${m['basis_pnl']:,.0f} · round trips: {m['n_trades']}. "
    "Note the carry curve is *flat and boring* next to HODL's swings — that's the "
    "point: it's market-neutral, not a leveraged bet on price."
)

# --------------------------------------------------------------------------- #
# Liquidation stress
# --------------------------------------------------------------------------- #
st.subheader("💥 Liquidation stress (the short leg)")
shock = st.slider("Perp up-shock", 0.05, 0.80, 0.30, 0.05,
                  help="A fast squeeze against the short perp before the basis "
                       "converges.")
stress = liquidation_stress(capital=capital, notional_mult=bt_notional_mult,
                            perp_shock=shock)
if stress["liquidated"]:
    st.error(
        f"🔴 LIQUIDATED at a {shock:.0%} shock — short leg loss "
        f"${stress['short_leg_loss']:,.0f} ({stress['loss_vs_capital']:.0%} of "
        f"capital) exceeds posted margin ${stress['posted_margin']:,.0f}. "
        f"{stress['note']}"
    )
else:
    st.success(
        f"🟢 Survives a {shock:.0%} shock — loss ${stress['short_leg_loss']:,.0f} "
        f"vs margin ${stress['posted_margin']:,.0f}. {stress['note']}"
    )

st.divider()
st.caption(
    "Synthetic data by default; the ccxt source pulls public funding rates live. "
    "Costs are modeled, not hidden — see ../project-specs/09-crypto-funding-arb.md."
)

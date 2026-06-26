"""Replay the carry trade over a funding + price history and cost it honestly.

What we're testing is narrow and specific: if you ran the delta-neutral carry
(long spot / short perp) over this period, collecting funding every settlement
and marking the basis to market, what did you actually keep *after fees* — and
how does that compare to just holding spot (HODL)?

Two things this deliberately does not do:

  * Pretend the funding stream is free money. Every entry and exit pays taker
    fees on both legs; while positioned you earn funding but also wear the
    basis P&L (which is what makes the trade *converge*, for better or worse).
  * Pretend the short leg is risk-free. ``liquidation_stress`` shocks the perp
    and shows what a margin wipe-out on the short does to the "market-neutral"
    book — the scenario that turns a steady carry into a tail loss.

Everything runs on a synthetic funding+price path by default so the backtest is
reproducible offline; swap in a real history with the same column shape and it
works unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .carry import DEFAULT_FUNDING_INTERVAL_H, periods_per_year


def make_synthetic_history(n_intervals: int = 365 * 3, seed: int = 3,
                           s0: float = 60_000.0,
                           interval_hours: float = DEFAULT_FUNDING_INTERVAL_H
                           ) -> pd.DataFrame:
    """A funding + spot + perp path, one row per funding settlement.

    Calibrated to be *honest*, not flattering:

      * Spot is a volatile GBM (this is what HODL rides up and down).
      * Funding mean-reverts around a small positive level (~1 bp / 8h, i.e. the
        real carry you collect), dipping negative now and then.
      * The basis is a *separate*, small, mean-zero process — perps wobble a few
        bp around spot. Crucially it's independent of the funding sign, so a
        delta-neutral book's basis P&L nets to roughly zero over time instead of
        magically harvesting mean reversion. The money has to come from funding
        minus costs, which is the point.
    """
    rng = np.random.default_rng(seed)
    ppy = periods_per_year(interval_hours)
    dt = 1.0 / ppy

    mu, sigma = 0.10, 0.65            # annual drift / vol for crypto spot
    spot_ret = (mu - 0.5 * sigma**2) * dt + sigma * np.sqrt(dt) * rng.normal(size=n_intervals)
    spot = s0 * np.exp(np.cumsum(spot_ret))

    # Funding: mean-reverting around +1 bp / 8h (~11% APR), occasionally negative.
    funding = np.empty(n_intervals)
    f_mean, f_kappa, f_vol = 0.0001, 0.08, 0.00004
    funding[0] = f_mean
    for t in range(1, n_intervals):
        funding[t] = funding[t - 1] + f_kappa * (f_mean - funding[t - 1]) + f_vol * rng.normal()

    # Basis: small, mean-zero, independent of funding -> zero-mean carry P&L.
    basis = np.empty(n_intervals)
    b_kappa, b_vol = 0.20, 0.0004     # stationary std ~ 9 bp
    basis[0] = 0.0
    for t in range(1, n_intervals):
        basis[t] = basis[t - 1] * (1 - b_kappa) + b_vol * rng.normal()
    perp = spot * (1.0 + basis)

    idx = pd.RangeIndex(n_intervals, name="interval")
    return pd.DataFrame({"spot": spot, "perp": perp, "funding": funding}, index=idx)


@dataclass
class BacktestResult:
    equity: pd.Series           # carry strategy equity (x start capital)
    hodl: pd.Series             # buy-and-hold spot, same start capital
    funding_collected: float    # gross funding $ over the run
    fees_paid: float            # total taker fees $
    basis_pnl: float            # $ from basis convergence (can be +/-)
    net_pnl: float              # final carry P&L $
    n_trades: int               # number of round trips taken
    summary: dict


def run_backtest(history: pd.DataFrame, capital: float = 100_000.0,
                 notional_mult: float = 2.0,
                 fee_bps: float = 4.0,
                 interval_hours: float = DEFAULT_FUNDING_INTERVAL_H,
                 enter_band: float = 0.00005,
                 exit_band: float = 0.0) -> BacktestResult:
    """Replay the canonical positive-funding carry (long spot / short perp).

    Strategy with hysteresis to avoid churning on funding noise: open the
    delta-neutral book when funding rises above ``enter_band`` per interval, and
    flatten it when funding falls below ``exit_band`` (i.e. you'd be paying to
    hold). While positioned we collect funding every settlement, mark the basis
    to market, and pay taker fees on both legs at entry and exit.

    ``notional_mult`` is the per-leg notional as a multiple of capital (the
    leverage on each leg of the delta-neutral book).
    """
    spot = history["spot"].to_numpy(dtype=float)
    perp = history["perp"].to_numpy(dtype=float)
    funding = history["funding"].to_numpy(dtype=float)
    n = len(history)

    notional = capital * notional_mult
    fee_frac = fee_bps / 1e4

    cash = capital
    positioned = False
    spot_units = 0.0
    perp_units = 0.0            # short perp -> collects funding when it's positive

    equity = np.empty(n)
    funding_collected = 0.0
    fees_paid = 0.0
    basis_pnl = 0.0
    n_trades = 0

    for t in range(n):
        # Mark an open position to market over the last step.
        if positioned and t > 0:
            spot_step = spot_units * (spot[t] - spot[t - 1])
            perp_step = -perp_units * (perp[t] - perp[t - 1])   # short perp
            step_pnl = spot_step + perp_step
            cash += step_pnl
            basis_pnl += step_pnl
            # Funding settles: the short perp leg receives notional * funding.
            f_pay = (perp_units * perp[t]) * funding[t]
            cash += f_pay
            funding_collected += f_pay

        # Hysteresis: enter above the band, exit below it; otherwise hold state.
        want = positioned
        if not positioned and funding[t] > enter_band:
            want = True
        elif positioned and funding[t] < exit_band:
            want = False

        if want != positioned:
            fee = fee_frac * 2.0 * notional        # both legs, taker
            cash -= fee
            fees_paid += fee
            if want:                                # opening
                spot_units = notional / spot[t]
                perp_units = notional / perp[t]
                n_trades += 1
            else:                                   # closing
                spot_units = perp_units = 0.0
            positioned = want

        equity[t] = cash

    # Flatten at the end so the final equity is realised.
    if positioned:
        fee = fee_frac * 2.0 * notional
        cash -= fee
        fees_paid += fee
        equity[-1] = cash

    idx = history.index
    eq = pd.Series(equity / capital, index=idx, name="carry")
    hodl = pd.Series(spot / spot[0], index=idx, name="hodl")

    net_pnl = cash - capital
    ppy = periods_per_year(interval_hours)
    realised_apr = (net_pnl / capital) / (n / ppy) if n else 0.0

    summary = {
        "intervals": n,
        "years": round(n / ppy, 2),
        "final_carry_x": round(float(eq.iloc[-1]), 4),
        "final_hodl_x": round(float(hodl.iloc[-1]), 4),
        "net_pnl": round(net_pnl, 2),
        "realised_apr": round(realised_apr, 4),
        "funding_collected": round(funding_collected, 2),
        "fees_paid": round(fees_paid, 2),
        "basis_pnl": round(basis_pnl, 2),
        "n_trades": n_trades,
    }
    return BacktestResult(eq, hodl, funding_collected, fees_paid,
                          basis_pnl, net_pnl, n_trades, summary)


def liquidation_stress(capital: float = 100_000.0,
                       notional_mult: float = 2.0,
                       perp_shock: float = 0.30,
                       maintenance_margin: float = 0.005) -> dict:
    """What a violent move does to the *short perp* leg before convergence saves you.

    The carry is "market-neutral" only while both legs survive. If the perp gaps
    up hard (squeeze) faster than the basis converges, the short leg's loss can
    exceed posted margin and get liquidated — at which point you're left holding
    a naked long spot into the very move that hurt you.

    We size the perp leg's margin from ``notional_mult`` (leverage) and check
    whether a ``perp_shock`` up-move blows through it. Returns the loss on the
    short leg and whether it triggers liquidation.
    """
    notional = capital * notional_mult
    # Margin posted on the perp leg ~ notional / leverage.
    posted_margin = notional / notional_mult
    short_leg_loss = notional * perp_shock          # short loses when perp rises
    liquidation_buffer = posted_margin * (1 - maintenance_margin)
    liquidated = short_leg_loss >= liquidation_buffer

    return {
        "perp_shock": perp_shock,
        "short_leg_loss": round(short_leg_loss, 2),
        "posted_margin": round(posted_margin, 2),
        "liquidated": bool(liquidated),
        "loss_vs_capital": round(short_leg_loss / capital, 4),
        "note": (
            "Liquidation: the short perp is force-closed at a loss and you're "
            "left long spot into the squeeze — the carry's tail risk."
            if liquidated else
            "Survives: margin absorbs the shock; basis convergence can still "
            "recover the mark."
        ),
    }

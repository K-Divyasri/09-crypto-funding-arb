"""The carry math: turn a raw funding rate into an honest, after-cost edge.

A perpetual swap has no expiry, so it's tethered to spot by a *funding rate*
exchanged between longs and shorts every few hours (8h on most venues). When
funding is positive, longs pay shorts; when it's negative, shorts pay longs.

That creates a market-neutral carry trade:

    funding > 0  ->  long spot, short perp   (you're the short, you collect)
    funding < 0  ->  short spot, long perp   (you're the long, you collect)

Either way the spot and perp legs cancel out the price risk and you're left
holding the funding stream plus whatever basis convergence you captured.

The whole point of this module is to never quote the *gross* funding number.
A 30% APR headline funding can be a losing trade once you subtract the four lots
of taker fees to get in and out, the slippage, and (if you had to borrow spot to
short it) the borrow rate. Everything below is annualised and net.
"""

from __future__ import annotations

from dataclasses import dataclass

# Most major venues settle funding every 8 hours -> three times a day.
DEFAULT_FUNDING_INTERVAL_H = 8.0


def periods_per_year(interval_hours: float = DEFAULT_FUNDING_INTERVAL_H) -> float:
    """Number of funding settlements in a year for a given interval."""
    return 24.0 / interval_hours * 365.0


def funding_to_apr(funding_rate: float,
                   interval_hours: float = DEFAULT_FUNDING_INTERVAL_H) -> float:
    """Annualise a per-interval funding rate (simple, not compounded).

    ``funding_rate`` is the fraction exchanged *per settlement* (e.g. 0.0001 =
    1 bp / 8h). We keep it simple-annualised because that's how desks quote
    carry and because compounding an estimate of a noisy rate oversells it.
    """
    return funding_rate * periods_per_year(interval_hours)


def basis(spot: float, perp: float) -> float:
    """Relative basis = (perp - spot) / spot. Positive means the perp is rich."""
    if spot <= 0:
        raise ValueError("spot must be positive")
    return (perp - spot) / spot


def round_trip_cost_frac(fee_bps: float, slippage_bps: float) -> float:
    """Total entry+exit cost as a fraction of one leg's notional.

    A delta-neutral carry has two legs (spot + perp) of equal notional, and you
    pay to open *and* to close both -> four taker fills. Slippage is charged the
    same way. Returned as a plain fraction (e.g. 0.0024 = 24 bp all-in).
    """
    per_fill = (fee_bps + slippage_bps) / 1e4
    return 4.0 * per_fill


def cost_drag_apr(fee_bps: float, slippage_bps: float, holding_days: float) -> float:
    """Amortise the round-trip cost over the holding period, as an APR drag.

    The shorter you hold, the more the fixed entry/exit cost hurts: a 24 bp
    round trip is nothing over a year but murderous if you flip the trade daily.
    """
    if holding_days <= 0:
        raise ValueError("holding_days must be positive")
    return round_trip_cost_frac(fee_bps, slippage_bps) / holding_days * 365.0


@dataclass
class CarryOpportunity:
    """A fully-costed verdict for one venue/symbol funding snapshot."""

    venue: str
    symbol: str
    spot: float
    perp: float
    funding_rate: float          # per-interval, signed
    interval_hours: float = DEFAULT_FUNDING_INTERVAL_H

    # cost assumptions
    fee_bps: float = 4.0          # taker fee per fill (bp of notional)
    slippage_bps: float = 2.0
    borrow_apr: float = 0.05      # cost to borrow spot for the short-spot side
    holding_days: float = 30.0    # how long you expect to hold the carry

    # filled in by __post_init__
    funding_apr: float = 0.0
    basis: float = 0.0
    direction: str = "flat"       # "long_spot_short_perp" / "short_spot_long_perp"
    net_apr: float = 0.0

    def __post_init__(self) -> None:
        self.funding_apr = funding_to_apr(self.funding_rate, self.interval_hours)
        self.basis = basis(self.spot, self.perp)

        # You always position yourself on the *receiving* side of funding.
        needs_spot_borrow = self.funding_rate < 0
        self.direction = (
            "short_spot_long_perp" if needs_spot_borrow else "long_spot_short_perp"
        )

        drag = cost_drag_apr(self.fee_bps, self.slippage_bps, self.holding_days)
        borrow = self.borrow_apr if needs_spot_borrow else 0.0
        # The funding you *collect* is the magnitude; you've picked the right side.
        self.net_apr = abs(self.funding_apr) - drag - borrow

    @property
    def signal(self) -> str:
        """ENTER if the net edge clears a sane hurdle, else HOLD/SKIP."""
        if self.net_apr <= 0:
            return "SKIP"
        if self.net_apr < 0.03:          # < 3% net APR isn't worth the operational risk
            return "HOLD"
        return "ENTER"


def size_trade(capital: float, opp: CarryOpportunity,
               max_leverage: float = 3.0,
               max_capital_frac: float = 0.5) -> dict:
    """Size a delta-neutral carry given account capital and risk limits.

    Returns the per-leg notional and the expected dollar carry over the holding
    period. Notionals are equal on both legs by construction (that's what makes
    it delta-neutral). ``max_capital_frac`` caps how much of the book one trade
    can use; ``max_leverage`` caps the perp notional against posted margin.
    """
    if opp.signal == "SKIP":
        return {"notional": 0.0, "expected_carry": 0.0, "reason": "no net edge"}

    budget = capital * max_capital_frac
    notional = min(budget * max_leverage, capital * max_leverage)
    expected_carry = notional * opp.net_apr * (opp.holding_days / 365.0)
    return {
        "notional": round(notional, 2),
        "expected_carry": round(expected_carry, 2),
        "net_apr": opp.net_apr,
        "direction": opp.direction,
        "reason": "ok",
    }

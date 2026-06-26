"""Where the funding + price snapshots come from.

Two sources, one shape:

  * **Synthetic** (the default) — a deterministic, fully-offline generator that
    fabricates a believable cross-venue funding board. No network, no API keys,
    reproducible from a seed. This is what the smoke test and the free-tier demo
    run on.
  * **ccxt live** — pulls real funding rates + mark/index prices from public
    exchange endpoints via ``ccxt``. Lazy-imported, so the synthetic path never
    needs the dependency installed.

Both return a list of :class:`VenueQuote`, so everything downstream (carry math,
sizing, the dashboard) is identical regardless of where the numbers came from.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# A small, recognisable set of venues for the demo board.
DEMO_VENUES = ("Binance", "Bybit", "OKX", "Deribit")


@dataclass
class VenueQuote:
    """One venue's snapshot for one symbol."""

    venue: str
    symbol: str
    spot: float
    perp: float
    funding_rate: float          # per-interval, signed
    next_funding_in_h: float     # hours until the next settlement
    taker_fee_bps: float         # this venue's taker fee


def make_synthetic_board(symbol: str = "BTC", seed: int = 7,
                         spot: float = 65_000.0,
                         venues: tuple = DEMO_VENUES) -> list[VenueQuote]:
    """Fabricate a plausible cross-venue board for one symbol.

    The funding rates are drawn around a mild positive mean (perps usually trade
    at a small premium in calm markets), and each venue gets its own basis and
    fee so the dashboard has something to rank and arbitrage across.
    """
    rng = np.random.default_rng(seed)
    quotes: list[VenueQuote] = []
    for v in venues:
        # Funding ~ N(+1bp, 1.5bp) per 8h; occasionally negative, occasionally hot.
        funding = float(rng.normal(0.0001, 0.00015))
        # Basis a few bp around zero, loosely correlated with funding.
        basis_bp = funding * 1e4 * 3.0 + rng.normal(0, 4)
        perp = spot * (1 + basis_bp / 1e4)
        quotes.append(VenueQuote(
            venue=v,
            symbol=symbol,
            spot=round(spot, 2),
            perp=round(perp, 2),
            funding_rate=round(funding, 6),
            next_funding_in_h=round(float(rng.uniform(0.5, 8.0)), 2),
            taker_fee_bps=round(float(rng.choice([2.0, 3.5, 4.0, 5.0])), 1),
        ))
    return quotes


def load_ccxt_board(symbol: str = "BTC/USDT",
                    venues: tuple = ("binance", "bybit", "okx")) -> list[VenueQuote]:
    """Pull a live funding board from public exchange endpoints via ccxt.

    Best-effort: a venue that errors or doesn't list the symbol is skipped rather
    than failing the whole board. No API keys needed — funding + mark prices are
    public. Requires ``pip install ccxt``.
    """
    import ccxt  # lazy: the synthetic path doesn't need it

    perp_symbol = symbol if ":" in symbol else f"{symbol}:USDT"
    quotes: list[VenueQuote] = []
    for name in venues:
        try:
            ex = getattr(ccxt, name)({"enableRateLimit": True})
            fr = ex.fetch_funding_rate(perp_symbol)
            mark = fr.get("markPrice") or fr.get("indexPrice")
            index = fr.get("indexPrice") or mark
            funding = fr.get("fundingRate")
            if mark is None or funding is None:
                continue
            taker = 0.0
            try:
                taker = float(ex.markets[perp_symbol]["taker"]) * 1e4
            except Exception:  # noqa: BLE001 - fee metadata is optional
                taker = 4.0
            interval_ms = fr.get("interval") or fr.get("fundingInterval")
            next_h = 8.0
            quotes.append(VenueQuote(
                venue=name.capitalize(),
                symbol=symbol,
                spot=float(index),
                perp=float(mark),
                funding_rate=float(funding),
                next_funding_in_h=next_h,
                taker_fee_bps=round(taker, 1),
            ))
        except Exception:  # noqa: BLE001 - one bad venue shouldn't kill the board
            continue

    if not quotes:
        raise RuntimeError(
            "ccxt returned no usable quotes — check the symbol/venues or fall "
            "back to the synthetic board."
        )
    return quotes

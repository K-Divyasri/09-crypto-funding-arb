"""
Crypto Funding-Rate / Basis Arbitrage Monitor.

Perpetual-swap funding rates pay a market-neutral carry (long spot / short perp,
or the reverse). This package detects that carry across venues, costs it *after*
fees so the edge is honest, gates it against depeg/exploit risk, and backtests
the whole thing against a HODL baseline.

Public API
----------
    from fundingarb.feeds import make_synthetic_board, load_ccxt_board
    from fundingarb.carry import CarryOpportunity, size_trade
    from fundingarb.risk_gate import make_gate
    from fundingarb.backtest import make_synthetic_history, run_backtest
"""

from .carry import CarryOpportunity, size_trade
from .feeds import make_synthetic_board
from .risk_gate import make_gate

__all__ = ["CarryOpportunity", "size_trade", "make_synthetic_board", "make_gate"]
__version__ = "0.1.0"

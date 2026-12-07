"""Venues. Each module imports its own driver lazily, so the package works
with none of them installed.
"""

from typing import Any

__all__ = [
    'AlpacaVenue',
    'CcxtVenue',
    'CoinbaseVenue',
    'IbkrVenue',
    'KrakenFuturesVenue',
    'KrakenVenue',
    'OkxVenue',
    'TradierVenue',
    'TradovateVenue',
]


def __getattr__(name) -> Any:
    if name == 'CcxtVenue':
        from .ccxt_venue import CcxtVenue

        return CcxtVenue
    if name == 'IbkrVenue':
        from .ibkr import IbkrVenue

        return IbkrVenue
    if name == 'TradovateVenue':
        from .tradovate import TradovateVenue

        return TradovateVenue
    if name == 'AlpacaVenue':
        from .alpaca import AlpacaVenue

        return AlpacaVenue
    if name == 'CoinbaseVenue':
        from .coinbase import CoinbaseVenue

        return CoinbaseVenue
    if name == 'KrakenVenue':
        from .kraken import KrakenVenue

        return KrakenVenue
    if name == 'KrakenFuturesVenue':
        from .kraken_futures import KrakenFuturesVenue

        return KrakenFuturesVenue
    if name == 'OkxVenue':
        from .okx import OkxVenue

        return OkxVenue
    if name == 'TradierVenue':
        from .tradier import TradierVenue

        return TradierVenue
    raise AttributeError(name)

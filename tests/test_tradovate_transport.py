"""Exercise the real pinned client through the adapter; never contact a broker."""

import io
import urllib.error
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from tradovate_client import Account, Env, TradovateClient

from anybroker import (
    ConfigError,
    OrderSpec,
    OrderType,
    Side,
    TransportError,
    UnresolvedOrderError,
)
from anybroker.venues.tradovate import TradovateVenue


def venue():
    client = TradovateClient(Env.DEMO)
    client.token = lambda **kw: 'FAKE-TOKEN'
    client.account = lambda *a, **kw: Account(id=7, name='FAKE-DEMO')
    return TradovateVenue('paper', client=client)


@pytest.mark.parametrize('failure', ['json', 'empty', 'reset', '503'])
def test_unknown_response_retains_intent_and_blocks_second_send(failure):
    adapter = venue()
    spec = OrderSpec(
        'SYNTHETIC',
        Side.BUY,
        1,
        OrderType.LIMIT,
        limit_price=100,
        client_order_id='same-intent',
    )
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.headers = {}
    response.read.return_value = b'' if failure == 'empty' else b'<html>'
    if failure == 'reset':
        response.read.side_effect = ConnectionResetError('lost response')
    with patch('urllib.request.urlopen', return_value=response) as send:
        if failure == '503':
            send.side_effect = urllib.error.HTTPError(
                'https://example.test', 503, 'unavailable', {}, io.BytesIO(b'{}')
            )
        with pytest.raises(TransportError) as caught:
            adapter.place(spec)
        assert caught.value.ambiguous is True
        with pytest.raises(UnresolvedOrderError):
            adapter.place(spec)
        assert send.call_count == 1


@pytest.mark.parametrize('qty', [1.9, True, Decimal('2.0000000000000000001')])
def test_fractional_futures_quantity_never_reaches_transport(qty):
    with patch('urllib.request.urlopen') as send:
        with pytest.raises(ConfigError):
            venue().place(OrderSpec('SYNTHETIC', Side.BUY, qty, OrderType.MARKET))
        send.assert_not_called()

"""Coinbase Advanced Trade, against a fake REST client.

The venue calls the SDK's own methods with Coinbase's own field names, so the
fake records exactly what ``coinbase-advanced-py`` would have been handed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import types

import pytest

from anybroker import (
    AuthError,
    ConfigError,
    Env,
    NotFoundError,
    OrderSpec,
    OrderType,
    RejectedError,
    Side,
    ThrottledError,
    TimeInForce,
    TransportError,
    UnresolvedOrderError,
    UnsupportedError,
)
from anybroker.venues.coinbase import (
    COINBASE_ORDER_CONFIGURATIONS,
    STOP_DOWN,
    STOP_UP,
    CoinbaseVenue,
)

needs_sdk = pytest.mark.skipif(
    importlib.util.find_spec('coinbase') is None,
    reason='coinbase-advanced-py is not installed here; CI installs it',
)


class FakeHTTPError(Exception):
    def __init__(self, message, status_code):
        super().__init__(message)
        self.response = types.SimpleNamespace(status_code=status_code)


class Response:
    """Shaped like the SDK's BaseResponse: attributes, and ``to_dict``."""

    def __init__(self, **data):
        self._data = data

    def to_dict(self):
        return self._data


def spot(asset, qty, *, cash=False):
    return {
        'asset': asset,
        'total_balance_crypto': qty,
        'is_cash': cash,
        'average_entry_price': {'value': '60000', 'currency': 'USD'},
        'unrealized_pnl': 12.5,
    }


class FakeCoinbase:
    def __init__(self, *, spot_positions=(), futures=(), orders=(), raises=None):
        self.created = []
        self.cancelled = []
        self.edited = []
        self.closed = []
        self.list_calls = []
        self.breakdowns = []
        self._spot = list(spot_positions)
        self._futures = list(futures)
        self._orders = list(orders)
        self._raises = raises
        self.create_response = None
        self.cancel_result = {'success': True, 'order_id': 'x'}
        self.edit_response = {'success': True}
        self.futures_raises = None
        self.key_portfolio = 'pf-default'
        self.permissions_raise = None
        self.permission_reads = 0

    def get_api_key_permissions(self):
        self.permission_reads += 1
        if self.permissions_raise:
            raise self.permissions_raise
        return Response(
            can_view=True, can_trade=True, portfolio_uuid=self.key_portfolio
        )

    def get_portfolios(self):
        return Response(
            portfolios=[
                {'uuid': 'pf-other', 'type': 'CONSUMER'},
                {'uuid': 'pf-default', 'type': 'DEFAULT'},
            ]
        )

    def get_portfolio_breakdown(self, portfolio_uuid):
        self.breakdowns.append(portfolio_uuid)
        return Response(
            breakdown={
                'portfolio_balances': {
                    'total_balance': {'value': '25000.5', 'currency': 'USD'},
                    'total_cash_equivalent_balance': {
                        'value': '4000',
                        'currency': 'USD',
                    },
                    'futures_unrealized_pnl': {'value': '-12', 'currency': 'USD'},
                },
                'spot_positions': self._spot,
            }
        )

    def list_futures_positions(self):
        if self.futures_raises:
            raise self.futures_raises
        return Response(positions=self._futures)

    def list_orders(self, **kw):
        self.list_calls.append(kw)
        if kw.get('cursor') == 'page-2':
            return Response(orders=self._orders[1:], has_next=False, cursor='')
        if len(self._orders) > 1:
            return Response(orders=self._orders[:1], has_next=True, cursor='page-2')
        return Response(orders=self._orders, has_next=False, cursor='')

    def get_order(self, order_id):
        for order in self._orders:
            if order['order_id'] == order_id:
                return Response(order=order)
        raise FakeHTTPError('404 NOT_FOUND', 404)

    def get_best_bid_ask(self, product_ids=None):
        return Response(
            pricebooks=[
                {
                    'product_id': product_ids[0],
                    'bids': [{'price': '61000.1', 'size': '1'}],
                    'asks': [{'price': '61000.9', 'size': '2'}],
                }
            ]
        )

    def create_order(self, **kw):
        if self._raises:
            raise self._raises
        self.created.append(kw)
        if self.create_response is not None:
            return Response(**self.create_response)
        return Response(
            success=True,
            success_response={
                'order_id': 'cb-%d' % len(self.created),
                'product_id': kw['product_id'],
                'client_order_id': kw['client_order_id'],
            },
        )

    def cancel_orders(self, order_ids):
        self.cancelled.extend(order_ids)
        return Response(results=[self.cancel_result])

    def edit_order(self, order_id, **kw):
        self.edited.append({'order_id': order_id, **kw})
        return Response(**self.edit_response)

    def close_position(self, **kw):
        self.closed.append(kw)
        return Response(
            success=True,
            success_response={'order_id': 'close-1', 'client_order_id': 'c'},
        )


def venue(**kw):
    client = FakeCoinbase(**kw)
    return CoinbaseVenue(Env.LIVE, client=client), client


def resting(order_id, configuration, **kw):
    return {
        'order_id': order_id,
        'product_id': 'BTC-USD',
        'side': 'BUY',
        'status': 'OPEN',
        'filled_size': '0.002',
        'average_filled_price': '60990',
        'client_order_id': 'mine-' + order_id,
        'order_configuration': configuration,
        **kw,
    }


# ── what Coinbase is handed ─────────────────────────────────────────────────


def test_there_is_no_paper_environment():
    with pytest.raises(UnsupportedError):
        CoinbaseVenue(Env.PAPER, client=FakeCoinbase())


def test_a_market_order_is_market_market_ioc_with_a_string_base_size():
    v, client = venue()
    order = v.market('btc-usd', Side.BUY, 0.01)
    sent = client.created[0]
    assert sent['product_id'] == 'BTC-USD'
    assert sent['side'] == 'BUY'
    assert sent['order_configuration'] == {'market_market_ioc': {'base_size': '0.01'}}
    assert sent['client_order_id']
    assert order.id == 'cb-1' and order.status == 'PENDING' and order.is_working


def test_quote_size_replaces_base_size_and_never_accompanies_it():
    v, client = venue()
    v.place(
        OrderSpec(
            'BTC-USD', Side.BUY, 1, OrderType.MARKET, extra={'quote_size': '250.00'}
        )
    )
    assert client.created[0]['order_configuration'] == {
        'market_market_ioc': {'quote_size': '250.00'}
    }


def spend(amount):
    return OrderSpec(
        'BTC-USD', Side.BUY, 1, OrderType.MARKET, extra={'quote_size': amount}
    )


def test_an_order_sized_by_amount_spent_says_so_while_it_is_pending():
    v, _ = venue()
    order = v.place(spend('250.00'))
    assert order.is_working and order.quote_qty == 250.0
    # The base size is not known until it fills, and is not the spec's qty.
    assert order.qty == 0.0
    assert v.market('ETH-USD', Side.BUY, 2).quote_qty is None


def test_an_order_sized_by_amount_spent_has_the_size_it_filled():
    v, _ = venue(
        orders=[
            resting(
                'spent',
                {'market_market_ioc': {'quote_size': '250.00'}},
                status='FILLED',
                filled_size='0.0041',
            )
        ]
    )
    order = v.get_order('spent')
    assert (order.quote_qty, order.qty, order.filled_qty) == (250.0, 0.0041, 0.0041)


@pytest.mark.parametrize(
    'tif, name',
    [
        (TimeInForce.DAY, 'limit_limit_gtc'),
        (TimeInForce.GTC, 'limit_limit_gtc'),
        (TimeInForce.IOC, 'sor_limit_ioc'),
        (TimeInForce.FOK, 'limit_limit_fok'),
    ],
)
def test_the_configuration_key_carries_the_time_in_force(tif, name):
    v, client = venue()
    v.limit('BTC-USD', Side.SELL, 0.5, 61250.0, time_in_force=tif)
    sent = client.created[0]
    assert sent['side'] == 'SELL'
    assert sent['order_configuration'] == {
        name: {'base_size': '0.5', 'limit_price': '61250'}
    }


def test_good_til_date_sends_the_end_time():
    v, client = venue()
    v.limit(
        'BTC-USD',
        Side.BUY,
        1,
        100.0,
        time_in_force=TimeInForce.GTD,
        good_til='2026-12-31T00:00:00Z',
    )
    assert client.created[0]['order_configuration'] == {
        'limit_limit_gtd': {
            'base_size': '1',
            'limit_price': '100',
            'end_time': '2026-12-31T00:00:00Z',
        }
    }


@pytest.mark.parametrize(
    'side, direction', [(Side.BUY, STOP_UP), (Side.SELL, STOP_DOWN)]
)
def test_a_stop_limit_names_its_direction(side, direction):
    v, client = venue()
    v.stop_limit('BTC-USD', side, 0.1, 60000.0, 60100.0)
    assert client.created[0]['order_configuration'] == {
        'stop_limit_stop_limit_gtc': {
            'base_size': '0.1',
            'limit_price': '60000',
            'stop_price': '60100',
            'stop_direction': direction,
        }
    }


def test_small_sizes_are_plain_decimals_not_exponents():
    v, client = venue()
    v.market('BTC-USD', Side.SELL, 0.00000123)
    body = client.created[0]['order_configuration']['market_market_ioc']
    assert body == {'base_size': '0.00000123'}


def test_your_client_order_id_is_the_one_coinbase_receives():
    v, client = venue()
    order = v.market('BTC-USD', Side.BUY, 1, client_order_id='entry-001')
    assert client.created[0]['client_order_id'] == 'entry-001'
    assert order.client_order_id == 'entry-001'


# ── what Coinbase does not have is refused, not substituted ─────────────────


def test_a_stop_market_is_refused_before_anything_is_sent():
    v, client = venue()
    with pytest.raises(UnsupportedError):
        v.stop('BTC-USD', Side.SELL, 1, 60000.0)
    assert client.created == []


def test_a_trailing_stop_is_refused():
    v, client = venue()
    with pytest.raises(UnsupportedError):
        v.trailing_stop('BTC-USD', Side.SELL, 1, trail_amount=50.0)
    assert client.created == []


def test_a_market_order_takes_no_resting_time_in_force():
    v, client = venue()
    with pytest.raises(UnsupportedError, match='market_market_ioc'):
        v.market('BTC-USD', Side.BUY, 1, time_in_force=TimeInForce.GTC)
    assert client.created == []


def test_a_stop_limit_cannot_be_immediate():
    v, client = venue()
    with pytest.raises(UnsupportedError):
        v.stop_limit(
            'BTC-USD', Side.SELL, 1, 99.0, 100.0, time_in_force=TimeInForce.IOC
        )
    assert client.created == []


def test_reduce_only_is_refused():
    v, client = venue()
    with pytest.raises(UnsupportedError):
        v.market('BTC-USD', Side.SELL, 1, reduce_only=True)
    assert client.created == []


# ── refusals and failures ───────────────────────────────────────────────────


def test_success_false_is_a_rejection_carrying_coinbases_reason():
    v, client = venue()
    client.create_response = {
        'success': False,
        'error_response': {
            'error': 'INSUFFICIENT_FUND',
            'message': 'Insufficient balance in source account',
        },
    }
    with pytest.raises(RejectedError, match='INSUFFICIENT_FUND'):
        v.market('BTC-USD', Side.BUY, 1)


@pytest.mark.parametrize(
    'status, error',
    [(401, AuthError), (403, AuthError), (429, ThrottledError), (400, RejectedError)],
)
def test_http_errors_become_the_library_errors(status, error):
    v, _ = venue(raises=FakeHTTPError('HTTP %d' % status, status))
    with pytest.raises(error):
        v.market('BTC-USD', Side.BUY, 1)


def test_a_server_error_on_a_write_is_ambiguous_and_blocks_a_resend():
    v, client = venue(raises=FakeHTTPError('502 Bad Gateway', 502))
    with pytest.raises(TransportError) as caught:
        v.market('BTC-USD', Side.BUY, 1, client_order_id='once')
    assert caught.value.ambiguous
    client._raises = None
    with pytest.raises(UnresolvedOrderError):
        v.market('BTC-USD', Side.BUY, 1, client_order_id='once')
    assert client.created == []


def test_a_dropped_connection_is_ambiguous():
    v, _ = venue(raises=ConnectionError('reset by peer'))
    with pytest.raises(TransportError) as caught:
        v.market('BTC-USD', Side.BUY, 1)
    assert caught.value.ambiguous


# ── reads ───────────────────────────────────────────────────────────────────


def test_the_account_is_the_portfolio_the_key_belongs_to():
    v, client = venue()
    account = v.get_account()
    assert client.breakdowns == ['pf-default']
    assert account.id == 'pf-default'
    assert account.equity == 25000.5 and account.cash == 4000.0
    assert account.open_pnl == -12.0 and account.currency == 'USD'


def test_a_key_for_another_portfolio_reads_that_one_and_not_the_default():
    v, client = venue()
    client.key_portfolio = 'pf-other'
    assert v.get_account().id == 'pf-other'
    assert client.breakdowns == ['pf-other']


def test_the_default_portfolio_is_read_when_coinbase_names_none_for_the_key():
    v, client = venue()
    client.key_portfolio = None
    assert v.get_account().id == 'pf-default'
    v.market('BTC-USD', Side.BUY, 1)
    assert len(client.created) == 1


BIT_LONG = {
    'product_id': 'BIT-27NOV26-CDE',
    'side': 'LONG',
    'number_of_contracts': '2',
}


@pytest.mark.parametrize('key_portfolio', ['pf-default', None])
def test_nothing_is_sent_when_the_key_trades_another_portfolio(key_portfolio):
    client = FakeCoinbase(futures=[BIT_LONG], spot_positions=[spot('BTC', '0.5')])
    client.key_portfolio = key_portfolio
    v = CoinbaseVenue(Env.LIVE, client=client, portfolio_uuid='pf-other')
    for send in (
        lambda: v.market('BTC-USD', Side.BUY, 1, client_order_id='once'),
        lambda: v.flatten('BIT-27NOV26-CDE'),
        lambda: v.flatten('BTC-USD'),
    ):
        with pytest.raises(ConfigError, match='portfolio'):
            send()
    assert client.created == [] and client.closed == [] and v.submissions() == {}


def test_a_named_portfolio_that_is_the_keys_own_trades_and_is_checked_once():
    client = FakeCoinbase()
    client.key_portfolio = 'pf-other'
    v = CoinbaseVenue(Env.LIVE, client=client, portfolio_uuid='pf-other')
    v.market('BTC-USD', Side.BUY, 1)
    v.market('BTC-USD', Side.BUY, 2)
    assert len(client.created) == 2 and client.permission_reads == 1


def test_a_failed_portfolio_check_leaves_nothing_unresolved():
    client = FakeCoinbase()
    v = CoinbaseVenue(Env.LIVE, client=client, portfolio_uuid='pf-default')
    client.permissions_raise = ConnectionError('reset')
    with pytest.raises(TransportError) as caught:
        v.market('BTC-USD', Side.BUY, 1, client_order_id='once')
    assert not caught.value.ambiguous and v.unresolved() == []
    client.permissions_raise = None
    v.market('BTC-USD', Side.BUY, 1, client_order_id='once')
    assert len(client.created) == 1


def test_spot_positions_are_non_cash_balances_named_as_products():
    v, _ = venue(
        spot_positions=[spot('BTC', 0.25), spot('USD', 4000, cash=True), spot('ETH', 0)]
    )
    positions = v.list_positions()
    assert [(p.symbol, p.qty) for p in positions] == [('BTC-USD', 0.25)]
    assert positions[0].avg_price == 60000.0


def test_futures_positions_are_signed_contracts():
    v, _ = venue(
        futures=[
            {
                'product_id': 'BIT-27NOV26-CDE',
                'side': 'SHORT',
                'number_of_contracts': '3',
                'avg_entry_price': '61000',
                'unrealized_pnl': '-45',
            }
        ]
    )
    (position,) = v.list_positions()
    assert position.symbol == 'BIT-27NOV26-CDE' and position.qty == -3.0
    assert position.side is Side.SELL


def test_an_account_without_futures_simply_has_no_contracts():
    v, client = venue(spot_positions=[spot('BTC', 1)])
    client.futures_raises = FakeHTTPError('403 PERMISSION_DENIED', 403)
    assert [p.symbol for p in v.list_positions()] == ['BTC-USD']


def test_open_orders_follow_the_cursor_and_read_coinbases_fields():
    limit = {'limit_limit_gtc': {'base_size': '0.01', 'limit_price': '61000'}}
    stop = {
        'stop_limit_stop_limit_gtc': {
            'base_size': '0.02',
            'limit_price': '59000',
            'stop_price': '59100',
        }
    }
    v, client = venue(orders=[resting('a', limit), resting('b', stop, side='SELL')])
    first, second = v.list_orders()
    assert client.list_calls == [
        {'order_status': ['OPEN']},
        {'order_status': ['OPEN'], 'cursor': 'page-2'},
    ]
    assert first.order_type is OrderType.LIMIT and first.limit_price == 61000.0
    assert first.qty == 0.01 and first.filled_qty == 0.002 and first.is_working
    assert first.client_order_id == 'mine-a'
    assert second.order_type is OrderType.STOP_LIMIT and second.stop_price == 59100.0
    assert second.side is Side.SELL


def test_get_order_returns_none_for_an_order_coinbase_does_not_have():
    v, _ = venue()
    assert v.get_order('nope') is None


def test_the_quote_is_the_best_bid_and_ask():
    v, _ = venue()
    quote = v.get_quote('BTC-USD')
    assert (quote.bid, quote.ask) == (61000.1, 61000.9)


# ── cancel, edit, flatten ───────────────────────────────────────────────────


def test_cancel_goes_through_cancel_orders():
    v, client = venue()
    assert v.cancel('cb-9').status == 'CANCEL_QUEUED'
    assert client.cancelled == ['cb-9']


def test_cancelling_an_unknown_order_is_not_found():
    v, client = venue()
    client.cancel_result = {'success': False, 'failure_reason': 'UNKNOWN_CANCEL_ORDER'}
    with pytest.raises(NotFoundError):
        v.cancel('gone')


def test_a_cancel_coinbase_declines_is_a_rejection():
    v, client = venue()
    client.cancel_result = {
        'success': False,
        'failure_reason': 'COMMANDER_REJECTED_CANCEL_ORDER',
    }
    with pytest.raises(RejectedError, match='COMMANDER_REJECTED_CANCEL_ORDER'):
        v.cancel('cb-9')


def test_modify_is_edit_order_with_size_and_price():
    limit = {'limit_limit_gtc': {'base_size': '0.02', 'limit_price': '60500'}}
    v, client = venue(orders=[resting('a', limit)])
    order = v.modify('a', qty=0.02, limit_price=60500.0)
    assert client.edited == [{'order_id': 'a', 'size': '0.02', 'price': '60500'}]
    assert order.limit_price == 60500.0


def test_modify_refuses_a_field_coinbase_cannot_edit():
    v, client = venue()
    with pytest.raises(ConfigError, match='stop_price'):
        v.modify('a', stop_price=1.0)
    assert client.edited == []


def test_a_failed_edit_is_a_rejection():
    v, client = venue()
    client.edit_response = {
        'success': False,
        'errors': [{'edit_failure_reason': 'ORDER_NOT_FOUND'}],
    }
    with pytest.raises(RejectedError, match='ORDER_NOT_FOUND'):
        v.modify('a', qty=1)


def test_flattening_spot_sells_the_whole_base_balance_at_market():
    v, client = venue(spot_positions=[spot('BTC', 0.25)])
    v.flatten('BTC-USD')
    sent = client.created[0]
    assert sent['side'] == 'SELL'
    assert sent['order_configuration'] == {'market_market_ioc': {'base_size': '0.25'}}


def test_flattening_a_future_uses_coinbases_close_position():
    v, client = venue(
        futures=[
            {'product_id': 'BIT-27NOV26-CDE', 'side': 'LONG', 'number_of_contracts': 2}
        ]
    )
    order = v.flatten('BIT-27NOV26-CDE')
    assert client.closed[0]['product_id'] == 'BIT-27NOV26-CDE'
    assert client.created == []
    assert order.side is Side.SELL and order.qty == 2.0


def test_flatten_with_nothing_open_is_not_found():
    v, _ = venue()
    with pytest.raises(NotFoundError):
        v.flatten('BTC-USD')


# ── credentials ─────────────────────────────────────────────────────────────


def test_no_key_says_how_to_supply_one(monkeypatch):
    monkeypatch.delenv('COINBASE_API_KEY', raising=False)
    monkeypatch.delenv('COINBASE_API_SECRET', raising=False)
    with pytest.raises(ConfigError, match='credential_path'):
        CoinbaseVenue(Env.LIVE)._resolve_keys()


def test_the_cdp_key_file_is_read_by_its_own_field_names(tmp_path):
    path = tmp_path / 'cdp_api_key.json'
    path.write_text(
        json.dumps({'name': 'organizations/o/apiKeys/k', 'privateKey': 'P'})
    )
    path.chmod(0o600)
    keys = CoinbaseVenue(Env.LIVE, credential_path=str(path))._resolve_keys()
    assert keys == ('organizations/o/apiKeys/k', 'P')


@pytest.mark.skipif(os.name == 'nt', reason='Windows has no POSIX mode bits')
def test_a_key_file_others_can_read_is_refused(tmp_path):
    path = tmp_path / 'cdp_api_key.json'
    path.write_text(json.dumps({'name': 'n', 'privateKey': 'p'}))
    os.chmod(path, 0o644)
    with pytest.raises(ConfigError, match='chmod 600'):
        CoinbaseVenue(Env.LIVE, credential_path=str(path))._resolve_keys()


# ── against the real SDK ────────────────────────────────────────────────────


@needs_sdk
def test_the_configuration_names_are_exactly_the_sdks():
    """Fails if Coinbase adds or removes an order configuration."""
    import inspect
    import re

    from coinbase.rest.types.orders_types import OrderConfiguration

    source = inspect.getsource(OrderConfiguration)
    names = set(re.findall(r'if "(\w+)" in kwargs', source))
    assert names == set(COINBASE_ORDER_CONFIGURATIONS)


@needs_sdk
def test_every_call_the_venue_makes_exists_on_the_sdk_with_those_arguments():
    import inspect

    from coinbase.rest import RESTClient

    expected = {
        'create_order': {
            'client_order_id',
            'product_id',
            'side',
            'order_configuration',
        },
        'cancel_orders': {'order_ids'},
        'edit_order': {'order_id', 'size', 'price'},
        'list_orders': {'order_status', 'cursor'},
        'get_order': {'order_id'},
        'get_best_bid_ask': {'product_ids'},
        'get_api_key_permissions': set(),
        'get_portfolios': set(),
        'get_portfolio_breakdown': {'portfolio_uuid'},
        'list_futures_positions': set(),
        'close_position': {'client_order_id', 'product_id'},
    }
    for method, arguments in expected.items():
        parameters = set(inspect.signature(getattr(RESTClient, method)).parameters)
        assert arguments <= parameters, method

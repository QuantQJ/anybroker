"""Kraken spot, against a fake transport. No socket is opened."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import urllib.parse

import pytest

from anybroker import (
    AuthError,
    ConfigError,
    Env,
    NotFoundError,
    OrderType,
    RejectedError,
    Side,
    ThrottledError,
    TimeInForce,
    TransportError,
    UnresolvedOrderError,
    UnsupportedError,
)
from anybroker.venues.kraken import KRAKEN_ORDER_TYPES, KRAKEN_TIF, KrakenVenue
from fakes import FakeTransport

SECRET = base64.b64encode(b'not a real kraken private key').decode()

PAIRS = {
    'XXBTZUSD': {
        'altname': 'XBTUSD',
        'wsname': 'XBT/USD',
        'base': 'XXBT',
        'quote': 'ZUSD',
    },
    'XETHZUSD': {
        'altname': 'ETHUSD',
        'wsname': 'ETH/USD',
        'base': 'XETH',
        'quote': 'ZUSD',
    },
    'XETHXXBT': {
        'altname': 'ETHXBT',
        'wsname': 'ETH/XBT',
        'base': 'XETH',
        'quote': 'XXBT',
    },
}


def ok(result):
    return {'error': [], 'result': result}


def err(*codes):
    return {'error': list(codes)}


def venue(routes=None, **kw):
    table = {
        '/0/public/AssetPairs': ok(PAIRS),
        '/0/private/AddOrder': ok({'descr': {'order': '...'}, 'txid': ['OAAA-1']}),
    }
    table.update(routes or {})
    transport = FakeTransport(table)
    v = KrakenVenue(
        Env.LIVE,
        api_key='key-123',
        api_secret=SECRET,
        transport=transport,
        clock=lambda: 1700000000.0,
        **kw,
    )
    return v, transport


def added(transport):
    form = dict(transport.sent('AddOrder')[-1].form)
    form.pop('nonce')
    return form


# ── the request Kraken receives ─────────────────────────────────────────────


def test_there_is_no_paper_environment():
    with pytest.raises(UnsupportedError):
        KrakenVenue(Env.PAPER, api_key='k', api_secret=SECRET)


def test_a_private_call_is_signed_the_way_kraken_documents():
    v, transport = venue()
    v.market('XBTUSD', Side.BUY, 0.01)
    call = transport.sent('AddOrder')[0]
    assert call.method == 'POST'
    assert call.url == 'https://api.kraken.com/0/private/AddOrder'
    assert call.headers['API-Key'] == 'key-123'
    body = call.body.decode()
    nonce = urllib.parse.parse_qs(body)['nonce'][0]
    digest = hashlib.sha256((nonce + body).encode()).digest()
    expected = hmac.new(
        base64.b64decode(SECRET), b'/0/private/AddOrder' + digest, hashlib.sha512
    )
    assert call.headers['API-Sign'] == base64.b64encode(expected.digest()).decode()


def test_the_nonce_always_increases_even_within_one_millisecond():
    v, transport = venue()
    v.market('XBTUSD', Side.BUY, 1)
    v.market('XBTUSD', Side.BUY, 2)
    first, second = (int(c.form['nonce']) for c in transport.sent('AddOrder'))
    assert second > first


def test_a_market_order_uses_krakens_own_field_names():
    v, transport = venue()
    order = v.market('XBTUSD', Side.BUY, 0.01)
    assert added(transport) == {
        'pair': 'XBTUSD',
        'type': 'buy',
        'ordertype': 'market',
        'volume': '0.01',
    }
    assert order.id == 'OAAA-1' and order.is_working


def test_a_day_limit_takes_krakens_default_and_sends_no_timeinforce():
    v, transport = venue()
    v.limit('XBTUSD', Side.SELL, 0.5, 61250.5)
    assert added(transport) == {
        'pair': 'XBTUSD',
        'type': 'sell',
        'ordertype': 'limit',
        'volume': '0.5',
        'price': '61250.5',
    }


@pytest.mark.parametrize(
    'tif, sent',
    [(TimeInForce.GTC, 'GTC'), (TimeInForce.IOC, 'IOC'), (TimeInForce.FOK, 'FOK')],
)
def test_the_times_in_force_kraken_has(tif, sent):
    v, transport = venue()
    v.limit('XBTUSD', Side.BUY, 1, 100.0, time_in_force=tif)
    assert added(transport)['timeinforce'] == sent


def test_good_til_date_sends_expiretm_as_written():
    v, transport = venue()
    v.limit(
        'XBTUSD', Side.BUY, 1, 100.0, time_in_force=TimeInForce.GTD, good_til='+3600'
    )
    form = added(transport)
    assert form['timeinforce'] == 'GTD' and form['expiretm'] == '+3600'


@pytest.mark.parametrize('tif', [TimeInForce.DAY, TimeInForce.GTC, TimeInForce.IOC])
def test_a_market_order_sends_no_time_in_force(tif):
    v, transport = venue()
    v.market('XBTUSD', Side.BUY, 1, time_in_force=tif)
    form = added(transport)
    assert 'timeinforce' not in form and 'expiretm' not in form


@pytest.mark.parametrize(
    'tif, good_til', [(TimeInForce.FOK, None), (TimeInForce.GTD, '+3600')]
)
def test_a_market_order_is_not_sent_without_the_time_in_force_it_asked_for(
    tif, good_til
):
    v, transport = venue()
    with pytest.raises(UnsupportedError, match='market order'):
        v.market('XBTUSD', Side.BUY, 1, time_in_force=tif, good_til=good_til)
    assert transport.calls == []


def test_a_stop_loss_puts_the_trigger_in_price():
    v, transport = venue()
    v.stop('XBTUSD', Side.SELL, 0.1, 59000.0)
    form = added(transport)
    assert form['ordertype'] == 'stop-loss' and form['price'] == '59000'
    assert 'price2' not in form


def test_a_stop_loss_limit_is_trigger_in_price_and_limit_in_price2():
    v, transport = venue()
    v.stop_limit('XBTUSD', Side.SELL, 0.1, 58900.0, 59000.0)
    form = added(transport)
    assert form['ordertype'] == 'stop-loss-limit'
    assert form['price'] == '59000' and form['price2'] == '58900'


def test_a_trailing_stop_is_a_plus_offset_and_a_percent_sign_for_a_percentage():
    v, transport = venue()
    v.trailing_stop('XBTUSD', Side.SELL, 0.1, trail_amount=250.0)
    assert added(transport)['price'] == '+250'
    v.trailing_stop('XBTUSD', Side.SELL, 0.2, trail_percent=1.5)
    form = added(transport)
    assert form['ordertype'] == 'trailing-stop' and form['price'] == '+1.5%'


def test_the_client_order_id_travels_as_cl_ord_id():
    v, transport = venue()
    order = v.market('XBTUSD', Side.BUY, 1, client_order_id='entry-001')
    assert added(transport)['cl_ord_id'] == 'entry-001'
    assert order.client_order_id == 'entry-001'


def test_extra_reaches_addorder_under_krakens_names():
    from anybroker import OrderSpec

    v, transport = venue()
    v.place(
        OrderSpec(
            'XBTUSD',
            Side.BUY,
            1,
            OrderType.LIMIT,
            limit_price=10.0,
            extra={'oflags': 'post'},
        )
    )
    assert added(transport)['oflags'] == 'post'


def test_reduce_only_is_refused_on_spot():
    v, transport = venue()
    with pytest.raises(UnsupportedError):
        v.market('XBTUSD', Side.SELL, 1, reduce_only=True)
    assert transport.sent('AddOrder') == []


def test_the_published_names_cover_what_the_venue_sends():
    assert set(KRAKEN_ORDER_TYPES.values()) == {
        'market',
        'limit',
        'stop-loss',
        'stop-loss-limit',
        'trailing-stop',
    }
    assert {v for v in KRAKEN_TIF.values() if v} == {'GTC', 'IOC', 'GTD', 'FOK'}


# ── Kraken's errors arrive with HTTP 200 ────────────────────────────────────


@pytest.mark.parametrize(
    'code, error',
    [
        ('EOrder:Insufficient funds', RejectedError),
        ('EGeneral:Invalid arguments:volume', RejectedError),
        ('EAPI:Invalid key', AuthError),
        ('EAPI:Invalid signature', AuthError),
        ('EAPI:Invalid nonce', AuthError),
        ('EGeneral:Permission denied', AuthError),
        ('EAPI:Rate limit exceeded', ThrottledError),
        ('EOrder:Rate limit exceeded', ThrottledError),
        ('EQuery:Unknown asset pair', NotFoundError),
    ],
)
def test_krakens_error_strings_become_the_library_errors(code, error):
    v, _ = venue({'/0/private/AddOrder': err(code)})
    with pytest.raises(error):
        v.market('XBTUSD', Side.BUY, 1)


def test_service_unavailable_on_a_write_is_ambiguous_and_blocks_a_resend():
    v, transport = venue({'/0/private/AddOrder': err('EService:Unavailable')})
    with pytest.raises(TransportError) as caught:
        v.market('XBTUSD', Side.BUY, 1, client_order_id='once')
    assert caught.value.ambiguous
    with pytest.raises(UnresolvedOrderError):
        v.market('XBTUSD', Side.BUY, 1, client_order_id='once')
    assert len(transport.sent('AddOrder')) == 1


def test_a_dropped_connection_on_a_write_is_ambiguous():
    v, _ = venue(
        {'/0/private/AddOrder': TransportError('connection reset', ambiguous=False)}
    )
    with pytest.raises(TransportError) as caught:
        v.market('XBTUSD', Side.BUY, 1)
    assert caught.value.ambiguous and caught.value.venue == 'kraken'


def test_a_failed_read_is_not_ambiguous():
    v, _ = venue({'/0/private/OpenOrders': (502, b'<html>bad gateway</html>')})
    with pytest.raises(TransportError) as caught:
        v.list_orders()
    assert not caught.value.ambiguous


def test_a_secret_that_is_not_base64_is_a_config_error():
    transport = FakeTransport({})
    v = KrakenVenue(
        Env.LIVE, api_key='k', api_secret='not base64!', transport=transport
    )
    with pytest.raises(ConfigError, match='base64'):
        v.get_account()
    assert transport.calls == []


# ── reads ───────────────────────────────────────────────────────────────────


def test_the_account_reads_trade_balance_in_the_quote_asset():
    v, transport = venue(
        {
            '/0/private/TradeBalance': ok(
                {'eb': '25000.5', 'tb': '24000', 'n': '-12.5'}
            ),
            '/0/private/Balance': ok({'ZUSD': '4000.25', 'XXBT': '0.3'}),
        }
    )
    account = v.get_account()
    assert transport.sent('TradeBalance')[0].form['asset'] == 'ZUSD'
    assert (account.equity, account.cash, account.open_pnl) == (25000.5, 4000.25, -12.5)


def test_positions_are_balances_named_by_the_pair_against_the_quote():
    v, _ = venue(
        {
            '/0/private/Balance': ok(
                {'ZUSD': '4000', 'XXBT': '0.3', 'XETH': '0', 'XETH.B': '2', 'ZZZZ': '5'}
            )
        }
    )
    positions = v.list_positions()
    assert [(p.symbol, p.qty) for p in positions] == [('XBTUSD', 0.3)]
    assert v.get_position('XBT/USD').qty == 0.3
    assert v.get_position('ETHUSD') is None


def test_open_orders_are_read_from_descr():
    v, _ = venue(
        {
            '/0/private/OpenOrders': ok(
                {
                    'open': {
                        'OAAA-1': {
                            'status': 'open',
                            'vol': '0.5',
                            'vol_exec': '0.1',
                            'price': '61000',
                            'cl_ord_id': 'mine-1',
                            'descr': {
                                'pair': 'XBTUSD',
                                'type': 'sell',
                                'ordertype': 'stop-loss-limit',
                                'price': '59000',
                                'price2': '58900',
                            },
                        }
                    }
                }
            )
        }
    )
    (order,) = v.list_orders()
    assert order.id == 'OAAA-1' and order.symbol == 'XBTUSD' and order.side is Side.SELL
    assert order.order_type is OrderType.STOP_LIMIT
    assert (order.stop_price, order.limit_price) == (59000.0, 58900.0)
    assert (order.qty, order.filled_qty) == (0.5, 0.1)
    assert order.client_order_id == 'mine-1' and order.is_working


def test_get_order_asks_queryorders_and_reads_a_closed_order():
    v, transport = venue(
        {
            '/0/private/QueryOrders': ok(
                {
                    'OBBB-2': {
                        'status': 'closed',
                        'vol': '1',
                        'vol_exec': '1',
                        'price': '60500',
                        'descr': {
                            'pair': 'XBTUSD',
                            'type': 'buy',
                            'ordertype': 'limit',
                            'price': '60500',
                        },
                    }
                }
            )
        }
    )
    order = v.get_order('OBBB-2')
    assert transport.sent('QueryOrders')[0].form['txid'] == 'OBBB-2'
    assert order.is_done and order.avg_fill_price == 60500.0


def test_get_order_is_none_when_kraken_does_not_know_it():
    v, _ = venue({'/0/private/QueryOrders': err('EOrder:Invalid order')})
    assert v.get_order('nope') is None


def test_the_quote_reads_the_ticker_arrays():
    v, transport = venue(
        {
            '/0/public/Ticker': ok(
                {
                    'XXBTZUSD': {
                        'a': ['61000.9', '1', '1.000'],
                        'b': ['61000.1', '2', '2.000'],
                        'c': ['61000.5', '0.01'],
                    }
                }
            )
        }
    )
    quote = v.get_quote('XBTUSD')
    call = transport.sent('Ticker')[0]
    assert call.method == 'GET' and call.query == {'pair': 'XBTUSD'}
    assert 'API-Key' not in call.headers
    assert (quote.bid, quote.ask, quote.last) == (61000.1, 61000.9, 61000.5)


# ── cancel, amend, flatten ──────────────────────────────────────────────────


def test_cancel_sends_the_txid():
    v, transport = venue({'/0/private/CancelOrder': ok({'count': 1})})
    assert v.cancel('OAAA-1').is_done
    assert transport.sent('CancelOrder')[0].form['txid'] == 'OAAA-1'


def test_a_cancel_that_cancelled_nothing_is_not_found():
    v, _ = venue({'/0/private/CancelOrder': ok({'count': 0})})
    with pytest.raises(NotFoundError):
        v.cancel('OAAA-1')


def test_cancelling_an_unknown_order_is_not_found():
    v, _ = venue({'/0/private/CancelOrder': err('EOrder:Unknown order')})
    with pytest.raises(NotFoundError):
        v.cancel('gone')


def test_cancel_all_is_one_call():
    v, transport = venue(
        {
            '/0/private/OpenOrders': ok(
                {'open': {'OAAA-1': {'status': 'open', 'descr': {}}}}
            ),
            '/0/private/CancelAll': ok({'count': 1}),
        }
    )
    assert v.cancel_all() == ['OAAA-1']
    assert len(transport.sent('CancelAll')) == 1
    assert transport.sent('CancelOrder') == []


def test_modify_is_amendorder_with_krakens_names():
    v, transport = venue(
        {
            '/0/private/AmendOrder': ok({'amend_id': 'TXXX-1'}),
            '/0/private/QueryOrders': ok({}),
        }
    )
    v.modify('OAAA-1', qty=0.75, limit_price=60900.0, stop_price=61000.0)
    form = dict(transport.sent('AmendOrder')[0].form)
    form.pop('nonce')
    assert form == {
        'txid': 'OAAA-1',
        'order_qty': '0.75',
        'limit_price': '60900',
        'trigger_price': '61000',
    }


def test_modify_refuses_a_field_kraken_cannot_amend():
    v, transport = venue()
    with pytest.raises(ConfigError, match='time_in_force'):
        v.modify('OAAA-1', time_in_force='gtc')
    assert transport.sent('AmendOrder') == []


def test_flatten_sells_the_whole_base_balance_at_market():
    v, transport = venue({'/0/private/Balance': ok({'ZUSD': '10', 'XXBT': '0.3'})})
    v.flatten('XBTUSD')
    assert added(transport) == {
        'pair': 'XBTUSD',
        'type': 'sell',
        'ordertype': 'market',
        'volume': '0.3',
    }


def test_flatten_with_no_balance_is_not_found():
    v, _ = venue({'/0/private/Balance': ok({'ZUSD': '10'})})
    with pytest.raises(NotFoundError):
        v.flatten('XBTUSD')


# ── credentials ─────────────────────────────────────────────────────────────


def test_no_key_says_how_to_supply_one(monkeypatch):
    monkeypatch.delenv('KRAKEN_API_KEY', raising=False)
    monkeypatch.delenv('KRAKEN_API_SECRET', raising=False)
    with pytest.raises(ConfigError, match='credential_path'):
        KrakenVenue(Env.LIVE)._resolve_keys()


def test_keys_come_from_the_environment(monkeypatch):
    monkeypatch.setenv('KRAKEN_API_KEY', 'env-key')
    monkeypatch.setenv('KRAKEN_API_SECRET', SECRET)
    assert KrakenVenue(Env.LIVE)._resolve_keys() == ('env-key', SECRET)


@pytest.mark.skipif(os.name == 'nt', reason='Windows has no POSIX mode bits')
def test_a_key_file_others_can_read_is_refused(tmp_path):
    path = tmp_path / 'kraken.json'
    path.write_text(json.dumps({'KRAKEN_API_KEY': 'k', 'KRAKEN_API_SECRET': SECRET}))
    path.chmod(0o644)
    with pytest.raises(ConfigError, match='chmod 600'):
        KrakenVenue(Env.LIVE, credential_path=str(path))._resolve_keys()
    path.chmod(0o600)
    keys = KrakenVenue(Env.LIVE, credential_path=str(path))._resolve_keys()
    assert keys == ('k', SECRET)

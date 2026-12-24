"""Kraken Futures, against a fake transport. No socket is opened."""

from __future__ import annotations

import base64
import hashlib
import hmac

import pytest

from anybroker import (
    AuthError,
    ConfigError,
    DuplicateOrderError,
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
from anybroker.venues.kraken_futures import (
    KRAKEN_FUTURES_HOSTS,
    KRAKEN_FUTURES_ORDER_TYPES,
    KrakenFuturesVenue,
)
from fakes import FakeTransport

SECRET = base64.b64encode(b'not a real kraken futures secret').decode()


def ok(**fields):
    return {'result': 'success', 'serverTime': '2026-12-07T00:00:00Z', **fields}


def err(code):
    return {'result': 'error', 'error': code, 'serverTime': '2026-12-07T00:00:00Z'}


def placed(status='placed', **kw):
    return ok(sendStatus={'order_id': 'kf-1', 'status': status, **kw})


def venue(routes=None, env=Env.PAPER):
    table = {'/api/v3/sendorder': placed()}
    table.update(routes or {})
    transport = FakeTransport(table)
    v = KrakenFuturesVenue(
        env,
        api_key='kf-key',
        api_secret=SECRET,
        transport=transport,
        clock=lambda: 1700000000.0,
    )
    return v, transport


def sent(transport):
    return dict(transport.sent('sendorder')[-1].form)


# ── the request Kraken Futures receives ─────────────────────────────────────


def test_paper_is_the_demo_host_and_live_is_the_live_host():
    v, transport = venue()
    v.market('PF_XBTUSD', Side.BUY, 1)
    assert transport.calls[0].host == 'demo-futures.kraken.com'
    v, transport = venue(env=Env.LIVE)
    v.market('PF_XBTUSD', Side.BUY, 1)
    assert transport.calls[0].host == 'futures.kraken.com'
    assert set(KRAKEN_FUTURES_HOSTS) == {Env.LIVE, Env.PAPER}


def test_authent_signs_the_body_the_nonce_and_the_path_without_derivatives():
    v, transport = venue()
    v.limit('PF_XBTUSD', Side.BUY, 2, 61250.0)
    call = transport.sent('sendorder')[0]
    assert call.method == 'POST'
    assert call.path == '/derivatives/api/v3/sendorder'
    assert call.headers['APIKey'] == 'kf-key'
    nonce = call.headers['Nonce']
    digest = hashlib.sha256(
        (call.body.decode() + nonce + '/api/v3/sendorder').encode()
    ).digest()
    expected = hmac.new(base64.b64decode(SECRET), digest, hashlib.sha512).digest()
    assert call.headers['Authent'] == base64.b64encode(expected).decode()


def test_a_get_signs_its_query_string():
    v, transport = venue({'/api/v3/openorders': ok(openOrders=[])})
    v.list_orders()
    call = transport.calls[0]
    assert call.method == 'GET' and call.body is None
    digest = hashlib.sha256((call.headers['Nonce'] + '/api/v3/openorders').encode())
    expected = hmac.new(base64.b64decode(SECRET), digest.digest(), hashlib.sha512)
    assert call.headers['Authent'] == base64.b64encode(expected.digest()).decode()


def test_a_market_order_is_mkt():
    v, transport = venue()
    order = v.market('PF_XBTUSD', Side.SELL, 3)
    assert sent(transport) == {
        'symbol': 'PF_XBTUSD',
        'side': 'sell',
        'size': '3',
        'orderType': 'mkt',
    }
    assert order.id == 'kf-1' and order.status == 'placed' and order.is_working


@pytest.mark.parametrize(
    'tif, order_type',
    [
        (TimeInForce.DAY, 'lmt'),
        (TimeInForce.GTC, 'lmt'),
        (TimeInForce.IOC, 'ioc'),
        (TimeInForce.FOK, 'fok'),
    ],
)
def test_the_order_type_carries_the_time_in_force(tif, order_type):
    v, transport = venue()
    v.limit('PF_XBTUSD', Side.BUY, 1, 61250.5, time_in_force=tif)
    assert sent(transport) == {
        'symbol': 'PF_XBTUSD',
        'side': 'buy',
        'size': '1',
        'orderType': order_type,
        'limitPrice': '61250.5',
    }


def test_good_til_date_is_refused():
    v, transport = venue()
    with pytest.raises(UnsupportedError, match='lmt, ioc or fok'):
        v.limit(
            'PF_XBTUSD', Side.BUY, 1, 1.0, time_in_force=TimeInForce.GTD, good_til='x'
        )
    assert transport.calls == []


def test_a_stop_is_stp_with_a_stop_price_and_no_limit():
    v, transport = venue()
    v.stop('PF_XBTUSD', Side.SELL, 1, 59000.0)
    form = sent(transport)
    assert form['orderType'] == 'stp' and form['stopPrice'] == '59000'
    assert 'limitPrice' not in form


def test_a_stop_limit_is_stp_with_both_prices():
    v, transport = venue()
    v.stop_limit('PF_XBTUSD', Side.SELL, 1, 58900.0, 59000.0)
    form = sent(transport)
    assert form['orderType'] == 'stp'
    assert (form['stopPrice'], form['limitPrice']) == ('59000', '58900')


def test_a_trailing_stop_names_its_deviation_and_unit():
    v, transport = venue()
    v.trailing_stop('PF_XBTUSD', Side.SELL, 1, trail_amount=250.0)
    form = sent(transport)
    assert form['orderType'] == 'trailing_stop'
    assert form['trailingStopMaxDeviation'] == '250'
    assert form['trailingStopDeviationUnit'] == 'QUOTE_CURRENCY'
    assert 'stopPrice' not in form and 'limitPrice' not in form
    v.trailing_stop('PF_XBTUSD', Side.SELL, 2, trail_percent=1.5)
    form = sent(transport)
    assert form['trailingStopMaxDeviation'] == '1.5'
    assert form['trailingStopDeviationUnit'] == 'PERCENT'


def test_reduce_only_and_the_client_id_use_krakens_names():
    v, transport = venue()
    v.market('PF_XBTUSD', Side.SELL, 1, reduce_only=True, client_order_id='exit-1')
    form = sent(transport)
    assert form['reduceOnly'] == 'true' and form['cliOrdId'] == 'exit-1'


def test_extra_reaches_sendorder_for_the_types_with_no_neutral_name():
    v, transport = venue()
    v.place(
        OrderSpec(
            'PF_XBTUSD',
            Side.BUY,
            1,
            OrderType.LIMIT,
            limit_price=10.0,
            extra={'orderType': 'post'},
        )
    )
    assert sent(transport)['orderType'] == 'post'
    assert 'post' in KRAKEN_FUTURES_ORDER_TYPES


# ── a refusal arrives as result: success ────────────────────────────────────


@pytest.mark.parametrize(
    'status',
    [
        'insufficientAvailableFunds',
        'invalidSize',
        'wouldNotReducePosition',
        'marketSuspended',
    ],
)
def test_a_send_status_that_is_not_placed_is_a_rejection_naming_it(status):
    v, _ = venue({'/api/v3/sendorder': placed(status)})
    with pytest.raises(RejectedError, match=status):
        v.market('PF_XBTUSD', Side.BUY, 1)


def test_a_repeated_cliordid_is_a_duplicate():
    v, _ = venue({'/api/v3/sendorder': placed('clientOrderIdAlreadyExist')})
    with pytest.raises(DuplicateOrderError):
        v.market('PF_XBTUSD', Side.BUY, 1, client_order_id='entry-1')


@pytest.mark.parametrize(
    'code, error',
    [
        ('authenticationError', AuthError),
        ('nonceBelowThreshold', AuthError),
        ('apiLimitExceeded', ThrottledError),
        ('invalidArgument', RejectedError),
        ('insufficientFunds', RejectedError),
    ],
)
def test_error_results_become_the_library_errors(code, error):
    v, _ = venue({'/api/v3/sendorder': err(code)})
    with pytest.raises(error):
        v.market('PF_XBTUSD', Side.BUY, 1)


def test_unavailable_on_a_write_is_ambiguous_and_blocks_a_resend():
    v, transport = venue({'/api/v3/sendorder': err('Unavailable')})
    with pytest.raises(TransportError) as caught:
        v.market('PF_XBTUSD', Side.BUY, 1, client_order_id='once')
    assert caught.value.ambiguous
    with pytest.raises(UnresolvedOrderError):
        v.market('PF_XBTUSD', Side.BUY, 1, client_order_id='once')
    assert len(transport.sent('sendorder')) == 1


def test_an_unreadable_answer_to_a_read_is_not_ambiguous():
    v, _ = venue({'/api/v3/openorders': (503, b'<html>down</html>')})
    with pytest.raises(TransportError) as caught:
        v.list_orders()
    assert not caught.value.ambiguous


def test_a_redirect_is_reported_and_never_followed():
    v, transport = venue({'/api/v3/openorders': (301, b'<html>moved</html>')})
    with pytest.raises(TransportError, match='redirected') as caught:
        v.list_orders()
    assert not caught.value.ambiguous and len(transport.calls) == 1


# ── reads ───────────────────────────────────────────────────────────────────


def test_the_account_is_the_multi_collateral_account():
    v, _ = venue(
        {
            '/api/v3/accounts': ok(
                accounts={
                    'cash': {'type': 'cashAccount', 'balances': {'usd': 5}},
                    'flex': {
                        'type': 'multiCollateralMarginAccount',
                        'balanceValue': 9000.0,
                        'portfolioValue': 9100.5,
                        'totalUnrealized': 100.5,
                        'availableMargin': 8000.0,
                    },
                }
            )
        }
    )
    account = v.get_account()
    assert account.id == 'flex'
    assert (account.equity, account.cash, account.open_pnl) == (9100.5, 9000.0, 100.5)


def test_persistence_is_refused_because_every_account_is_called_flex(tmp_path):
    accounts = {'flex': {'type': 'multiCollateralMarginAccount'}}
    v, transport = venue({'/api/v3/accounts': ok(accounts=accounts)})
    path = tmp_path / 'state.db'
    with pytest.raises(UnsupportedError, match='krakenfutures'):
        v.enable_persistence(path)
    assert not path.exists() and transport.calls == []


def test_positions_are_signed_by_krakens_side():
    v, _ = venue(
        {
            '/api/v3/openpositions': ok(
                openPositions=[
                    {
                        'symbol': 'PF_XBTUSD',
                        'side': 'short',
                        'size': 4,
                        'price': 61000.0,
                        'unrealizedPnl': -3.0,
                    },
                    {'symbol': 'PF_ETHUSD', 'side': 'long', 'size': 2, 'price': 3000.0},
                ]
            )
        }
    )
    short, long = v.list_positions()
    assert (short.qty, short.avg_price, short.open_pnl) == (-4.0, 61000.0, -3.0)
    assert long.qty == 2.0 and v.get_position('pf_ethusd').symbol == 'PF_ETHUSD'


def test_open_orders_read_stop_where_stp_was_sent():
    v, _ = venue(
        {
            '/api/v3/openorders': ok(
                openOrders=[
                    {
                        'order_id': 'kf-9',
                        'cliOrdId': 'mine-9',
                        'status': 'untouched',
                        'side': 'sell',
                        'orderType': 'stop',
                        'symbol': 'PF_XBTUSD',
                        'stopPrice': 59000.0,
                        'filledSize': 0,
                        'unfilledSize': 3,
                        'reduceOnly': True,
                    },
                    {
                        'order_id': 'kf-10',
                        'status': 'partiallyFilled',
                        'side': 'buy',
                        'orderType': 'lmt',
                        'symbol': 'PF_XBTUSD',
                        'limitPrice': 60000.0,
                        'filledSize': 1,
                        'unfilledSize': 2,
                        'reduceOnly': False,
                    },
                ]
            )
        }
    )
    stop, limit = v.list_orders()
    assert stop.order_type is OrderType.STOP and stop.stop_price == 59000.0
    assert stop.is_working and stop.qty == 3.0 and stop.client_order_id == 'mine-9'
    assert limit.order_type is OrderType.LIMIT
    assert (limit.qty, limit.filled_qty) == (3.0, 1.0) and limit.is_working


def test_the_quote_is_public_and_unsigned():
    v, transport = venue(
        {
            '/api/v3/tickers': ok(
                tickers=[
                    {
                        'symbol': 'PF_XBTUSD',
                        'bid': 61000.0,
                        'ask': 61001.0,
                        'last': 61000.5,
                    }
                ]
            )
        }
    )
    quote = v.get_quote('pf_xbtusd')
    assert 'APIKey' not in transport.calls[0].headers
    assert (quote.bid, quote.ask, quote.last) == (61000.0, 61001.0, 61000.5)
    with pytest.raises(NotFoundError):
        v.get_quote('PF_NOPE')


# ── cancel, edit, flatten ───────────────────────────────────────────────────


def test_cancel_sends_order_id():
    v, transport = venue(
        {'/api/v3/cancelorder': ok(cancelStatus={'status': 'cancelled'})}
    )
    assert v.cancel('kf-1').is_done
    assert transport.sent('cancelorder')[0].form == {'order_id': 'kf-1'}


def test_cancelling_an_order_kraken_does_not_have_is_not_found():
    v, _ = venue({'/api/v3/cancelorder': ok(cancelStatus={'status': 'notFound'})})
    with pytest.raises(NotFoundError):
        v.cancel('gone')


def test_cancelling_a_filled_order_says_so():
    v, _ = venue({'/api/v3/cancelorder': ok(cancelStatus={'status': 'filled'})})
    with pytest.raises(RejectedError, match='already filled'):
        v.cancel('kf-1')


def test_cancel_all_is_one_call_and_returns_the_ids():
    v, transport = venue(
        {
            '/api/v3/cancelallorders': ok(
                cancelStatus={
                    'status': 'cancelled',
                    'cancelledOrders': [{'order_id': 'a'}, {'order_id': 'b'}],
                }
            )
        }
    )
    assert v.cancel_all() == ['a', 'b']
    assert len(transport.calls) == 1


def test_modify_is_editorder_with_krakens_names():
    v, transport = venue(
        {
            '/api/v3/editorder': ok(editStatus={'status': 'edited', 'orderId': 'kf-1'}),
            '/api/v3/openorders': ok(openOrders=[]),
        }
    )
    v.modify('kf-1', qty=5, limit_price=60500.0, stop_price=60000.0)
    assert transport.sent('editorder')[0].form == {
        'orderId': 'kf-1',
        'size': '5',
        'limitPrice': '60500',
        'stopPrice': '60000',
    }


def test_an_edit_kraken_declines_is_raised_with_its_status():
    v, _ = venue(
        {'/api/v3/editorder': ok(editStatus={'status': 'orderForEditNotFound'})}
    )
    with pytest.raises(NotFoundError):
        v.modify('gone', qty=1)
    v, _ = venue({'/api/v3/editorder': ok(editStatus={'status': 'invalidPrice'})})
    with pytest.raises(RejectedError, match='invalidPrice'):
        v.modify('kf-1', limit_price=1.0)


def test_modify_refuses_a_field_kraken_cannot_edit():
    v, transport = venue()
    with pytest.raises(ConfigError, match='time_in_force'):
        v.modify('kf-1', time_in_force='gtc')
    assert transport.calls == []


def test_flatten_is_a_reduce_only_market_order_against_the_position():
    v, transport = venue(
        {
            '/api/v3/openpositions': ok(
                openPositions=[
                    {'symbol': 'PF_XBTUSD', 'side': 'short', 'size': 4, 'price': 1.0}
                ]
            )
        }
    )
    v.flatten('PF_XBTUSD')
    assert sent(transport) == {
        'symbol': 'PF_XBTUSD',
        'side': 'buy',
        'size': '4',
        'orderType': 'mkt',
        'reduceOnly': 'true',
    }


def test_flatten_with_nothing_open_is_not_found():
    v, _ = venue({'/api/v3/openpositions': ok(openPositions=[])})
    with pytest.raises(NotFoundError):
        v.flatten('PF_XBTUSD')


def test_no_key_says_how_to_supply_one(monkeypatch):
    monkeypatch.delenv('KRAKEN_FUTURES_KEY', raising=False)
    monkeypatch.delenv('KRAKEN_FUTURES_SECRET', raising=False)
    with pytest.raises(ConfigError, match='credential_path'):
        KrakenFuturesVenue(Env.PAPER)._resolve_keys()

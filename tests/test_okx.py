"""OKX, against a fake transport. No socket is opened."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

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
from anybroker.venues.okx import OKX_HOSTS, OkxVenue
from fakes import FakeTransport

ORDER = '/api/v5/trade/order'
# A stand-in, not a credential: no test here reaches OKX.
PHRASE = 'x' * 8
ALGO = '/api/v5/trade/order-algo'


def ok(*rows):
    return {'code': '0', 'msg': '', 'data': list(rows)}


def refused(s_code, s_msg):
    return {
        'code': '1',
        'msg': 'All operations failed',
        'data': [{'sCode': s_code, 'sMsg': s_msg, 'ordId': ''}],
    }


def err(code, msg, status=200):
    return (status, {'code': code, 'msg': msg, 'data': []})


def pending(*orders, algos=()):
    def algo_route(call):
        return ok(*algos) if call.query.get('ordType') == 'trigger' else ok()

    return {
        '/api/v5/trade/orders-pending': ok(*orders),
        '/api/v5/trade/orders-algo-pending': algo_route,
    }


def venue(routes=None, env=Env.PAPER, **kw):
    def place(call):
        if call.path == ALGO:
            return ok({'algoId': 'algo-1', 'sCode': '0', 'sMsg': ''})
        return ok({'ordId': 'ord-1', 'clOrdId': '', 'sCode': '0', 'sMsg': ''})

    table = dict(routes or {})
    table.setdefault(ALGO, place)
    table.setdefault(ORDER, place)
    transport = FakeTransport(table)
    v = OkxVenue(
        env,
        api_key='okx-key',
        api_secret='okx-secret',
        passphrase=PHRASE,
        transport=transport,
        clock=lambda: 1607418537.715,
        **kw,
    )
    return v, transport


def posted(transport):
    return [c for c in transport.calls if c.method == 'POST'][-1]


# ── the request OKX receives ────────────────────────────────────────────────


def test_a_request_is_signed_the_way_okx_documents():
    v, transport = venue()
    v.limit('BTC-USDT', Side.BUY, 0.01, 61250.0)
    call = posted(transport)
    assert call.url == 'https://openapi.okx.com/api/v5/trade/order'
    assert call.headers['OK-ACCESS-KEY'] == 'okx-key'
    assert call.headers['OK-ACCESS-PASSPHRASE'] == PHRASE
    stamp = call.headers['OK-ACCESS-TIMESTAMP']
    assert stamp == '2020-12-08T09:08:57.715Z'
    prehash = stamp + 'POST' + '/api/v5/trade/order' + call.body.decode()
    digest = hmac.new(b'okx-secret', prehash.encode(), hashlib.sha256).digest()
    assert call.headers['OK-ACCESS-SIGN'] == base64.b64encode(digest).decode()


def test_a_get_signs_its_query_string_as_part_of_the_path():
    v, transport = venue(
        {
            '/api/v5/market/ticker': ok(
                {'instId': 'BTC-USDT', 'bidPx': '1', 'askPx': '2', 'last': '1.5'}
            )
        }
    )
    quote = v.get_quote('BTC-USDT')
    call = transport.calls[0]
    assert call.query == {'instId': 'BTC-USDT'} and call.body is None
    assert 'OK-ACCESS-KEY' not in call.headers
    assert (quote.bid, quote.ask, quote.last) == (1.0, 2.0, 1.5)


def test_paper_is_the_same_host_with_the_simulated_trading_header():
    v, transport = venue()
    v.market('BTC-USDT', Side.BUY, 1)
    assert posted(transport).headers['x-simulated-trading'] == '1'
    v, transport = venue(env=Env.LIVE)
    v.market('BTC-USDT', Side.BUY, 1)
    assert 'x-simulated-trading' not in posted(transport).headers
    assert posted(transport).host == 'openapi.okx.com'


@pytest.mark.parametrize('region, host', [('us', 'us.okx.com'), ('eea', 'eea.okx.com')])
def test_the_region_chooses_the_host(region, host):
    v, transport = venue(region=region)
    v.market('BTC-USDT', Side.BUY, 1)
    assert posted(transport).host == host
    assert OKX_HOSTS[region] == 'https://' + host


def test_an_unknown_region_is_refused():
    with pytest.raises(ConfigError, match='region'):
        OkxVenue(Env.PAPER, region='mars')


def test_a_spot_market_order_is_sized_in_the_base_currency():
    v, transport = venue()
    order = v.market('BTC-USDT', Side.BUY, 0.01)
    assert posted(transport).json == {
        'instId': 'BTC-USDT',
        'tdMode': 'cash',
        'side': 'buy',
        'sz': '0.01',
        'ordType': 'market',
        'tgtCcy': 'base_ccy',
    }
    assert order.id == 'ord-1' and order.status == 'live' and order.is_working


def test_a_swap_market_order_carries_no_tgtccy_and_the_chosen_tdmode():
    v, transport = venue(td_mode='cross')
    v.market('BTC-USDT-SWAP', Side.SELL, 3, reduce_only=True)
    assert posted(transport).json == {
        'instId': 'BTC-USDT-SWAP',
        'tdMode': 'cross',
        'side': 'sell',
        'sz': '3',
        'reduceOnly': True,
        'ordType': 'market',
    }


@pytest.mark.parametrize(
    'tif, ord_type',
    [
        (TimeInForce.DAY, 'limit'),
        (TimeInForce.GTC, 'limit'),
        (TimeInForce.IOC, 'ioc'),
        (TimeInForce.FOK, 'fok'),
    ],
)
def test_ordtype_carries_the_time_in_force(tif, ord_type):
    v, transport = venue()
    v.limit('BTC-USDT', Side.SELL, 0.5, 61250.5, time_in_force=tif)
    assert posted(transport).json == {
        'instId': 'BTC-USDT',
        'tdMode': 'cash',
        'side': 'sell',
        'sz': '0.5',
        'ordType': ord_type,
        'px': '61250.5',
    }


def test_good_til_date_is_refused():
    v, transport = venue()
    with pytest.raises(UnsupportedError, match='limit, ioc or fok'):
        v.limit(
            'BTC-USDT', Side.BUY, 1, 1.0, time_in_force=TimeInForce.GTD, good_til='x'
        )
    assert transport.calls == []


def test_a_stop_is_a_trigger_algo_order_that_fires_at_market():
    v, transport = venue()
    order = v.stop('BTC-USDT', Side.SELL, 0.1, 59000.0)
    call = posted(transport)
    assert call.path == ALGO
    assert call.json == {
        'instId': 'BTC-USDT',
        'tdMode': 'cash',
        'side': 'sell',
        'sz': '0.1',
        'ordType': 'trigger',
        'triggerPx': '59000',
        'orderPx': '-1',
    }
    assert order.id == 'algo-1'


def test_a_stop_limit_is_a_trigger_with_an_order_price():
    v, transport = venue()
    v.stop_limit('BTC-USDT', Side.SELL, 0.1, 58900.0, 59000.0)
    body = posted(transport).json
    assert (body['ordType'], body['triggerPx'], body['orderPx']) == (
        'trigger',
        '59000',
        '58900',
    )


def test_a_trailing_stop_is_move_order_stop_and_a_percent_becomes_a_ratio():
    v, transport = venue()
    v.trailing_stop('BTC-USDT-SWAP', Side.SELL, 1, trail_amount=250.0)
    body = posted(transport).json
    assert body['ordType'] == 'move_order_stop' and body['callbackSpread'] == '250'
    assert 'callbackRatio' not in body
    v.trailing_stop('BTC-USDT-SWAP', Side.SELL, 2, trail_percent=1.5)
    body = posted(transport).json
    assert body['callbackRatio'] == '0.015' and 'callbackSpread' not in body


def test_the_client_id_is_clordid_on_an_order_and_algoclordid_on_an_algo():
    v, transport = venue()
    v.market('BTC-USDT', Side.BUY, 1, client_order_id='entry001')
    assert posted(transport).json['clOrdId'] == 'entry001'
    v.stop('BTC-USDT', Side.SELL, 1, 10.0, client_order_id='stop001')
    assert posted(transport).json['algoClOrdId'] == 'stop001'


def test_a_client_id_okx_would_reject_is_refused_before_sending():
    v, transport = venue()
    with pytest.raises(ConfigError, match='letters and digits'):
        v.market('BTC-USDT', Side.BUY, 1, client_order_id='entry-001')
    assert transport.calls == []


def test_extra_overrides_with_okxs_own_names():
    v, transport = venue()
    v.place(
        OrderSpec(
            'BTC-USDT-SWAP',
            Side.BUY,
            1,
            OrderType.LIMIT,
            limit_price=10.0,
            extra={'tdMode': 'isolated', 'posSide': 'long', 'ordType': 'post_only'},
        )
    )
    body = posted(transport).json
    assert (body['tdMode'], body['posSide'], body['ordType']) == (
        'isolated',
        'long',
        'post_only',
    )


# ── errors ──────────────────────────────────────────────────────────────────


def test_a_refused_order_carries_the_item_code_and_message():
    v, _ = venue(
        {ORDER: refused('51008', 'Order failed. Insufficient USDT balance in account')}
    )
    with pytest.raises(RejectedError, match='51008') as caught:
        v.market('BTC-USDT', Side.BUY, 1)
    assert 'Insufficient USDT' in str(caught.value)


def test_a_repeated_clordid_is_a_duplicate():
    v, _ = venue({ORDER: refused('51016', 'Client order ID already exists.')})
    with pytest.raises(DuplicateOrderError):
        v.market('BTC-USDT', Side.BUY, 1, client_order_id='entry001')


@pytest.mark.parametrize(
    'answer, error',
    [
        (err('50011', 'Rate limit reached.'), ThrottledError),
        (err('50013', 'Systems are busy.', 429), ThrottledError),
        (err('50111', 'Invalid OK-ACCESS-KEY.', 401), AuthError),
        (err('50113', 'Invalid signature.', 401), AuthError),
        (err('50102', 'Timestamp request expired.', 401), AuthError),
        (
            err('50105', 'Request header "OK-ACCESS-PASSPHRASE" incorrect.', 401),
            AuthError,
        ),
        (err('51000', 'Parameter error'), RejectedError),
        (err('51001', "Instrument ID doesn't exist."), NotFoundError),
    ],
)
def test_okxs_codes_become_the_library_errors(answer, error):
    v, _ = venue({ORDER: answer})
    with pytest.raises(error):
        v.market('BTC-USDT', Side.BUY, 1)


@pytest.mark.parametrize(
    'answer',
    [
        err('50004', 'API endpoint request timeout.', 400),
        err('51149', 'Order timed out.', 500),
        err('50001', 'Service temporarily unavailable.', 503),
    ],
)
def test_the_codes_okx_says_prove_nothing_are_ambiguous_and_block_a_resend(answer):
    v, transport = venue({ORDER: answer})
    with pytest.raises(TransportError) as caught:
        v.market('BTC-USDT', Side.BUY, 1, client_order_id='once')
    assert caught.value.ambiguous
    with pytest.raises(UnresolvedOrderError):
        v.market('BTC-USDT', Side.BUY, 1, client_order_id='once')
    assert len(transport.calls) == 1


def test_a_failed_read_is_not_ambiguous():
    v, _ = venue({'/api/v5/trade/orders-pending': (502, b'<html>bad gateway</html>')})
    with pytest.raises(TransportError) as caught:
        v.list_orders()
    assert not caught.value.ambiguous


# ── reads ───────────────────────────────────────────────────────────────────

BALANCE = ok(
    {
        'totalEq': '25000.5',
        'upl': '-12.5',
        'details': [
            {'ccy': 'USDT', 'cashBal': '4000', 'availBal': '3900'},
            {'ccy': 'BTC', 'cashBal': '0.3', 'availBal': '0.3'},
            {'ccy': 'ETH', 'cashBal': '0', 'availBal': '0'},
        ],
    }
)


def test_the_account_reads_config_and_balance():
    v, _ = venue(
        {
            '/api/v5/account/config': ok(
                {'uid': '44705892343619584', 'posMode': 'net_mode'}
            ),
            '/api/v5/account/balance': BALANCE,
        }
    )
    account = v.get_account()
    assert account.id == '44705892343619584'
    assert (account.equity, account.cash, account.open_pnl) == (25000.5, 4000.0, -12.5)


def test_positions_are_signed_and_spot_balances_follow():
    v, _ = venue(
        {
            '/api/v5/account/positions': ok(
                {
                    'instId': 'BTC-USDT-SWAP',
                    'posSide': 'net',
                    'pos': '-4',
                    'avgPx': '61000',
                    'upl': '-3',
                    'mgnMode': 'cross',
                },
                {
                    'instId': 'ETH-USDT-SWAP',
                    'posSide': 'short',
                    'pos': '2',
                    'avgPx': '3000',
                    'upl': '1',
                    'mgnMode': 'isolated',
                },
                {'instId': 'SOL-USDT-SWAP', 'posSide': 'net', 'pos': '0'},
            ),
            '/api/v5/account/balance': BALANCE,
        }
    )
    positions = v.list_positions()
    assert [(p.symbol, p.qty) for p in positions] == [
        ('BTC-USDT-SWAP', -4.0),
        ('ETH-USDT-SWAP', -2.0),
        ('BTC-USDT', 0.3),
    ]


def test_orders_come_from_both_of_okxs_books():
    v, transport = venue(
        pending(
            {
                'ordId': 'ord-7',
                'instId': 'BTC-USDT',
                'side': 'buy',
                'ordType': 'limit',
                'sz': '0.5',
                'px': '60000',
                'accFillSz': '0.1',
                'avgPx': '59990',
                'state': 'partially_filled',
                'clOrdId': 'mine7',
            },
            algos=[
                {
                    'algoId': 'algo-7',
                    'instId': 'BTC-USDT',
                    'side': 'sell',
                    'ordType': 'trigger',
                    'sz': '0.5',
                    'triggerPx': '59000',
                    'ordPx': '-1',
                    'state': 'live',
                }
            ],
        )
    )
    limit, stop = v.list_orders()
    kinds = [c.query['ordType'] for c in transport.sent('orders-algo-pending')]
    assert kinds == ['trigger', 'move_order_stop', 'conditional,oco']
    assert limit.order_type is OrderType.LIMIT and limit.is_working
    assert (limit.qty, limit.filled_qty, limit.limit_price) == (0.5, 0.1, 60000.0)
    assert limit.client_order_id == 'mine7'
    assert stop.id == 'algo-7' and stop.order_type is OrderType.STOP
    assert stop.stop_price == 59000.0 and stop.limit_price is None and stop.is_working


def test_get_order_asks_with_the_instid_it_remembered():
    v, transport = venue(
        {
            '/api/v5/trade/order?': ok(
                {
                    'ordId': 'ord-1',
                    'instId': 'BTC-USDT',
                    'side': 'buy',
                    'ordType': 'limit',
                    'sz': '1',
                    'px': '10',
                    'accFillSz': '1',
                    'avgPx': '10',
                    'state': 'filled',
                }
            )
        }
    )
    v.limit('BTC-USDT', Side.BUY, 1, 10.0)
    order = v.get_order('ord-1')
    assert transport.calls[-1].query == {'instId': 'BTC-USDT', 'ordId': 'ord-1'}
    assert order.is_done and order.avg_fill_price == 10.0


def test_get_order_is_none_for_an_id_okx_does_not_have():
    v, _ = venue({**pending(), '/api/v5/trade/fills': ok(), ALGO + '?': NO_ORDER})
    assert v.get_order('nope') is None


FILLED = {
    'ordId': 'ord-7',
    'instId': 'BTC-USDT',
    'side': 'buy',
    'ordType': 'limit',
    'sz': '1',
    'px': '10',
    'accFillSz': '1',
    'avgPx': '10',
    'state': 'filled',
    'clOrdId': 'once',
}
NO_ORDER = err('51603', 'Order does not exist')


def test_a_finished_order_is_read_when_you_name_its_symbol():
    v, transport = venue({ORDER + '?': ok({**FILLED, 'state': 'canceled'})})
    order = v.get_order('ord-7', symbol='BTC-USDT')
    assert order.status == 'canceled' and order.symbol == 'BTC-USDT'
    assert [c.query for c in transport.calls] == [
        {'instId': 'BTC-USDT', 'ordId': 'ord-7'}
    ]


def test_a_filled_order_is_found_through_its_fills():
    v, transport = venue(
        {
            **pending(),
            '/api/v5/trade/fills': ok({'ordId': 'ord-7', 'instId': 'BTC-USDT'}),
            ORDER + '?': ok(FILLED),
        }
    )
    order = v.get_order('ord-7')
    assert order.is_done and order.filled_qty == 1.0
    assert transport.sent('/trade/fills')[0].query == {'ordId': 'ord-7'}


def test_a_fill_of_some_other_order_names_no_symbol():
    v, transport = venue(
        {
            **pending(),
            '/api/v5/trade/fills': ok({'ordId': 'ord-8', 'instId': 'ETH-USDT'}),
            ALGO + '?': NO_ORDER,
        }
    )
    assert v.get_order('ord-7') is None
    assert transport.sent(ORDER + '?') == []


def test_a_finished_algo_order_is_read_by_its_algoid():
    v, _ = venue(
        {
            **pending(),
            '/api/v5/trade/fills': ok(),
            ALGO + '?': ok(
                {
                    'algoId': 'algo-7',
                    'instId': 'BTC-USDT',
                    'side': 'sell',
                    'ordType': 'trigger',
                    'sz': '1',
                    'triggerPx': '9',
                    'ordPx': '-1',
                    'state': 'canceled',
                }
            ),
        }
    )
    order = v.get_order('algo-7')
    assert order.is_done and order.order_type is OrderType.STOP


@pytest.mark.parametrize('state', ['filled', 'canceled'])
def test_an_unanswered_order_is_reconciled_after_a_restart(state, tmp_path):
    account = {
        '/api/v5/account/config': ok({'uid': '44705892343619584'}),
        '/api/v5/account/balance': ok({'details': []}),
    }
    path = tmp_path / 'state.db'
    first, _ = venue({**account, ORDER: err('50004', 'timeout', 400)})
    first.enable_persistence(path)
    with pytest.raises(TransportError):
        first.limit('BTC-USDT', Side.BUY, 1, 10.0, client_order_id='once')

    second, transport = venue(
        {
            **account,
            **pending(),
            '/api/v5/trade/fills': ok(),
            ORDER + '?': ok({**FILLED, 'state': state}),
        }
    )
    second.enable_persistence(path)
    assert second.reconcile('once', order_id='ord-7').state == 'submitted'
    assert second.unresolved() == []
    # Its symbol is on record now, so a plain read finds it as well.
    assert second.get_order('ord-7').status == state
    assert [c for c in transport.calls if c.method == 'POST'] == []


def test_cancel_and_amend_reach_an_order_the_pending_list_left_out():
    v, transport = venue(
        {
            **pending(),
            '/api/v5/trade/cancel-order': ok({'ordId': 'ord-7', 'sCode': '0'}),
            '/api/v5/trade/amend-order': ok({'ordId': 'ord-7', 'sCode': '0'}),
            ORDER + '?': ok({**FILLED, 'state': 'live'}),
        }
    )
    v.modify('ord-7', symbol='BTC-USDT', limit_price=11)
    v.cancel('ord-7', symbol='BTC-USDT')
    amend, cancel = [c.json for c in transport.calls if c.method == 'POST']
    assert amend == {'instId': 'BTC-USDT', 'ordId': 'ord-7', 'newPx': '11'}
    assert cancel == {'instId': 'BTC-USDT', 'ordId': 'ord-7'}


def test_cancel_with_a_symbol_still_sends_a_stop_to_the_algo_book():
    stop = {
        'algoId': 'algo-7',
        'instId': 'BTC-USDT',
        'side': 'sell',
        'ordType': 'trigger',
        'state': 'live',
    }
    v, transport = venue(
        {
            **pending(algos=[stop]),
            '/api/v5/trade/cancel-algos': ok({'algoId': 'algo-7', 'sCode': '0'}),
        }
    )
    v.cancel('algo-7', symbol='BTC-USDT')
    assert posted(transport).path == '/api/v5/trade/cancel-algos'


# ── cancel, amend, flatten ──────────────────────────────────────────────────


def test_cancel_sends_the_instid_with_the_ordid():
    v, transport = venue(
        {'/api/v5/trade/cancel-order': ok({'ordId': 'ord-1', 'sCode': '0'})}
    )
    v.limit('BTC-USDT', Side.BUY, 1, 10.0)
    assert v.cancel('ord-1').is_done
    assert posted(transport).json == {'instId': 'BTC-USDT', 'ordId': 'ord-1'}


def test_cancelling_an_algo_order_goes_to_cancel_algos_as_an_array():
    v, transport = venue(
        {'/api/v5/trade/cancel-algos': ok({'algoId': 'algo-1', 'sCode': '0'})}
    )
    v.stop('BTC-USDT', Side.SELL, 1, 10.0)
    v.cancel('algo-1')
    call = posted(transport)
    assert call.path == '/api/v5/trade/cancel-algos'
    assert call.json == [{'instId': 'BTC-USDT', 'algoId': 'algo-1'}]


def test_cancel_finds_the_instid_of_an_order_it_did_not_place():
    routes = pending(
        {
            'ordId': 'ord-7',
            'instId': 'ETH-USDT',
            'side': 'buy',
            'ordType': 'limit',
            'sz': '1',
            'state': 'live',
        }
    )
    routes['/api/v5/trade/cancel-order'] = ok({'ordId': 'ord-7', 'sCode': '0'})
    v, transport = venue(routes)
    v.cancel('ord-7')
    assert posted(transport).json == {'instId': 'ETH-USDT', 'ordId': 'ord-7'}


def test_cancelling_an_order_okx_does_not_have_is_not_found():
    v, _ = venue(pending())
    with pytest.raises(NotFoundError):
        v.cancel('gone')
    v, _ = venue(
        {'/api/v5/trade/cancel-order': refused('51400', 'Order cancellation failed')}
    )
    v.limit('BTC-USDT', Side.BUY, 1, 10.0)
    with pytest.raises(NotFoundError):
        v.cancel('ord-1')


def test_modify_is_amend_order_with_newsz_and_newpx():
    v, transport = venue(
        {
            '/api/v5/trade/amend-order': ok({'ordId': 'ord-1', 'sCode': '0'}),
            '/api/v5/trade/order?': ok(),
        }
    )
    v.limit('BTC-USDT', Side.BUY, 1, 10.0)
    v.modify('ord-1', qty=2, limit_price=11.5)
    assert transport.sent('amend-order')[0].json == {
        'instId': 'BTC-USDT',
        'ordId': 'ord-1',
        'newSz': '2',
        'newPx': '11.5',
    }


def test_an_algo_order_is_not_amended_here():
    v, transport = venue()
    v.stop('BTC-USDT', Side.SELL, 1, 10.0)
    with pytest.raises(UnsupportedError, match='cancel and replace'):
        v.modify('algo-1', qty=2)
    assert transport.sent('amend') == []


def test_modify_refuses_a_field_okx_cannot_amend():
    v, _ = venue()
    v.limit('BTC-USDT', Side.BUY, 1, 10.0)
    with pytest.raises(ConfigError, match='stop_price'):
        v.modify('ord-1', stop_price=1.0)


def test_flattening_a_derivative_uses_close_position():
    v, transport = venue(
        {
            '/api/v5/account/positions': ok(
                {
                    'instId': 'BTC-USDT-SWAP',
                    'posSide': 'short',
                    'pos': '4',
                    'mgnMode': 'isolated',
                }
            ),
            '/api/v5/account/balance': ok({'details': []}),
            '/api/v5/trade/close-position': ok(
                {'instId': 'BTC-USDT-SWAP', 'posSide': 'short'}
            ),
        }
    )
    order = v.flatten('BTC-USDT-SWAP')
    assert posted(transport).json == {
        'instId': 'BTC-USDT-SWAP',
        'mgnMode': 'isolated',
        'posSide': 'short',
    }
    assert order.side is Side.BUY and order.qty == 4.0


def test_flattening_spot_sells_the_balance_at_market():
    v, transport = venue(
        {'/api/v5/account/positions': ok(), '/api/v5/account/balance': BALANCE}
    )
    v.flatten('BTC-USDT')
    body = posted(transport).json
    assert (body['side'], body['sz'], body['ordType'], body['tgtCcy']) == (
        'sell',
        '0.3',
        'market',
        'base_ccy',
    )


def test_flatten_with_nothing_open_is_not_found():
    v, _ = venue({'/api/v5/account/positions': ok(), '/api/v5/account/balance': ok()})
    with pytest.raises(NotFoundError):
        v.flatten('BTC-USDT')


# ── credentials ─────────────────────────────────────────────────────────────


def test_no_key_says_how_to_supply_one(monkeypatch):
    for name in ('OKX_API_KEY', 'OKX_API_SECRET', 'OKX_API_PASSPHRASE'):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigError, match='passphrase'):
        OkxVenue(Env.PAPER)._resolve_keys()


def test_the_key_file_needs_all_three_values(tmp_path):
    path = tmp_path / 'okx.json'
    path.write_text(json.dumps({'OKX_API_KEY': 'k', 'OKX_API_SECRET': 's'}))
    path.chmod(0o600)
    with pytest.raises(ConfigError, match='OKX_API_PASSPHRASE'):
        OkxVenue(Env.PAPER, credential_path=str(path))._resolve_keys()
    path.write_text(
        json.dumps(
            {'OKX_API_KEY': 'k', 'OKX_API_SECRET': 's', 'OKX_API_PASSPHRASE': 'p'}
        )
    )
    keys = OkxVenue(Env.PAPER, credential_path=str(path))._resolve_keys()
    assert keys == ('k', 's', 'p')

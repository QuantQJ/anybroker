"""Tradier, against a fake transport. No socket is opened."""

from __future__ import annotations

import json
import os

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
from anybroker.venues.tradier import (
    TRADIER_DURATIONS,
    TRADIER_HOSTS,
    TRADIER_ORDER_TYPES,
    TradierVenue,
)
from fakes import FakeTransport

ORDERS = '/v1/accounts/VA000001/orders'


def venue(routes=None, env=Env.PAPER, account_id='VA000001'):
    table = dict(routes or {})
    table.setdefault(
        ORDERS, {'order': {'id': 257459, 'status': 'ok', 'partner_id': 'p'}}
    )
    transport = FakeTransport(table)
    v = TradierVenue(env, token='tok', account_id=account_id, transport=transport)
    return v, transport


def sent(transport):
    return [c for c in transport.calls if c.method == 'POST'][-1].form


# ── the request Tradier receives ────────────────────────────────────────────


def test_paper_is_the_sandbox_host_and_live_is_the_api_host():
    v, transport = venue()
    v.market('AAPL', Side.BUY, 10)
    assert transport.calls[0].host == 'sandbox.tradier.com'
    v, transport = venue(env=Env.LIVE)
    v.market('AAPL', Side.BUY, 10)
    assert transport.calls[0].host == 'api.tradier.com'
    assert set(TRADIER_HOSTS) == {Env.LIVE, Env.PAPER}


def test_a_request_carries_the_bearer_token_and_asks_for_json():
    v, transport = venue()
    v.market('AAPL', Side.BUY, 10)
    call = transport.calls[0]
    assert call.method == 'POST' and call.path == ORDERS
    assert call.headers['Authorization'] == 'Bearer tok'
    assert call.headers['Accept'] == 'application/json'
    assert call.headers['Content-Type'] == 'application/x-www-form-urlencoded'


def test_a_market_order_uses_tradiers_own_field_names():
    v, transport = venue()
    order = v.market('aapl', Side.BUY, 10)
    assert sent(transport) == {
        'class': 'equity',
        'symbol': 'AAPL',
        'side': 'buy',
        'quantity': '10',
        'type': 'market',
        'duration': 'day',
    }
    assert order.id == '257459' and order.status == 'pending' and order.is_working


def test_a_limit_order_puts_the_limit_in_price():
    v, transport = venue()
    v.limit('AAPL', Side.SELL, 5, 201.25, time_in_force=TimeInForce.GTC)
    form = sent(transport)
    assert (form['type'], form['side'], form['duration']) == ('limit', 'sell', 'gtc')
    assert form['price'] == '201.25' and 'stop' not in form


def test_a_stop_puts_the_trigger_in_stop():
    v, transport = venue()
    v.stop('AAPL', Side.SELL, 5, 190.0)
    form = sent(transport)
    assert form['type'] == 'stop' and form['stop'] == '190' and 'price' not in form


def test_a_stop_limit_sends_both():
    v, transport = venue()
    v.stop_limit('AAPL', Side.SELL, 5, 189.5, 190.0)
    form = sent(transport)
    assert form['type'] == 'stop_limit'
    assert (form['price'], form['stop']) == ('189.5', '190')


def test_the_client_order_id_travels_as_tag():
    v, transport = venue()
    order = v.market('AAPL', Side.BUY, 1, client_order_id='entry-001')
    assert sent(transport)['tag'] == 'entry-001'
    assert order.client_order_id == 'entry-001'


def test_a_sell_is_never_guessed_to_be_a_short_sale():
    v, transport = venue()
    v.market('AAPL', Side.SELL, 10)
    assert sent(transport)['side'] == 'sell'
    v, transport = venue()
    v.market('AAPL', Side.SELL, 10, extra={'side': 'sell_short'})
    assert sent(transport)['side'] == 'sell_short'
    v.market('AAPL', Side.BUY, 10, extra={'side': 'buy_to_cover'})
    assert sent(transport)['side'] == 'buy_to_cover'


def test_the_extended_sessions_are_reached_through_extra():
    v, transport = venue()
    v.limit('AAPL', Side.BUY, 1, 200.0, extra={'duration': 'pre'})
    assert sent(transport)['duration'] == 'pre'


def test_an_option_order_is_named_in_tradiers_terms():
    v, transport = venue()
    order = v.place(
        OrderSpec(
            'SPY',
            Side.BUY,
            2,
            OrderType.LIMIT,
            limit_price=1.5,
            extra={
                'class': 'option',
                'option_symbol': 'SPY261218C00600000',
                'side': 'buy_to_open',
            },
        )
    )
    assert sent(transport) == {
        'class': 'option',
        'symbol': 'SPY',
        'option_symbol': 'SPY261218C00600000',
        'side': 'buy_to_open',
        'quantity': '2',
        'type': 'limit',
        'duration': 'day',
        'price': '1.5',
    }
    assert order.symbol == 'SPY261218C00600000'


def test_an_option_order_with_an_equity_side_is_refused_before_sending():
    v, transport = venue()
    with pytest.raises(ConfigError, match='buy_to_open'):
        v.place(
            OrderSpec(
                'SPY',
                Side.BUY,
                1,
                OrderType.MARKET,
                extra={'class': 'option', 'option_symbol': 'SPY261218C00600000'},
            )
        )
    with pytest.raises(ConfigError, match='option_symbol'):
        v.place(
            OrderSpec(
                'SPY',
                Side.BUY,
                1,
                OrderType.MARKET,
                extra={'class': 'option', 'side': 'buy_to_open'},
            )
        )
    assert transport.calls == []


# ── what Tradier does not have is refused, not substituted ──────────────────


@pytest.mark.parametrize('tif', [TimeInForce.IOC, TimeInForce.FOK])
def test_a_time_in_force_tradier_does_not_have_is_refused(tif):
    v, transport = venue()
    with pytest.raises(UnsupportedError, match='day, gtc, pre and post'):
        v.limit('AAPL', Side.BUY, 1, 200.0, time_in_force=tif)
    assert transport.calls == []


def test_a_fractional_quantity_is_refused():
    v, transport = venue()
    with pytest.raises(UnsupportedError, match='whole-number'):
        v.market('AAPL', Side.BUY, 1.5)
    assert transport.calls == []


def test_a_trailing_stop_is_refused():
    v, transport = venue()
    with pytest.raises(UnsupportedError):
        v.trailing_stop('AAPL', Side.SELL, 1, trail_amount=2.0)
    assert transport.calls == []


def test_reduce_only_is_refused():
    v, transport = venue()
    with pytest.raises(UnsupportedError, match='buy_to_cover'):
        v.market('AAPL', Side.SELL, 1, reduce_only=True)
    assert transport.calls == []


def test_the_published_names_cover_what_the_venue_sends():
    assert set(TRADIER_ORDER_TYPES.values()) == {
        'market',
        'limit',
        'stop',
        'stop_limit',
    }
    assert set(TRADIER_DURATIONS.values()) == {'day', 'gtc'}


# ── errors ──────────────────────────────────────────────────────────────────


def test_a_refused_order_carries_tradiers_reasons():
    body = {
        'errors': {
            'error': [
                'Backoffice rejected override of the order.',
                'InsufficientBuyingPower',
            ]
        }
    }
    v, _ = venue({ORDERS: (400, body)})
    with pytest.raises(RejectedError, match='InsufficientBuyingPower'):
        v.market('AAPL', Side.BUY, 1)


def test_errors_in_a_200_body_are_still_a_refusal():
    v, _ = venue({ORDERS: {'errors': {'error': 'Sell order cannot be placed'}}})
    with pytest.raises(RejectedError, match='Sell order cannot be placed'):
        v.market('AAPL', Side.SELL, 1)


def test_a_bad_token_is_an_auth_error_even_though_the_body_is_not_json():
    v, _ = venue({ORDERS: (401, b'Invalid Access Token')})
    with pytest.raises(AuthError):
        v.market('AAPL', Side.BUY, 1)


def test_a_quota_violation_arrives_as_a_400_and_is_throttling():
    body = {
        'fault': {'faultstring': 'Rate limit quota violation. Quota limit exceeded.'}
    }
    v, _ = venue({ORDERS: (400, body)})
    with pytest.raises(ThrottledError):
        v.market('AAPL', Side.BUY, 1)


def test_a_server_error_on_a_write_is_ambiguous_and_blocks_a_resend():
    v, transport = venue({ORDERS: (502, b'<html>bad gateway</html>')})
    with pytest.raises(TransportError) as caught:
        v.market('AAPL', Side.BUY, 1, client_order_id='once')
    assert caught.value.ambiguous
    with pytest.raises(UnresolvedOrderError):
        v.market('AAPL', Side.BUY, 1, client_order_id='once')
    assert len(transport.calls) == 1


def test_an_answer_with_no_order_id_is_ambiguous():
    v, _ = venue({ORDERS: {'order': {'status': 'ok'}}})
    with pytest.raises(TransportError) as caught:
        v.market('AAPL', Side.BUY, 1)
    assert caught.value.ambiguous


def test_a_failed_read_is_not_ambiguous():
    v, _ = venue({ORDERS: (503, b'down')})
    with pytest.raises(TransportError) as caught:
        v.list_orders()
    assert not caught.value.ambiguous


# ── reads ───────────────────────────────────────────────────────────────────


def test_the_only_account_on_the_profile_is_used():
    v, transport = venue(
        {
            '/v1/user/profile': {
                'profile': {'account': {'account_number': 'VA000001'}}
            },
            '/balances': {
                'balances': {
                    'account_number': 'VA000001',
                    'total_equity': 25000.5,
                    'total_cash': 4000,
                    'open_pl': -12.5,
                }
            },
        },
        account_id=None,
    )
    account = v.get_account()
    assert transport.calls[1].path == '/v1/accounts/VA000001/balances'
    assert account.id == 'VA000001'
    assert (account.equity, account.cash, account.open_pnl) == (25000.5, 4000.0, -12.5)


def test_several_accounts_must_be_chosen_between():
    profile = {
        'profile': {'account': [{'account_number': 'A1'}, {'account_number': 'A2'}]}
    }
    v, _ = venue({'/v1/user/profile': profile}, account_id=None)
    with pytest.raises(ConfigError, match='2 accounts'):
        v.get_account()


def test_positions_come_as_one_object_an_array_or_the_string_null():
    one = {
        'positions': {
            'position': {'symbol': 'AAPL', 'quantity': 10.0, 'cost_basis': 2000.0}
        }
    }
    v, _ = venue({'/positions': one})
    (position,) = v.list_positions()
    assert (position.symbol, position.qty, position.avg_price) == ('AAPL', 10.0, 200.0)
    many = {
        'positions': {
            'position': [
                {'symbol': 'AAPL', 'quantity': 10.0, 'cost_basis': 2000.0},
                {'symbol': 'TSLA', 'quantity': -4.0, 'cost_basis': -1000.0},
            ]
        }
    }
    v, _ = venue({'/positions': many})
    short = v.get_position('tsla')
    assert short.qty == -4.0 and short.avg_price == 250.0 and short.side is Side.SELL
    v, _ = venue({'/positions': {'positions': 'null'}})
    assert v.list_positions() == []


def test_orders_are_read_from_tradiers_fields():
    body = {
        'orders': {
            'order': [
                {
                    'id': 1,
                    'type': 'stop_limit',
                    'symbol': 'AAPL',
                    'side': 'sell_short',
                    'quantity': 10.0,
                    'status': 'open',
                    'price': 189.5,
                    'stop_price': 190.0,
                    'exec_quantity': 0.0,
                    'avg_fill_price': 0.0,
                    'tag': 'mine-1',
                },
                {
                    'id': 2,
                    'type': 'market',
                    'symbol': 'AAPL',
                    'side': 'buy_to_cover',
                    'quantity': 3.0,
                    'status': 'filled',
                    'exec_quantity': 3.0,
                    'avg_fill_price': 188.0,
                },
                {
                    'id': 3,
                    'type': 'limit',
                    'symbol': 'SPY',
                    'option_symbol': 'SPY261218C00600000',
                    'side': 'buy_to_open',
                    'quantity': 1.0,
                    'status': 'canceled',
                    'price': 1.5,
                },
            ]
        }
    }
    v, transport = venue({ORDERS: body})
    first, second, third = v.list_orders()
    assert transport.calls[0].query == {'includeTags': 'true'}
    assert first.order_type is OrderType.STOP_LIMIT and first.side is Side.SELL
    assert (first.limit_price, first.stop_price) == (189.5, 190.0)
    assert first.client_order_id == 'mine-1' and first.is_working
    assert second.side is Side.BUY and second.is_done and second.avg_fill_price == 188.0
    assert third.symbol == 'SPY261218C00600000' and third.is_done
    assert [o.id for o in v.working_orders()] == ['1']


def test_no_orders_is_the_string_null():
    v, _ = venue({ORDERS: {'orders': 'null'}})
    assert v.list_orders() == []


def test_get_order_reads_one_and_is_none_when_tradier_has_none():
    v, transport = venue(
        {
            ORDERS + '/7': {
                'order': {
                    'id': 7,
                    'type': 'limit',
                    'symbol': 'AAPL',
                    'side': 'buy',
                    'quantity': 1.0,
                    'status': 'partially_filled',
                    'price': 200.0,
                    'exec_quantity': 0.0,
                }
            }
        }
    )
    assert v.get_order(7).is_working
    assert transport.calls[0].path == ORDERS + '/7'
    v, _ = venue({ORDERS + '/8': (404, b'not found')})
    assert v.get_order(8) is None


def test_the_quote_is_one_object_and_an_unmatched_symbol_is_not_found():
    v, transport = venue(
        {
            '/v1/markets/quotes': {
                'quotes': {
                    'quote': {
                        'symbol': 'AAPL',
                        'bid': 200.1,
                        'ask': 200.2,
                        'last': 200.15,
                    }
                }
            }
        }
    )
    quote = v.get_quote('AAPL')
    assert transport.calls[0].query == {'symbols': 'AAPL'}
    assert (quote.bid, quote.ask, quote.last) == (200.1, 200.2, 200.15)
    v, _ = venue(
        {'/v1/markets/quotes': {'quotes': {'unmatched_symbols': {'symbol': 'NOPE'}}}}
    )
    with pytest.raises(NotFoundError):
        v.get_quote('NOPE')


# ── cancel, change, flatten ─────────────────────────────────────────────────


def test_cancel_is_a_delete_on_the_order():
    v, transport = venue({ORDERS + '/7': {'order': {'id': 7, 'status': 'ok'}}})
    assert v.cancel(7).status == 'pending_cancel'
    call = transport.calls[0]
    assert call.method == 'DELETE' and call.path == ORDERS + '/7' and call.body is None


def test_change_is_a_put_with_tradiers_names():
    v, transport = venue({ORDERS + '/7': {'order': {'id': 7, 'status': 'ok'}}})
    v.modify(7, limit_price=201.0, stop_price=199.0, time_in_force=TimeInForce.GTC)
    call = transport.calls[0]
    assert call.method == 'PUT' and call.path == ORDERS + '/7'
    assert call.form == {'price': '201', 'stop': '199', 'duration': 'gtc'}


def test_a_quantity_cannot_be_changed():
    v, transport = venue()
    with pytest.raises(ConfigError, match='cancel'):
        v.modify(7, qty=5)
    assert transport.calls == []


def test_flatten_sells_a_long_and_covers_a_short():
    long = {
        'positions': {
            'position': {'symbol': 'AAPL', 'quantity': 10.0, 'cost_basis': 2000.0}
        }
    }
    v, transport = venue({'/positions': long})
    v.flatten('AAPL')
    form = sent(transport)
    assert (form['side'], form['quantity'], form['type']) == ('sell', '10', 'market')
    short = {
        'positions': {
            'position': {'symbol': 'TSLA', 'quantity': -4.0, 'cost_basis': -1000.0}
        }
    }
    v, transport = venue({'/positions': short})
    v.flatten('TSLA')
    form = sent(transport)
    assert (form['side'], form['quantity']) == ('buy_to_cover', '4')


def test_flatten_with_nothing_open_is_not_found():
    v, _ = venue({'/positions': {'positions': 'null'}})
    with pytest.raises(NotFoundError):
        v.flatten('AAPL')


# ── credentials ─────────────────────────────────────────────────────────────


def test_no_token_says_how_to_supply_one(monkeypatch):
    monkeypatch.delenv('TRADIER_TOKEN', raising=False)
    with pytest.raises(ConfigError, match='credential_path'):
        TradierVenue(Env.PAPER)._resolve_token()


@pytest.mark.skipif(os.name == 'nt', reason='Windows has no POSIX mode bits')
def test_the_key_file_supplies_the_token_and_the_account(tmp_path):
    path = tmp_path / 'tradier.json'
    path.write_text(json.dumps({'TRADIER_TOKEN': 't', 'TRADIER_ACCOUNT_ID': 'VA9'}))
    path.chmod(0o644)
    with pytest.raises(ConfigError, match='chmod 600'):
        TradierVenue(Env.PAPER, credential_path=str(path))._resolve_token()
    path.chmod(0o600)
    v = TradierVenue(Env.PAPER, credential_path=str(path))
    assert v._resolve_token() == 't' and v._account() == 'VA9'

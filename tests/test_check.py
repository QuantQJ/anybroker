"""The paper lifecycle check, against a venue that lives in memory."""

from __future__ import annotations

import json

import pytest

from anybroker import (
    Account,
    AuthError,
    Capabilities,
    Env,
    Order,
    Position,
    Quote,
    RejectedError,
    Side,
    TransportError,
    UnsupportedError,
    Venue,
)
from anybroker import check as check_module
from anybroker.check import main, run_check
from anybroker.venues.okx import OkxVenue
from fakes import FakeTransport


class MemoryVenue(Venue):
    name = 'memory'
    capabilities = Capabilities(supports_paper=True)

    def __init__(
        self, env=Env.PAPER, *, bid=99.0, ask=101.0, faults=None, new_id_on_modify=False
    ):
        super().__init__(env)
        self.bid, self.ask = bid, ask
        self.faults = dict(faults or {})
        self.new_id_on_modify = new_id_on_modify
        self.orders: dict[str, Order] = {}
        self.positions: list[Position] = []
        self.calls: list[str] = []
        self.closed = False

    def _hit(self, name):
        self.calls.append(name)
        fault = self.faults.get(name)
        if fault is not None:
            raise fault

    def connect(self):
        self._hit('connect')
        return self

    def close(self):
        self.closed = True

    def get_account(self):
        self._hit('account')
        return Account(id='SECRET-ACCOUNT-9', venue=self.name)

    def list_positions(self):
        self._hit('positions')
        return list(self.positions)

    def list_orders(self):
        self._hit('orders')
        return list(self.orders.values())

    def get_order(self, order_id):
        self._hit('get_order')
        return self.orders.get(str(order_id))

    def get_quote(self, symbol):
        self._hit('quote')
        return Quote(symbol=symbol, venue=self.name, bid=self.bid, ask=self.ask)

    def _place(self, spec):
        self._hit('place')
        order = Order(
            id=str(len(self.orders) + 1),
            venue=self.name,
            symbol=spec.symbol,
            side=spec.side,
            qty=spec.qty,
            status='open',
            limit_price=spec.limit_price,
            client_order_id=spec.client_order_id,
        )
        self.orders[order.id] = order
        return order

    def modify(self, order_id, **changes):
        self._hit('modify')
        order = self.orders[str(order_id)]
        if self.new_id_on_modify:
            order.status = 'replaced'
            order = Order(
                id=order.id + 'b', venue=self.name, symbol=order.symbol, status='open'
            )
            self.orders[order.id] = order
        order.limit_price = changes['limit_price']
        return order

    def cancel(self, order_id):
        self._hit('cancel')
        self.orders[str(order_id)].status = 'canceled'


class OpenOrdersOnly(MemoryVenue):
    """Shows an order only while it is open, the way Kraken Futures does."""

    def get_order(self, order_id):
        order = super().get_order(order_id)
        return order if order is not None and order.is_working else None


def results(report):
    return {s.name: s.result for s in report.steps}


def test_without_confirmation_only_reads_run():
    venue = MemoryVenue()
    report = run_check(venue, symbol='XYZ', price=90.0)
    assert report.ok
    assert results(report) == {
        'connect': 'pass',
        'account': 'pass',
        'positions': 'pass',
        'working orders': 'pass',
        'quote': 'pass',
        'place': 'skip',
        'read back': 'skip',
        'amend': 'skip',
        'cancel': 'skip',
        'confirm cancelled': 'skip',
    }
    assert 'place' not in venue.calls and venue.orders == {}


def test_the_full_lifecycle_passes_and_leaves_nothing_working():
    venue = MemoryVenue()
    report = run_check(venue, symbol='XYZ', price=90.0, amend_price=91.0, place=True)
    assert report.ok and report.left_working is None
    assert set(results(report).values()) == {'pass'}
    (order,) = venue.orders.values()
    assert order.status == 'canceled' and order.limit_price == 91.0
    # Letters and digits only: OKX refuses anything else in a client order id.
    assert order.client_order_id.startswith('check')
    assert order.client_order_id.isalnum() and len(order.client_order_id) <= 32


def test_a_venue_that_replaces_the_order_is_followed_to_the_new_id():
    venue = MemoryVenue(new_id_on_modify=True)
    report = run_check(venue, symbol='XYZ', price=90.0, amend_price=91.0, place=True)
    assert report.ok
    assert venue.orders['1b'].status == 'canceled'


def test_no_amend_price_skips_the_amend():
    report = run_check(MemoryVenue(), symbol='XYZ', price=90.0, place=True)
    assert report.ok and results(report)['amend'] == 'skip'


@pytest.mark.parametrize(
    'side, price',
    [(Side.BUY, 101.0), (Side.BUY, 150.0), (Side.SELL, 99.0), (Side.SELL, 50.0)],
)
def test_a_limit_that_would_fill_is_never_sent(side, price):
    venue = MemoryVenue()
    report = run_check(venue, symbol='XYZ', price=price, side=side, place=True)
    assert results(report)['place'] == 'skip'
    assert 'would fill' in report.steps[5].detail
    assert 'place' not in venue.calls


def test_a_resting_sell_is_sent():
    venue = MemoryVenue()
    report = run_check(venue, symbol='XYZ', price=120.0, side='sell', place=True)
    assert report.ok and venue.orders['1'].side is Side.SELL


def test_no_quote_means_no_order():
    venue = MemoryVenue(faults={'quote': RejectedError('no data permission')})
    report = run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert results(report)['quote'] == 'fail' and results(report)['place'] == 'skip'
    assert not report.ok and 'place' not in venue.calls


def test_a_venue_with_no_quote_call_places_only_when_told_to():
    fault = {'quote': UnsupportedError('no quotes')}
    venue = MemoryVenue(faults=fault)
    report = run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert results(report)['quote'] == 'skip' and results(report)['place'] == 'skip'
    assert report.ok and '--unquoted' in report.steps[5].detail
    assert 'place' not in venue.calls
    venue = MemoryVenue(faults=fault)
    report = run_check(venue, symbol='XYZ', price=90.0, place=True, unquoted=True)
    assert report.ok and results(report)['confirm cancelled'] == 'pass'


def test_unquoted_does_not_override_a_quote_that_says_it_would_fill():
    venue = MemoryVenue()
    report = run_check(venue, symbol='XYZ', price=150.0, place=True, unquoted=True)
    assert results(report)['place'] == 'skip' and 'place' not in venue.calls


def test_placing_needs_a_symbol_and_a_price():
    venue = MemoryVenue()
    report = run_check(venue, place=True)
    assert results(report)['quote'] == 'skip' and results(report)['place'] == 'skip'
    assert 'place' not in venue.calls


def test_a_failed_connect_stops_everything():
    venue = MemoryVenue(faults={'connect': AuthError('bad key abc123')})
    report = run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert [s.name for s in report.steps] == ['connect']
    assert not report.ok and venue.calls == ['connect']


def test_a_refused_order_fails_the_place_step_and_leaves_nothing():
    venue = MemoryVenue(faults={'place': RejectedError('insufficient buying power')})
    report = run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert results(report)['place'] == 'fail' and report.left_working is None
    assert results(report)['cancel'] == 'skip'


def test_an_unanswered_order_is_reported_as_possibly_working():
    venue = MemoryVenue(faults={'place': TransportError('timeout', ambiguous=True)})
    report = run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert not report.ok
    assert report.left_working.startswith('with client id check')
    assert 'outcome unknown' in report.steps[5].detail
    assert 'MAY STILL BE WORKING' in report.as_text()


def test_a_failed_amend_still_cancels_the_order():
    venue = MemoryVenue(faults={'modify': RejectedError('no')})
    report = run_check(venue, symbol='XYZ', price=90.0, amend_price=91.0, place=True)
    assert results(report)['amend'] == 'fail' and results(report)['cancel'] == 'pass'
    assert not report.ok and report.left_working is None
    assert venue.orders['1'].status == 'canceled'


def test_a_failed_cancel_names_the_order_left_behind():
    venue = MemoryVenue(faults={'cancel': TransportError('down')})
    report = run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert not report.ok and report.left_working == '1'
    assert 'ORDER 1 MAY STILL BE WORKING' in report.as_text()


def test_an_order_that_never_leaves_the_book_fails_the_confirmation():
    venue = MemoryVenue()
    venue.cancel = lambda order_id: None
    report = run_check(
        venue, symbol='XYZ', price=90.0, place=True, wait=0.01, pause=0.001
    )
    assert results(report)['confirm cancelled'] == 'fail' and report.left_working == '1'


def test_a_fill_before_the_cancel_is_a_failure():
    venue = MemoryVenue()

    def cancel(order_id):
        venue.orders[str(order_id)].status = 'filled'
        venue.orders[str(order_id)].filled_qty = 1.0

    venue.cancel = cancel
    report = run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert results(report)['confirm cancelled'] == 'fail'
    assert 'filled first' in report.steps[-1].detail


def fill_on_cancel(venue, **fields):
    """The order fills in the moment before the cancel reaches the venue."""

    def cancel(order_id):
        for name, value in fields.items():
            setattr(venue.orders[str(order_id)], name, value)
        venue.positions = [Position('XYZ', venue.name, qty=1.0)]

    venue.cancel = cancel


def run(venue, **kw):
    kw = {'symbol': 'XYZ', 'price': 90.0, 'place': True, 'wait': 0.01, **kw}
    return run_check(venue, pause=0.001, **kw)


def test_a_fill_on_a_venue_that_drops_finished_orders_is_a_failure():
    venue = OpenOrdersOnly()
    fill_on_cancel(venue, status='filled', filled_qty=1.0)
    report = run(venue)
    assert results(report)['confirm cancelled'] == 'fail' and not report.ok
    assert 'positions changed' in report.steps[-1].detail


def test_a_clean_cancel_on_a_venue_that_drops_finished_orders_passes():
    venue = OpenOrdersOnly()
    venue.positions = [Position('ABC', venue.name, qty=-3.0)]
    report = run(venue)
    assert report.ok and report.left_working is None
    assert report.steps[-1].detail == 'no longer shown, positions unchanged'


def test_a_missing_order_proves_nothing_when_positions_cannot_be_read():
    venue = OpenOrdersOnly()
    good = venue.list_positions
    answers = [good, lambda: (_ for _ in ()).throw(TransportError('down'))]
    venue.list_positions = lambda: answers.pop(0)()
    report = run(venue)
    assert results(report)['positions'] == 'pass'
    assert results(report)['confirm cancelled'] == 'fail'


def test_an_order_that_shows_late_is_waited_for():
    venue = MemoryVenue()
    fill_on_cancel(venue, status='filled', filled_qty=1.0)
    good, reads = venue.get_order, []

    def get_order(order_id):
        reads.append(order_id)
        return None if len(reads) == 2 else good(order_id)

    venue.get_order = get_order
    report = run(venue, wait=5.0)
    assert len(reads) == 3 and 'filled first' in report.steps[-1].detail


@pytest.mark.parametrize('status', ['Filled', 'closed'])
def test_a_filled_status_with_no_filled_quantity_is_a_failure(status):
    # Tradovate's order carries its status but not how much of it filled.
    venue = MemoryVenue()
    fill_on_cancel(venue, status=status)
    report = run(venue)
    assert results(report)['confirm cancelled'] == 'fail'
    assert 'filled first' in report.steps[-1].detail


def test_a_status_that_does_not_say_finished_is_not_taken_as_cancelled():
    venue = MemoryVenue()
    fill_on_cancel(venue, status='Unknown')
    report = run(venue)
    assert results(report)['confirm cancelled'] == 'fail'
    assert report.left_working == '1'


@pytest.mark.parametrize(
    'side, price, amend_price',
    [('buy', 90.0, 101.0), ('buy', 90.0, 150.0), ('sell', 120.0, 99.0)],
)
def test_an_amend_that_would_fill_sends_nothing(side, price, amend_price):
    venue = MemoryVenue()
    report = run(venue, side=side, price=price, amend_price=amend_price)
    assert results(report)['place'] == 'skip' and 'place' not in venue.calls
    assert 'amend' in report.steps[5].detail and 'would fill' in report.steps[5].detail


def test_the_lifecycle_runs_on_okx():
    order = {'instId': 'BTC-USDT', 'side': 'buy', 'ordType': 'limit', 'sz': '1'}

    def one(row):
        return {'code': '0', 'msg': '', 'data': [row]}

    def place(call):
        if call.method == 'POST':
            order.update(ordId='7', px=call.json['px'], state='live', accFillSz='0')
        return one(order)

    def cancel(call):
        order['state'] = 'canceled'
        return one({'ordId': '7', 'sCode': '0'})

    nothing = {'code': '0', 'msg': '', 'data': []}
    transport = FakeTransport(
        {
            '/account/config': one({'uid': '1'}),
            '/account/': nothing,
            '/trade/orders-': nothing,
            '/market/ticker': one(
                {'instId': 'BTC-USDT', 'bidPx': '99', 'askPx': '101'}
            ),
            '/trade/cancel-order': cancel,
            '/trade/order': place,
        }
    )
    phrase = 'x' * 8  # a stand-in: nothing here reaches OKX
    venue = OkxVenue(
        Env.PAPER,
        api_key='k',
        api_secret='s',
        passphrase=phrase,
        transport=transport,
    )
    report = run(venue, symbol='BTC-USDT')
    assert results(report)['place'] == 'pass' and report.ok, report.as_text()


def test_a_live_venue_is_refused_before_any_call():
    venue = MemoryVenue(Env.LIVE)
    with pytest.raises(ValueError, match='paper'):
        run_check(venue, symbol='XYZ', price=90.0, place=True)
    assert venue.calls == []


def test_the_report_names_no_account_and_repeats_no_broker_text():
    venue = MemoryVenue(
        faults={'modify': RejectedError('account SECRET-ACCOUNT-9 refused')}
    )
    report = run_check(venue, symbol='XYZ', price=90.0, amend_price=91.0, place=True)
    text = report.as_text() + json.dumps(report.as_dict())
    assert 'SECRET-ACCOUNT-9' not in text and 'refused' not in text
    assert 'RejectedError' in text


# ── the command ─────────────────────────────────────────────────────────────


def test_the_command_only_ever_opens_paper(monkeypatch, capsys):
    opened = []

    def fake_open(name, env, **kw):
        opened.append((name, env, kw))
        return MemoryVenue(env)

    monkeypatch.setattr(check_module, 'open_venue', fake_open)
    code = main(
        [
            'check',
            'memory',
            '--symbol',
            'XYZ',
            '--price',
            '90',
            '--opt',
            'client_id=7',
            '--opt',
            'account_id=VA1',
        ]
    )
    out = capsys.readouterr().out
    assert code == 0 and 'result: ok' in out and 'PAPER' in out
    assert opened == [('memory', Env.PAPER, {'client_id': 7, 'account_id': 'VA1'})]
    assert '--live' not in check_module.parser().format_help()


def test_the_command_places_only_with_confirm_paper(monkeypatch, capsys):
    venues = []

    def fake_open(name, env, **kw):
        venues.append(MemoryVenue(env))
        return venues[-1]

    monkeypatch.setattr(check_module, 'open_venue', fake_open)
    main(['check', 'memory', '--symbol', 'XYZ', '--price', '90'])
    assert venues[-1].orders == {} and venues[-1].closed
    code = main(
        [
            'check',
            'memory',
            '--symbol',
            'XYZ',
            '--price',
            '90',
            '--amend-price',
            '91',
            '--confirm-paper',
            '--json',
        ]
    )
    report = json.loads(capsys.readouterr().out.split('result: ok\n')[-1])
    assert code == 0 and report['ok'] and report['env'] == 'paper'
    assert [s['result'] for s in report['steps']] == ['pass'] * 10


def test_a_failing_check_exits_nonzero(monkeypatch):
    monkeypatch.setattr(
        check_module,
        'open_venue',
        lambda name, env, **kw: MemoryVenue(env, faults={'account': AuthError('x')}),
    )
    assert main(['check', 'memory']) == 1


def test_a_venue_with_no_paper_environment_is_refused(capsys):
    assert main(['check', 'kraken']) == 2
    assert 'no paper environment' in capsys.readouterr().err

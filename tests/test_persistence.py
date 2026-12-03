"""Restart and failure behavior using real SQLite and a simulated broker."""

import sqlite3

import pytest

from anybroker import (
    Account,
    Capabilities,
    ConfigError,
    Env,
    NotFoundError,
    Order,
    OrderSpec,
    Side,
    TransportError,
    UnresolvedOrderError,
    Venue,
)


class Broker(Venue):
    name = 'tradovate'
    capabilities = Capabilities(supports_paper=True)

    def __init__(self, account='demo', env=Env.PAPER):
        super().__init__(env)
        self.account_id = account
        self.sent = []
        self.orders = {}
        self.failure = None

    def get_account(self):
        return Account(self.account_id, self.name)

    def _place(self, spec):
        self.sent.append(spec)
        if self.failure:
            raise self.failure
        order = Order(
            '42',
            self.name,
            symbol=spec.symbol,
            side=spec.side,
            qty=spec.qty,
            status='Working',
            client_order_id=spec.client_order_id,
        )
        self.orders[order.id] = order
        return order

    def get_order(self, order_id):
        return self.orders.get(str(order_id))


def intent(key='entry'):
    return OrderSpec('TEST', Side.BUY, 1, client_order_id=key)


def test_restart_requires_reconciliation_before_repeat(tmp_path):
    path = tmp_path / 'state.db'
    first = Broker().enable_persistence(path)
    order = first.place(intent())
    second = Broker().enable_persistence(path)
    with pytest.raises(UnresolvedOrderError):
        second.place(intent())
    assert second.sent == []
    second.orders[order.id] = order
    second.reconcile('entry', order_id='42')
    assert second.place(intent()).id == '42'
    assert second.sent == []


def test_ambiguous_and_inflight_records_survive_restart(tmp_path):
    path = tmp_path / 'state.db'
    first = Broker().enable_persistence(path)
    first.failure = TransportError('lost response', ambiguous=True)
    with pytest.raises(TransportError):
        first.place(intent())
    with pytest.raises(UnresolvedOrderError):
        Broker().enable_persistence(path).place(intent())
    with sqlite3.connect(path) as db:
        db.execute("UPDATE submissions SET state='in_flight'")
    with pytest.raises(UnresolvedOrderError):
        Broker().enable_persistence(path).place(intent())


def test_account_and_environment_are_separate(tmp_path):
    path = tmp_path / 'state.db'
    for account, env in [('one', Env.PAPER), ('two', Env.PAPER), ('one', Env.LIVE)]:
        broker = Broker(account, env).enable_persistence(path)
        broker.place(intent())
        assert len(broker.sent) == 1


def test_two_instances_cannot_send_same_intent(tmp_path):
    path = tmp_path / 'state.db'
    first = Broker().enable_persistence(path)
    second = Broker().enable_persistence(path)
    first.place(intent())
    with pytest.raises(UnresolvedOrderError):
        second.place(intent())
    assert len(first.sent) == 1
    assert not second.sent


def test_corrupt_registry_is_not_silently_replaced(tmp_path):
    path = tmp_path / 'state.db'
    path.write_text('broken')
    with pytest.raises(TransportError):
        Broker().enable_persistence(path)
    assert path.read_text() == 'broken'


def test_storage_failure_before_send_blocks_order_and_future_writes(
    tmp_path, monkeypatch
):
    broker = Broker().enable_persistence(tmp_path / 'state.db')

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('disk full')

    monkeypatch.setattr(broker._submission_store, 'claim', fail)
    with pytest.raises(TransportError) as caught:
        broker.place(intent())
    assert not caught.value.ambiguous
    with pytest.raises(TransportError):
        broker.place(intent('different'))
    assert broker.sent == []


def test_storage_failure_after_send_stays_ambiguous(tmp_path, monkeypatch):
    path = tmp_path / 'state.db'
    broker = Broker().enable_persistence(path)
    original = broker._submission_store.save

    def fail(submission):
        if submission.state == 'submitted':
            raise sqlite3.OperationalError('disk full')
        return original(submission)

    monkeypatch.setattr(broker._submission_store, 'save', fail)
    with pytest.raises(TransportError) as caught:
        broker.place(intent())
    assert caught.value.ambiguous
    assert len(broker.sent) == 1
    with pytest.raises(TransportError):
        broker.place(intent('different'))
    with pytest.raises(UnresolvedOrderError):
        Broker().enable_persistence(path).place(intent())


def test_missing_order_is_not_proof_of_rejection(tmp_path):
    path = tmp_path / 'state.db'
    Broker().enable_persistence(path).place(intent())
    broker = Broker().enable_persistence(path)
    with pytest.raises(NotFoundError):
        broker.reconcile('entry', order_id='42')
    with pytest.raises(UnresolvedOrderError):
        broker.place(intent())


def test_persistent_registry_cannot_be_bypassed_with_allow_duplicate(tmp_path):
    broker = Broker().enable_persistence(tmp_path / 'state.db')
    broker.place(intent())
    with pytest.raises(ConfigError):
        broker.place(intent(), allow_duplicate=True)
    assert len(broker.sent) == 1


def test_changed_account_refused_before_send(tmp_path):
    broker = Broker().enable_persistence(tmp_path / 'state.db')
    broker.account_id = 'different'
    with pytest.raises(ConfigError):
        broker.place(intent())
    assert broker.sent == []


def test_ibkr_legacy_write_failure_blocks_send(tmp_path, monkeypatch):
    from pathlib import Path

    from anybroker.venues.ibkr import IbkrVenue
    from fakes import FakeIB

    ib = FakeIB(accounts=('DU1234567',))
    broker = IbkrVenue(
        Env.PAPER, client_id=9001, port=4001, ib=ib, state_path=tmp_path / 'legacy.json'
    ).connect()

    def fail(*args, **kwargs):
        raise OSError('disk full')

    monkeypatch.setattr(Path, 'write_text', fail)
    with pytest.raises(TransportError):
        broker.place(intent())
    assert not ib.placed


def test_ibkr_corrupt_legacy_state_is_reported(tmp_path):
    from anybroker.venues.ibkr import IbkrVenue
    from fakes import FakeIB

    path = tmp_path / 'legacy.json'
    path.write_text('{broken')
    with pytest.raises(TransportError):
        IbkrVenue(Env.PAPER, port=4001, ib=FakeIB(), state_path=path)


def test_process_death_after_send_keeps_intent_blocked(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / 'state.db'
    marker = tmp_path / 'broker-send'
    tests = Path(__file__).parent
    source = tests.parent / 'src'
    script = '''
import os, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from test_persistence import Broker, intent
broker = Broker().enable_persistence(sys.argv[3])
def die_after_send(spec):
    Path(sys.argv[4]).write_text('broker received the order')
    os._exit(23)
broker._place = die_after_send
broker.place(intent())
'''
    result = subprocess.run(
        [
            sys.executable,
            '-I',
            '-c',
            script,
            str(tests),
            str(source),
            str(path),
            str(marker),
        ],
        check=False,
    )
    assert result.returncode == 23
    assert marker.read_text() == 'broker received the order'
    restarted = Broker().enable_persistence(path)
    with pytest.raises(UnresolvedOrderError):
        restarted.place(intent())
    assert restarted.sent == []


def test_reconciliation_refuses_an_unrelated_order(tmp_path):
    path = tmp_path / 'state.db'
    Broker().enable_persistence(path).place(intent())
    restarted = Broker().enable_persistence(path)
    restarted.orders['42'] = Order(
        '42', 'tradovate', symbol='TEST', client_order_id='another-intent'
    )
    with pytest.raises(ConfigError):
        restarted.reconcile('entry', order_id='42')
    with pytest.raises(UnresolvedOrderError):
        restarted.place(intent())


def test_definite_rejection_removes_durable_intent(tmp_path):
    path = tmp_path / 'state.db'
    broker = Broker().enable_persistence(path)
    broker.failure = ConfigError('not sent')
    with pytest.raises(ConfigError):
        broker.place(intent())
    restarted = Broker().enable_persistence(path)
    restarted.place(intent())
    assert len(restarted.sent) == 1


def test_unexpected_adapter_error_retains_intent(tmp_path):
    path = tmp_path / 'state.db'
    broker = Broker().enable_persistence(path)
    broker.failure = ValueError('reply parser failed')
    with pytest.raises(TransportError) as caught:
        broker.place(intent())
    assert caught.value.ambiguous
    with pytest.raises(UnresolvedOrderError):
        Broker().enable_persistence(path).place(intent())


def test_alpaca_unexpected_sdk_failure_survives_restart(tmp_path):
    from anybroker.venues.alpaca import AlpacaVenue
    from test_alpaca import FakeAlpaca

    class LostResponse(FakeAlpaca):
        def submit_order(self, order_data):
            self.submitted.append(order_data)
            raise ValueError('response failed after broker acceptance')

    client = LostResponse()
    path = tmp_path / 'alpaca.db'
    first = AlpacaVenue(Env.PAPER, client=client).enable_persistence(path)
    with pytest.raises(TransportError) as caught:
        first.place(intent())
    assert caught.value.ambiguous
    second = AlpacaVenue(Env.PAPER, client=client).enable_persistence(path)
    with pytest.raises(UnresolvedOrderError):
        second.place(intent())
    assert len(client.submitted) == 1


def test_ibkr_unknown_submit_exception_is_ambiguous():
    from anybroker.venues.ibkr import IbkrVenue
    from fakes import FakeIB

    broker = IbkrVenue(
        Env.PAPER, port=4001, ib=FakeIB(accounts=('DU1234567',))
    ).connect()
    assert broker._submit_error(ValueError('reply callback failed')).ambiguous


def test_tradovate_unknown_client_exception_is_ambiguous():
    from anybroker.venues.tradovate import TradovateVenue

    assert TradovateVenue(Env.PAPER)._translate(ValueError('decode failed')).ambiguous


def test_broker_canonical_symbol_is_retained_for_reconciliation(tmp_path):
    path = tmp_path / 'state.db'

    class CanonicalBroker(Broker):
        def _place(self, spec):
            order = super()._place(spec)
            order.symbol = 'TESTZ6'
            return order

    first = CanonicalBroker().enable_persistence(path)
    order = first.place(intent())
    second = Broker().enable_persistence(path)
    second.orders[order.id] = order
    second.reconcile('entry', order_id=order.id)
    assert second.place(intent()).id == order.id
    assert not second.sent


def test_real_ibkr_adapter_reconciles_qualified_contract(tmp_path):
    from anybroker.venues.ibkr import IbkrVenue
    from fakes import FakeContract, FakeIB

    ib = FakeIB(accounts=('DU1234567',), qualify=[FakeContract('ES', 'ESZ6')])
    path = tmp_path / 'ibkr.db'
    first = IbkrVenue(Env.PAPER, port=4001, ib=ib).connect().enable_persistence(path)
    spec = OrderSpec('ES', Side.BUY, 1, client_order_id='entry')
    order = first.place(spec)
    second = IbkrVenue(Env.PAPER, port=4001, ib=ib).connect().enable_persistence(path)
    second.reconcile('entry', order_id=order.id)
    assert second.place(spec).id == order.id
    assert len(ib.placed) == 1


def test_concurrent_claims_send_only_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / 'state.db'
    brokers = [Broker().enable_persistence(path) for _ in range(2)]
    barrier = Barrier(2)

    def send(broker):
        barrier.wait(timeout=5)
        try:
            broker.place(intent())
            return 'sent'
        except UnresolvedOrderError:
            return 'blocked'

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(send, brokers)) == ['blocked', 'sent']
    assert sum(len(broker.sent) for broker in brokers) == 1


def test_claim_collision_preserves_other_acknowledged_intents(tmp_path):
    path = tmp_path / 'state.db'
    first = Broker().enable_persistence(path)
    second = Broker().enable_persistence(path)
    acknowledged = second.place(intent('other'))
    first.place(intent('collision'))
    with pytest.raises(UnresolvedOrderError):
        second.place(intent('collision'))
    assert second.place(intent('other')).id == acknowledged.id
    assert len(second.sent) == 1


@pytest.mark.parametrize('failure', ['crash', 'save'])
def test_ibkr_qualified_symbol_survives_missing_acknowledgment(
    tmp_path, monkeypatch, failure
):
    from anybroker.venues.ibkr import IbkrVenue
    from fakes import FakeContract, FakeIB

    ib = FakeIB(accounts=('DU1234567',), qualify=[FakeContract('ES', 'ESZ6')])
    path = tmp_path / 'ibkr.db'
    first = IbkrVenue(Env.PAPER, port=4001, ib=ib).connect().enable_persistence(path)
    spec = OrderSpec('ES', Side.BUY, 1, client_order_id='entry')
    if failure == 'crash':
        send = ib.placeOrder

        def crash(*args):
            send(*args)
            raise SystemExit('process stopped after acceptance')

        monkeypatch.setattr(ib, 'placeOrder', crash)
        expected = SystemExit
    else:
        save = first._submission_store.save

        def fail_save(submission):
            if submission.state == 'submitted':
                raise sqlite3.OperationalError('disk full after acceptance')
            save(submission)

        monkeypatch.setattr(first._submission_store, 'save', fail_save)
        expected = TransportError
    with pytest.raises(expected):
        first.place(spec)
    second = IbkrVenue(Env.PAPER, port=4001, ib=ib).connect().enable_persistence(path)
    order = second.list_orders()[0]
    second.reconcile('entry', order_id=order.id)
    assert second.place(spec).id == order.id
    assert len(ib.placed) == 1


def test_alpaca_normalized_symbol_survives_lost_response(tmp_path):
    from anybroker.venues.alpaca import AlpacaVenue
    from test_alpaca import FakeAlpaca

    class LostResponse(FakeAlpaca):
        def submit_order(self, order_data):
            order = super().submit_order(order_data)
            order.symbol = order.symbol.upper()
            self._orders.append(order)
            raise ValueError('response lost after acceptance')

    client = LostResponse()
    path = tmp_path / 'alpaca.db'
    first = AlpacaVenue(Env.PAPER, client=client).enable_persistence(path)
    spec = OrderSpec('aapl', Side.BUY, 1, client_order_id='entry')
    with pytest.raises(TransportError):
        first.place(spec)
    second = AlpacaVenue(Env.PAPER, client=client).enable_persistence(path)
    order = second.list_orders()[0]
    second.reconcile('entry', order_id=order.id)
    assert second.place(spec).id == order.id
    assert len(client.submitted) == 1


@pytest.mark.parametrize('venue', ['ibkr', 'alpaca'])
def test_resolved_symbol_storage_failure_prevents_broker_send(
    tmp_path, monkeypatch, venue
):
    from anybroker.venues.alpaca import AlpacaVenue
    from anybroker.venues.ibkr import IbkrVenue
    from fakes import FakeContract, FakeIB
    from test_alpaca import FakeAlpaca

    if venue == 'ibkr':
        client = FakeIB(accounts=('DU1234567',), qualify=[FakeContract('ES', 'ESZ6')])
        broker = IbkrVenue(Env.PAPER, port=4001, ib=client).connect()
        spec = OrderSpec('ES', Side.BUY, 1, client_order_id='entry')
        sent = client.placed
    else:
        client = FakeAlpaca()
        broker = AlpacaVenue(Env.PAPER, client=client)
        spec = OrderSpec('aapl', Side.BUY, 1, client_order_id='entry')
        sent = client.submitted
    broker.enable_persistence(tmp_path / 'state.db')
    save = broker._submission_store.save

    def fail(submission):
        if submission.symbol != spec.symbol:
            raise sqlite3.OperationalError('cannot commit resolved symbol')
        save(submission)

    monkeypatch.setattr(broker._submission_store, 'save', fail)
    with pytest.raises(TransportError) as caught:
        broker.place(spec)
    assert not caught.value.ambiguous
    assert not sent
    with pytest.raises(TransportError):
        broker.place(intent('another'))
    assert not sent


def test_reconciliation_still_rejects_wrong_symbol_with_matching_client_id(tmp_path):
    path = tmp_path / 'state.db'
    Broker().enable_persistence(path).place(intent())
    restarted = Broker().enable_persistence(path)
    restarted.orders['42'] = Order(
        '42', 'tradovate', symbol='UNRELATED', client_order_id='entry'
    )
    with pytest.raises(ConfigError):
        restarted.reconcile('entry', order_id='42')
    assert restarted.unresolved()[0].key == 'entry'
    assert not restarted.sent

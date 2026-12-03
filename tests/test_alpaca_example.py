"""Paper walkthrough behavior without credentials or a network."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from anybroker import Env, TransportError


def example():
    path = Path(__file__).resolve().parents[1] / 'examples/alpaca_demo.py'
    assert path.exists(), 'Alpaca walkthrough is missing'
    spec = importlib.util.spec_from_file_location('alpaca_demo', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_alpaca_connection_is_paper(monkeypatch):
    demo = example()
    calls = []
    monkeypatch.setattr(demo, 'open_venue', lambda *a, **kw: calls.append((a, kw)))
    demo.connect(SimpleNamespace())
    assert calls == [(('alpaca', Env.PAPER), {})]


@pytest.mark.parametrize(
    'extra', [[], ['--price', 'nan'], ['--price', '-1'], ['--live']]
)
def test_bad_submission_never_connects(extra, monkeypatch):
    demo = example()
    monkeypatch.setattr(demo, 'connect', lambda _: pytest.fail('connected'))
    with pytest.raises(SystemExit):
        demo.main(['submit', '--account', 'PA123', '--symbol', 'TEST', *extra])


@pytest.mark.parametrize('command', ['account', 'submit', 'status', 'cancel'])
def test_account_mismatch_cannot_operate(command, monkeypatch, capsys):
    demo = example()

    class Broker:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_account(self):
            return SimpleNamespace(id='OTHER')

    monkeypatch.setattr(demo, 'connect', lambda _: Broker())
    args = [command, '--account', 'PA123']
    if command == 'submit':
        args += [
            '--symbol',
            'TEST',
            '--price',
            '100',
            '--request-id',
            'one',
            '--state-path',
            'unused.db',
            '--confirm-paper',
        ]
    if command in ('cancel', 'status'):
        args += ['--order-id', 'uuid']
    if command == 'cancel':
        args += ['--confirm-paper']
    assert demo.main(args) == 1
    assert 'account does not match' in capsys.readouterr().err


def test_alpaca_uncertainty_is_not_retried(monkeypatch, capsys):
    demo = example()
    calls = []

    def run(args):
        calls.append(args)
        raise TransportError('do not print raw data', ambiguous=True)

    monkeypatch.setattr(demo, 'run', run)
    assert demo.main(['account', '--account', 'PA123']) == 1
    out = capsys.readouterr().err
    assert 'UNKNOWN' in out
    assert 'do not print raw data' not in out
    assert len(calls) == 1


@pytest.mark.parametrize('command', ['submit', 'status', 'cancel'])
def test_paper_order_lifecycle(command, monkeypatch, capsys):
    demo = example()
    actions = []
    order = SimpleNamespace(id='uuid', status='new', filled_qty=0, is_working=True)

    class Broker:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_account(self):
            return SimpleNamespace(id='PA123')

        def list_positions(self):
            return []

        def working_orders(self):
            return []

        def enable_persistence(self, path):
            actions.append(('persist', path))

        def place(self, spec):
            actions.append(('submit', spec.qty, spec.client_order_id))
            return order

        def get_order(self, order_id):
            assert order_id == 'uuid'
            return order

        def cancel(self, order_id):
            actions.append(('cancel', order_id))

    monkeypatch.setattr(demo, 'connect', lambda _: Broker())
    args = [command, '--account', 'PA123']
    if command == 'submit':
        args += [
            '--symbol',
            'TEST',
            '--price',
            '100',
            '--request-id',
            'one',
            '--state-path',
            'test.db',
            '--confirm-paper',
        ]
    else:
        args += ['--order-id', 'uuid']
    if command == 'cancel':
        args += ['--confirm-paper']
    assert demo.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    if command == 'submit':
        assert actions == [('persist', 'test.db'), ('submit', 1, 'one')]
        assert result['submitted'] is True
    elif command == 'cancel':
        assert actions == [('cancel', 'uuid')]
        assert result['confirmed_cancelled'] is False
    else:
        assert not actions
        assert result['status'] == 'new'

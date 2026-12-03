"""Exercise the real CLI -> Router -> registry -> Alpaca adapter path."""

import json
import time

import pytest

from anybroker.webhook.__main__ import main
from test_alpaca import FakeAlpaca


@pytest.mark.parametrize('venue', ['alpaca', 'alpaca-equities', ' ALPACA '])
@pytest.mark.parametrize('account, expected_exit', [('PA123', 0), ('WRONG', 1)])
def test_cli_checks_actual_alpaca_account(
    tmp_path, monkeypatch, capsys, venue, account, expected_exit
):
    client = FakeAlpaca()
    sdk_options = []

    def sdk_client(**kwargs):
        sdk_options.append(kwargs)
        return client

    monkeypatch.setattr('alpaca.trading.client.TradingClient', sdk_client)
    monkeypatch.setenv('APCA_API_KEY_ID', 'test-key')
    monkeypatch.setenv('APCA_API_SECRET_KEY', 'test-secret')
    path = tmp_path / 'paper.json'
    path.write_text(
        json.dumps(
            {
                'secret': 'test-webhook-secret-long-enough',
                'venue': venue,
                'env': 'paper',
                'account': account,
                'dry_run': True,
            }
        )
    )
    path.chmod(0o600)

    assert main(['check', '--config', str(path)]) == expected_exit
    output = capsys.readouterr().out
    assert sdk_options and sdk_options[0]['paper'] is True
    if expected_exit:
        assert 'WRONG_ACCOUNT' in output
    else:
        assert 'broker: connected.' in output
    assert client.submitted == []
    assert client.cancelled == []
    assert client.closed == []


def test_paper_bridge_routes_and_deduplicates_through_real_alpaca_adapter():
    from anybroker.webhook.config import Config
    from anybroker.webhook.server import Bridge

    class BrokerState(FakeAlpaca):
        def submit_order(self, order_data):
            order = super().submit_order(order_data)
            self._orders.append(order)
            return order

    client = BrokerState()
    config = Config(
        secret='test-webhook-secret-long-enough',
        venue='alpaca',
        env='paper',
        account='PA123',
        venue_options={'client': client},
    )
    bridge = Bridge(config)
    bridge.start()
    alert = json.dumps(
        {
            'id': 'entry-1',
            'action': 'buy',
            'symbol': 'AAPL',
            'qty': 1,
            'price': 100,
        }
    )
    try:
        for _ in range(2):
            assert bridge.accept(alert)[0] == 202
        deadline = time.monotonic() + 5
        while bridge.placed + bridge.duplicates + bridge.refused < 2:
            if time.monotonic() >= deadline:
                pytest.fail('bridge did not finish both alerts')
            time.sleep(0.01)
        assert bridge.placed == 1
        assert bridge.duplicates == 1
        assert len(client.submitted) == 1
        order = bridge.router.venue.get_order('al-1')
        assert order.symbol == 'AAPL'
        assert order.qty == 1
        assert order.client_order_id == 'entry-1'
        assert order.is_working
    finally:
        bridge.stop()
        bridge.router.close()

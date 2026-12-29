"""Secret files: refused when shared on POSIX, readable on Windows."""

from __future__ import annotations

import json
import os

import pytest

from anybroker import Env, _files
from anybroker.venues.alpaca import AlpacaVenue
from anybroker.venues.coinbase import CoinbaseVenue
from anybroker.venues.kraken import KrakenVenue
from anybroker.webhook.config import Config
from anybroker.webhook.journal import Journal

SECRET = 'a-shared-secret-that-is-long-enough'


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(_files, 'WINDOWS', True)


def loose(path, data):
    """A file in the mode Windows reports for every ordinary file."""
    path.write_text(json.dumps(data))
    path.chmod(0o666)
    return path


@pytest.mark.skipif(os.name == 'nt', reason='Windows has no POSIX mode bits')
@pytest.mark.parametrize('mode', [0o640, 0o604, 0o644, 0o666, 0o620])
def test_a_file_others_can_reach_reports_its_mode(tmp_path, mode):
    path = loose(tmp_path / 'k.json', {})
    path.chmod(mode)
    assert _files.shared_mode(path) == mode
    path.chmod(0o600)
    assert _files.shared_mode(path) is None


def test_windows_accepts_a_bridge_config(tmp_path, windows):
    path = loose(
        tmp_path / 'bridge.json', {'secret': SECRET, 'venue': 'x', 'env': 'paper'}
    )
    assert Config.from_file(path).secret == SECRET


@pytest.mark.parametrize(
    ('venue', 'env', 'data'),
    [
        (
            AlpacaVenue,
            Env.PAPER,
            {'APCA_API_KEY_ID': 'k', 'APCA_API_SECRET_KEY': SECRET},
        ),
        (CoinbaseVenue, Env.LIVE, {'name': 'k', 'privateKey': SECRET}),
        (KrakenVenue, Env.LIVE, {'KRAKEN_API_KEY': 'k', 'KRAKEN_API_SECRET': SECRET}),
    ],
)
def test_windows_accepts_a_key_file(tmp_path, windows, venue, env, data):
    path = loose(tmp_path / 'key.json', data)
    keys = venue(env, credential_path=str(path))._resolve_keys()
    assert tuple(keys) == ('k', SECRET)


def test_windows_opens_an_existing_journal(tmp_path, windows):
    path = tmp_path / 'j.sqlite'
    path.touch()
    Journal(path).close()
    assert path.stat().st_size > 0

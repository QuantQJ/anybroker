"""Opening a venue by name, and what the library says it covers."""

import sys
import types

import pytest

from anybroker import ConfigError, Env, available, open_venue
from anybroker.registry import CCXT_ONLY_NOTE, NATIVE_VENUES, STDLIB_VENUES


def test_ibkr_resolves_to_the_native_venue():
    from anybroker.venues.ibkr import IbkrVenue

    v = open_venue('ibkr', Env.PAPER, client_id=4242, port=4002)
    assert isinstance(v, IbkrVenue) and v.env is Env.PAPER


@pytest.mark.parametrize(
    'alias', ['ibkr', 'IBKR', 'ib', 'interactivebrokers', 'interactive_brokers']
)
def test_the_ibkr_aliases_all_work(alias):
    assert open_venue(alias, Env.PAPER, client_id=1, port=4002).name == 'ibkr'


def test_ibkr_is_native_because_ccxt_has_never_had_it():
    assert 'ibkr' in NATIVE_VENUES
    assert 'IBKR' in CCXT_ONLY_NOTE or 'IBKR' in CCXT_ONLY_NOTE.upper()


def test_an_unknown_name_falls_through_to_ccxt(monkeypatch):
    """With ccxt present, an unknown name is reported as unknown to ccxt."""
    fake = types.ModuleType('ccxt')
    fake.exchanges = ['kraken', 'okx']
    monkeypatch.setitem(sys.modules, 'ccxt', fake)
    with pytest.raises(ConfigError, match='ccxt has no'):
        open_venue('definitely-not-an-exchange', Env.LIVE)


def test_tradovate_resolves_to_the_native_venue():
    """ccxt has never had Tradovate, so it must not fall through to ccxt."""
    from anybroker.venues.tradovate import TradovateVenue

    v = open_venue('tradovate', Env.PAPER, client=object())
    assert isinstance(v, TradovateVenue) and v.env is Env.PAPER
    assert open_venue('tv', Env.LIVE, client=object()).name == 'tradovate'


def test_the_venues_ccxt_has_never_had_are_native():
    assert {'ibkr', 'tradovate', 'alpaca'} <= set(NATIVE_VENUES)


def test_the_exchanges_with_their_own_venues_are_native():
    assert set(NATIVE_VENUES) == {
        'ibkr',
        'tradovate',
        'alpaca',
        'coinbase',
        'kraken',
        'krakenfutures',
        'okx',
        'tradier',
    }


@pytest.mark.parametrize(
    'name, module, cls, kw',
    [
        ('coinbase', 'coinbase', 'CoinbaseVenue', {'client': object()}),
        ('kraken', 'kraken', 'KrakenVenue', {}),
        ('krakenfutures', 'kraken_futures', 'KrakenFuturesVenue', {}),
        ('kraken-futures', 'kraken_futures', 'KrakenFuturesVenue', {}),
        ('okx', 'okx', 'OkxVenue', {}),
        ('tradier', 'tradier', 'TradierVenue', {}),
    ],
)
def test_the_native_crypto_venues_do_not_fall_through_to_ccxt(name, module, cls, kw):
    import importlib

    expected = getattr(importlib.import_module('anybroker.venues.' + module), cls)
    assert isinstance(open_venue(name, Env.LIVE, **kw), expected)


def test_ccxt_prefix_still_reaches_the_ccxt_version(monkeypatch):
    """`ccxt:kraken` asks ccxt, not the native venue."""
    monkeypatch.setitem(sys.modules, 'ccxt', None)
    with pytest.raises(ConfigError, match='ccxt is not installed'):
        open_venue('ccxt:kraken', Env.LIVE)


def test_alpaca_resolves_to_the_equities_venue():
    """ccxt's `alpaca` is the crypto API; this is the stocks side."""
    from anybroker.venues.alpaca import AlpacaVenue

    v = open_venue('alpaca', Env.PAPER, api_key='k', secret_key='s')
    assert isinstance(v, AlpacaVenue)


def test_the_message_names_the_native_venues_so_you_know_where_to_look(monkeypatch):
    fake = types.ModuleType('ccxt')
    fake.exchanges = ['kraken']
    monkeypatch.setitem(sys.modules, 'ccxt', fake)
    with pytest.raises(ConfigError) as caught:
        open_venue('tradestation', Env.LIVE)
    assert 'IBKR' in str(caught.value) or 'own venues' in str(caught.value)


def test_without_ccxt_installed_it_says_how_to_install_it(monkeypatch):
    monkeypatch.setitem(sys.modules, 'ccxt', None)
    with pytest.raises(ConfigError, match='ccxt is not installed'):
        open_venue('binance', Env.LIVE)


def test_env_is_required_to_open_anything():
    with pytest.raises(TypeError):
        open_venue('ibkr')


def test_available_reports_only_the_drivers_that_import():
    """A readiness check, not a catalogue: a venue with no driver is not listed."""
    report = available()
    assert set(report['all_native']) == set(NATIVE_VENUES)
    assert set(report['native']).isdisjoint(report['native_missing'])
    assert set(report['native']) | set(report['native_missing']) == set(NATIVE_VENUES)
    for hint in report['native_missing'].values():
        assert 'pip install' in hint


def test_a_missing_driver_is_reported_with_how_to_get_it(monkeypatch):
    import importlib.util
    import sys

    real = importlib.util.find_spec

    def nothing_installed(name, *a, **kw):
        if name in ('ib_insync', 'tradovate_client', 'alpaca', 'coinbase'):
            return None
        return real(name, *a, **kw)

    monkeypatch.setattr(importlib.util, 'find_spec', nothing_installed)
    monkeypatch.setitem(sys.modules, 'ccxt', None)
    report = available()
    # the standard-library venues need no driver, so they are always ready
    assert report['native'] == sorted(STDLIB_VENUES)
    assert set(report['native_missing']) == set(NATIVE_VENUES) - set(STDLIB_VENUES)
    assert 'pip install' in report['missing_ccxt']


# ── the install hints have to name the repository ──────────────────────────
#
# These libraries live on GitHub and are not published to PyPI, so a bare
# `pip install "anybroker[ibkr]"` is advice that cannot work.


def test_every_install_hint_uses_the_published_package(monkeypatch):
    """Every hint, not just the ones this machine happens to need.

    Read from the live environment, this asserted nothing at all on a
    machine with every driver installed -- and failed outright, because
    the empty list was treated as a failure rather than as nothing to
    check. So the drivers are forced missing and all of them are read.
    """
    import importlib.util
    import sys

    real = importlib.util.find_spec

    def nothing_installed(name, *a, **kw):
        if name in ('ib_insync', 'tradovate_client', 'alpaca', 'coinbase'):
            return None
        return real(name, *a, **kw)

    monkeypatch.setattr(importlib.util, 'find_spec', nothing_installed)
    monkeypatch.setitem(sys.modules, 'ccxt', None)

    out = available()
    hints = list(out['native_missing'].values())
    assert set(out['native_missing']) == set(NATIVE_VENUES) - set(STDLIB_VENUES)
    if 'missing_ccxt' in out:
        hints.append(out['missing_ccxt'])
    assert hints
    for hint in hints:
        if 'pip install' not in hint:
            continue  # the "not actually ccxt" diagnostic
        assert 'pip install "anybroker[' in hint, hint
        assert 'git+' not in hint, hint


def test_a_module_called_ccxt_that_is_not_ccxt_does_not_crash(monkeypatch):
    """A source checkout or a stray ccxt.py in the working directory.

    available() is what someone runs *because* something already confuses
    them, so it has to survive the confusion.
    """
    import sys
    import types

    from anybroker.registry import available

    impostor = types.ModuleType('ccxt')  # no .exchanges
    impostor.__file__ = '/somewhere/ccxt/__init__.py'
    monkeypatch.setitem(sys.modules, 'ccxt', impostor)

    out = available()
    assert out['ccxt'] == []
    assert 'not the ccxt package' in out['missing_ccxt']
    assert '/somewhere/ccxt/__init__.py' in out['missing_ccxt']

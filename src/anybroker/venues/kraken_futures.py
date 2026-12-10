"""Kraken Futures, through its own v3 REST API. Standard library only.

Kraken Futures is a separate product from Kraken spot: another host, another
key pair, another signature and another vocabulary. An order is a ``symbol``
such as ``PF_XBTUSD``, a ``side`` of ``buy`` or ``sell``, a ``size`` in
contracts and an ``orderType``, and the type carries the time in force:

==================  ==========================================================
``orderType``        what it is
==================  ==========================================================
``mkt``              market, immediate-or-cancel with Kraken's price protection
``lmt``              limit, resting until cancelled
``ioc``              limit, immediate-or-cancel
``fok``              limit, fill-or-kill
``stp``              stop: ``stopPrice``, and a market order unless
                     ``limitPrice`` is also given
``trailing_stop``    ``trailingStopMaxDeviation`` in
                     ``trailingStopDeviationUnit`` of ``PERCENT`` or
                     ``QUOTE_CURRENCY``
==================  ==========================================================

Those values were read from Kraken's published ``sendorder`` specification.
Private calls carry ``APIKey``, ``Nonce`` and ``Authent`` headers, where
``Authent`` is the base64 HMAC-SHA512, keyed with the decoded secret, of the
SHA-256 of the encoded parameters, the nonce and the endpoint path without
``/derivatives``.

A call that reaches Kraken answers ``{"result": "success", ...}`` even when
the order is refused; the verdict is ``sendStatus.status``, which is
``placed`` for an accepted order and a reason such as
``insufficientAvailableFunds`` otherwise. That reason is raised, not returned.

What Kraken's rules mean here:

**There is no day order and no good-til-date.** ``TimeInForce.DAY`` -- this
library's default -- and ``GTC`` both send a resting ``lmt``.

**A trailing stop-limit** needs a limit offset rather than a limit price,
which an ``OrderSpec`` cannot express, so it is refused.

**Paper is Kraken's demo environment**, ``demo-futures.kraken.com``, with its
own keys. A venue built for ``Env.PAPER`` has no route to the live host. If
the demo host answers with a redirect, the venue says so and stops: a redirect
is never followed.

**``cliOrdId`` is enforced by Kraken.** A repeat is refused with
``clientOrderIdAlreadyExist``, raised as ``DuplicateOrderError``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
from typing import Any

from ..enums import Env, OrderType, Side, TimeInForce
from ..errors import (
    AuthError,
    BrokerError,
    ConfigError,
    DuplicateOrderError,
    NotFoundError,
    RejectedError,
    ThrottledError,
    TransportError,
    UnsupportedError,
)
from ..models import Account, Order, Position, Quote
from ..venue import Capabilities, Venue
from . import _http
from .kraken import _RECONCILE, _f, _opt, _read_credentials, _s

__all__ = [
    'KrakenFuturesVenue',
    'KRAKEN_FUTURES_HOSTS',
    'KRAKEN_FUTURES_ORDER_TYPES',
    'OPEN_ORDER_TYPES',
]

KRAKEN_FUTURES_HOSTS = {
    Env.LIVE: 'https://futures.kraken.com',
    Env.PAPER: 'https://demo-futures.kraken.com',
}

#: Every ``orderType`` Kraken's ``sendorder`` accepts. ``post`` and
#: ``take_profit`` have no neutral order type; reach them through ``extra``.
KRAKEN_FUTURES_ORDER_TYPES = (
    'lmt',
    'post',
    'ioc',
    'mkt',
    'stp',
    'take_profit',
    'trailing_stop',
    'fok',
)

#: The ``orderType`` values Kraken reports on an open order, which are not the
#: ones it accepts: a stop goes in as ``stp`` and comes back as ``stop``.
OPEN_ORDER_TYPES = {
    'lmt': OrderType.LIMIT,
    'stop': OrderType.STOP,
    'take_profit': None,
    'trailing_stop': OrderType.TRAILING_STOP,
}

_LIMIT_TYPE = {
    TimeInForce.DAY: 'lmt',
    TimeInForce.GTC: 'lmt',
    TimeInForce.IOC: 'ioc',
    TimeInForce.FOK: 'fok',
}

KRAKEN_FUTURES_SIDE = {Side.BUY: 'buy', Side.SELL: 'sell'}


class KrakenFuturesVenue(Venue):
    """Kraken Futures.

        venue = KrakenFuturesVenue(Env.PAPER, api_key='...', api_secret='...')
        venue.limit('PF_XBTUSD', Side.BUY, 1, 61250.0)

    The keys are Kraken Futures keys, not Kraken spot keys, and demo keys are
    not live keys. Pass both values, name a JSON file holding
    ``KRAKEN_FUTURES_KEY`` and ``KRAKEN_FUTURES_SECRET``, or set those two
    environment variables.
    """

    name = 'krakenfutures'
    capabilities = Capabilities(
        order_types=frozenset(
            {
                OrderType.MARKET,
                OrderType.LIMIT,
                OrderType.STOP,
                OrderType.STOP_LIMIT,
                OrderType.TRAILING_STOP,
            }
        ),
        trailing_forms=frozenset({'amount', 'percent'}),
        supports_paper=True,
        supports_brackets=False,
        supports_modify=True,
        supports_reduce_only=True,
        supports_quotes=True,
        notes=(
            'the order type carries the time in force: lmt, ioc or fok. No '
            'day order and no good-til-date. Paper is the demo environment '
            'with its own keys. cliOrdId is enforced by Kraken itself.'
        ),
    )

    KEY_VAR = 'KRAKEN_FUTURES_KEY'
    SECRET_VAR = 'KRAKEN_FUTURES_SECRET'

    def __init__(
        self,
        env,
        *,
        api_key=None,
        api_secret=None,
        credential_path=None,
        timeout=15,
        transport=None,
        clock=None,
    ) -> None:
        super().__init__(env)
        self._api_key = api_key
        self._api_secret = api_secret
        self._credential_path = credential_path
        self._base_url = KRAKEN_FUTURES_HOSTS[self.env]
        self._timeout = timeout
        self._transport = transport or _http.send
        self._clock = clock or time.time
        self._last_nonce = 0

    # ── lifecycle ───────────────────────────────────────────────────────────

    def connect(self) -> Venue:
        """Read the accounts, so bad keys fail here and not at the first order."""
        self._request('GET', '/api/v3/accounts')
        return self

    def _resolve_keys(self) -> tuple:
        if self._api_key and self._api_secret:
            return self._api_key, self._api_secret
        if self._credential_path:
            data = _read_credentials(self._credential_path, self.name)
            key, secret = data.get(self.KEY_VAR), data.get(self.SECRET_VAR)
            if not (key and secret):
                raise ConfigError(
                    '%s has no %s / %s'
                    % (self._credential_path, self.KEY_VAR, self.SECRET_VAR),
                    venue=self.name,
                )
            return key, secret
        import os

        key, secret = os.environ.get(self.KEY_VAR), os.environ.get(self.SECRET_VAR)
        if key and secret:
            return key, secret
        raise ConfigError(
            'no Kraken Futures key was given. Use one of:\n'
            '  KrakenFuturesVenue(env, api_key=..., api_secret=...)\n'
            '  KrakenFuturesVenue(env, credential_path="/your/kraken_futures.json")\n'
            '  %s and %s in the environment' % (self.KEY_VAR, self.SECRET_VAR),
            venue=self.name,
        )

    # ── transport ───────────────────────────────────────────────────────────

    def _nonce(self) -> str:
        nonce = max(int(self._clock() * 1000), self._last_nonce + 1)
        self._last_nonce = nonce
        return str(nonce)

    def _request(self, verb, path, params=None, *, private=True) -> dict:
        """``path`` is the endpoint path Kraken signs: no ``/derivatives``."""
        write = verb != 'GET'
        encoded = urllib.parse.urlencode(params or {})
        headers = {'User-Agent': 'anybroker'}
        if private:
            key, secret = self._resolve_keys()
            nonce = self._nonce()
            digest = hashlib.sha256((encoded + nonce + path).encode()).digest()
            try:
                signature = hmac.new(base64.b64decode(secret), digest, hashlib.sha512)
            except (ValueError, TypeError) as exc:
                raise ConfigError(
                    'the Kraken Futures secret is not valid base64', venue=self.name
                ) from exc
            headers.update(
                {
                    'APIKey': key,
                    'Nonce': nonce,
                    'Authent': base64.b64encode(signature.digest()).decode(),
                }
            )
        url = self._base_url + '/derivatives' + path
        body = None
        if write:
            body = encoded.encode()
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        elif encoded:
            url += '?' + encoded
        try:
            status, raw = self._transport(verb, url, headers, body, self._timeout)
        except TransportError as exc:
            exc.venue = self.name
            exc.ambiguous = write
            raise
        if 300 <= status < 400:
            # Redirects are never followed: a signed request goes only to the
            # host that was named.
            raise TransportError(
                'Kraken Futures redirected the request away from %s (HTTP %s); '
                'that host is not serving this API to this network%s'
                % (self._base_url, status, _RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise TransportError(
                'Kraken Futures answered HTTP %s with no readable body%s'
                % (status, _RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        if payload.get('result') != 'success':
            raise self._translate(payload, status, write=write)
        return payload

    def _translate(self, payload, status, *, write) -> BrokerError:
        """Kraken Futures' own ``error`` strings."""
        error = str(payload.get('error') or payload.get('errors') or 'unknownError')
        if error in (
            'authenticationError',
            'nonceBelowThreshold',
            'nonceDuplicate',
        ) or (status in (401, 403)):
            return AuthError(
                'Kraken Futures rejected the key, signature or nonce, or the '
                'account may not trade this contract',
                venue=self.name,
                detail=error,
            )
        if error == 'apiLimitExceeded' or status == 429:
            return ThrottledError(
                'Kraken Futures rate limited the request',
                venue=self.name,
                detail=error,
            )
        if error == 'notFound' or status == 404:
            return NotFoundError(error, venue=self.name)
        if error in (
            'Unavailable',
            'Server Error',
            'unknownError',
            'marketUnavailable',
        ) or (status >= 500):
            return TransportError(
                'Kraken Futures is unavailable: %s%s'
                % (error, _RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        return RejectedError(
            'Kraken Futures refused the request: %s' % error, venue=self.name
        )

    # ── reads ───────────────────────────────────────────────────────────────

    def get_account(self) -> Account:
        """The multi-collateral ("flex") account, else the first margin account."""
        accounts = self._request('GET', '/api/v3/accounts').get('accounts') or {}
        for name, item in accounts.items():
            if item.get('type') == 'multiCollateralMarginAccount':
                return Account(
                    id=str(name),
                    venue=self.name,
                    cash=_f(item.get('balanceValue')),
                    equity=_f(item.get('portfolioValue')),
                    open_pnl=_f(item.get('totalUnrealized')),
                    raw={'account': item},
                )
        for name, item in accounts.items():
            if item.get('type') == 'marginAccount':
                auxiliary = item.get('auxiliary') or {}
                return Account(
                    id=str(name),
                    venue=self.name,
                    equity=_f(auxiliary.get('pv')),
                    open_pnl=_f(auxiliary.get('pnl')),
                    currency=str(item.get('currency') or 'USD').upper(),
                    raw={'account': item},
                )
        raise NotFoundError(
            'Kraken Futures returned no margin account', venue=self.name
        )

    def list_positions(self) -> list[Position]:
        payload = self._request('GET', '/api/v3/openpositions')
        out = []
        for item in payload.get('openPositions') or []:
            size = _f(item.get('size'))
            if not size:
                continue
            if str(item.get('side') or '') == 'short':
                size = -size
            out.append(
                Position(
                    symbol=str(item.get('symbol') or ''),
                    venue=self.name,
                    qty=size,
                    avg_price=_f(item.get('price')),
                    open_pnl=_f(item.get('unrealizedPnl')),
                    raw={'position': item},
                )
            )
        return out

    def get_position(self, symbol) -> Position | None:
        wanted = str(symbol).upper()
        for position in self.list_positions():
            if position.symbol.upper() == wanted:
                return position
        return None

    def list_orders(self) -> list[Order]:
        payload = self._request('GET', '/api/v3/openorders')
        return [_order_of(o, self.name) for o in payload.get('openOrders') or []]

    def get_quote(self, symbol) -> Quote:
        payload = self._request('GET', '/api/v3/tickers', private=False)
        wanted = str(symbol).upper()
        for item in payload.get('tickers') or []:
            if str(item.get('symbol') or '').upper() == wanted:
                return Quote(
                    symbol=str(item.get('symbol')),
                    venue=self.name,
                    bid=_opt(item.get('bid')),
                    ask=_opt(item.get('ask')),
                    last=_opt(item.get('last')),
                    raw={'ticker': item},
                )
        raise NotFoundError('no ticker for %s' % symbol, venue=self.name)

    # ── writes ──────────────────────────────────────────────────────────────

    def _place(self, spec) -> Order:
        spec.validate()
        self.capabilities.require_order_type(spec.order_type, self.name)
        self.capabilities.require_trailing_form(spec, self.name)
        if spec.is_bracket:
            self.capabilities.require_brackets(self.name)
        params = self._send_order_params(spec)
        self._persist_submission_symbol(spec, params['symbol'])
        payload = self._request('POST', '/api/v3/sendorder', params)
        status = payload.get('sendStatus') or {}
        verdict = str(status.get('status') or '')
        if verdict == 'clientOrderIdAlreadyExist':
            raise DuplicateOrderError(
                'Kraken Futures already has an order with cliOrdId %r, and '
                'enforces that itself. Give the new one its own id.'
                % spec.client_order_id,
                key=spec.idempotency_key,
                venue=self.name,
            )
        if verdict not in ('placed', 'partiallyFilled', 'filled'):
            raise RejectedError(
                'Kraken Futures refused the order: %s' % (verdict or 'no status'),
                venue=self.name,
                detail=status,
            )
        return Order(
            id=str(status.get('order_id') or ''),
            venue=self.name,
            symbol=params['symbol'],
            side=spec.side,
            qty=float(spec.qty),
            order_type=spec.order_type,
            status=verdict,
            limit_price=spec.limit_price,
            stop_price=spec.stop_price,
            client_order_id=status.get('cliOrdId') or params.get('cliOrdId'),
            raw={'sendStatus': status},
        )

    def _send_order_params(self, spec) -> dict:
        """The parameters Kraken's ``sendorder`` takes for this spec."""
        kind = spec.order_type
        tif = spec.time_in_force
        params: dict[str, Any] = {
            'symbol': str(spec.symbol),
            'side': KRAKEN_FUTURES_SIDE[spec.side],
            'size': _s(spec.qty),
        }
        if kind is OrderType.LIMIT:
            if tif not in _LIMIT_TYPE:
                raise UnsupportedError(
                    'Kraken Futures has no good-til-date; a limit order is '
                    'lmt, ioc or fok',
                    venue=self.name,
                )
            params['orderType'] = _LIMIT_TYPE[tif]
            params['limitPrice'] = _s(spec.limit_price)
        else:
            if tif not in (TimeInForce.DAY, TimeInForce.GTC) and not (
                kind is OrderType.MARKET and tif is TimeInForce.IOC
            ):
                raise UnsupportedError(
                    'on Kraken Futures only a limit order chooses its time in '
                    'force, through orderType lmt, ioc or fok',
                    venue=self.name,
                )
            if kind is OrderType.MARKET:
                params['orderType'] = 'mkt'
            elif kind in (OrderType.STOP, OrderType.STOP_LIMIT):
                params['orderType'] = 'stp'
                params['stopPrice'] = _s(spec.stop_price)
                if kind is OrderType.STOP_LIMIT:
                    params['limitPrice'] = _s(spec.limit_price)
            else:
                params['orderType'] = 'trailing_stop'
                if spec.trail_amount is not None:
                    params['trailingStopMaxDeviation'] = _s(spec.trail_amount)
                    params['trailingStopDeviationUnit'] = 'QUOTE_CURRENCY'
                else:
                    params['trailingStopMaxDeviation'] = _s(spec.trail_percent)
                    params['trailingStopDeviationUnit'] = 'PERCENT'
        if spec.reduce_only:
            params['reduceOnly'] = 'true'
        if spec.client_order_id:
            params['cliOrdId'] = str(spec.client_order_id)
        params.update(spec.extra or {})
        return params

    def cancel(self, order_id) -> Any:
        payload = self._request(
            'POST', '/api/v3/cancelorder', {'order_id': str(order_id)}
        )
        verdict = str((payload.get('cancelStatus') or {}).get('status') or '')
        if verdict == 'notFound':
            raise NotFoundError(
                'Kraken Futures has no open order %s' % order_id, venue=self.name
            )
        if verdict == 'filled':
            raise RejectedError(
                'order %s had already filled and could not be cancelled' % order_id,
                venue=self.name,
            )
        return Order(id=str(order_id), venue=self.name, status=verdict or 'cancelled')

    def cancel_all(self) -> list:
        """Kraken cancels every open order in one call -- ``cancelallorders``."""
        payload = self._request('POST', '/api/v3/cancelallorders')
        cancelled = (payload.get('cancelStatus') or {}).get('cancelledOrders') or []
        return [str(o.get('order_id') or '') for o in cancelled]

    def modify(self, order_id, **changes) -> Any:
        """Kraken's ``editorder``: size, limit price or stop price."""
        mapping = {
            'qty': 'size',
            'limit_price': 'limitPrice',
            'stop_price': 'stopPrice',
        }
        params = {'orderId': str(order_id)}
        for key, value in changes.items():
            if key not in mapping:
                raise ConfigError(
                    'a Kraken Futures order cannot have %r edited; it takes %s'
                    % (key, ', '.join(sorted(mapping))),
                    venue=self.name,
                )
            params[mapping[key]] = _s(value)
        payload = self._request('POST', '/api/v3/editorder', params)
        verdict = str((payload.get('editStatus') or {}).get('status') or '')
        if verdict == 'orderForEditNotFound':
            raise NotFoundError(
                'Kraken Futures has no open order %s' % order_id, venue=self.name
            )
        if verdict != 'edited':
            raise RejectedError(
                'Kraken Futures did not edit %s: %s'
                % (order_id, verdict or 'no status'),
                venue=self.name,
            )
        return self.get_order(order_id) or Order(
            id=str(order_id), venue=self.name, status='untouched'
        )

    def flatten(self, symbol) -> Any:
        """Close one contract at market with a reduce-only order."""
        position = self.get_position(symbol)
        if position is None or position.is_flat:
            raise NotFoundError('no open position in %s' % symbol, venue=self.name)
        from ..spec import OrderSpec

        return self._place(
            OrderSpec(
                position.symbol,
                position.side.opposite,
                abs(position.qty),
                OrderType.MARKET,
                reduce_only=True,
            )
        )


def _order_of(item, venue) -> Order:
    """A Kraken Futures open order, read from its own fields."""
    kind = str(item.get('orderType') or '')
    order_type = OPEN_ORDER_TYPES.get(kind)
    limit = _opt(item.get('limitPrice'))
    stop = _opt(item.get('stopPrice'))
    if order_type is OrderType.STOP and limit is not None:
        order_type = OrderType.STOP_LIMIT
    side = str(item.get('side') or '')
    filled = _f(item.get('filledSize'))
    return Order(
        id=str(item.get('order_id') or ''),
        venue=venue,
        symbol=str(item.get('symbol') or ''),
        side=Side(side) if side in ('buy', 'sell') else None,
        qty=filled + _f(item.get('unfilledSize')),
        order_type=order_type,
        status=str(item.get('status') or ''),
        filled_qty=filled,
        limit_price=limit,
        stop_price=stop,
        client_order_id=item.get('cliOrdId') or None,
        raw={'order': item},
    )

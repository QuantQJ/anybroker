"""Tradier -- US stocks, ETFs and options -- through its own REST API.
Standard library only.

This venue speaks Tradier's dialect. An order is a form-encoded POST to
``/v1/accounts/{account_id}/orders`` with a ``class``, a ``symbol``, a
``side``, a whole-number ``quantity``, a ``type`` of ``market``, ``limit``,
``stop`` or ``stop_limit`` and a ``duration`` of ``day``, ``gtc``, ``pre`` or
``post``. The limit price is ``price`` and the stop price is ``stop``. Those
names and values were read from Tradier's published reference.

What Tradier's rules mean here:

**The side says what the order does to the position.** Tradier's equity sides
are ``buy``, ``sell``, ``sell_short`` and ``buy_to_cover``. ``Side.BUY`` sends
``buy`` and ``Side.SELL`` sends ``sell``; this venue does not guess that a
sell is a short sale. Open or close a short by naming Tradier's side in
``extra``::

    venue.market('AAPL', Side.SELL, 10, extra={'side': 'sell_short'})
    venue.market('AAPL', Side.BUY, 10, extra={'side': 'buy_to_cover'})

``flatten()`` reads the position and chooses ``sell`` or ``buy_to_cover``
itself.

**An option order is its own class.** Name it in Tradier's terms through
``extra``: ``class: option``, the OCC ``option_symbol`` and a side of
``buy_to_open``, ``buy_to_close``, ``sell_to_open`` or ``sell_to_close``, with
the underlying as the symbol.

**Durations are day and good-til-cancelled.** There is no immediate-or-cancel,
fill-or-kill or good-til-date. ``pre`` and ``post`` -- the extended sessions --
have no neutral name; set ``extra={'duration': 'pre'}``.

**There is no trailing stop**, and quantities are whole numbers.

**An accepted order is only received.** Tradier answers ``status: ok`` when it
takes the order, and its own guidance is that a later system can still reject
it. Read the order back before relying on it.

**``tag`` is a label, not a key.** ``client_order_id`` travels as Tradier's
``tag`` and comes back on the order, but Tradier does not refuse a repeat.
The duplicate check is this library's own.

**A changed order keeps its quantity.** Tradier's change call takes ``type``,
``duration``, ``price`` and ``stop``. A new quantity is a cancel and a new
order.

**Paper is Tradier's sandbox**, ``sandbox.tradier.com``, with its own token.
A token sent to the other environment is refused by Tradier with a 401, and a
venue built for ``Env.PAPER`` has no route to the live host.

**Rate limits arrive as HTTP 400** with a quota-violation body, not 429. Both
are raised as ``ThrottledError``.
"""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

from ..enums import Env, OrderType, Side, TimeInForce
from ..errors import (
    AuthError,
    BrokerError,
    ConfigError,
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
    'TradierVenue',
    'TRADIER_HOSTS',
    'TRADIER_ORDER_TYPES',
    'TRADIER_DURATIONS',
    'TRADIER_EQUITY_SIDES',
    'TRADIER_OPTION_SIDES',
]

TRADIER_HOSTS = {
    Env.LIVE: 'https://api.tradier.com',
    Env.PAPER: 'https://sandbox.tradier.com',
}

#: Tradier's own ``type`` values.
TRADIER_ORDER_TYPES = {
    OrderType.MARKET: 'market',
    OrderType.LIMIT: 'limit',
    OrderType.STOP: 'stop',
    OrderType.STOP_LIMIT: 'stop_limit',
}

#: Tradier's own ``duration`` values for the times in force it has. ``pre``
#: and ``post`` are reached through ``extra``.
TRADIER_DURATIONS = {TimeInForce.DAY: 'day', TimeInForce.GTC: 'gtc'}

TRADIER_EQUITY_SIDES = ('buy', 'sell', 'sell_short', 'buy_to_cover')
TRADIER_OPTION_SIDES = ('buy_to_open', 'buy_to_close', 'sell_to_open', 'sell_to_close')

_SIDE = {Side.BUY: 'buy', Side.SELL: 'sell'}
_BUYS = ('buy', 'buy_to_cover', 'buy_to_open', 'buy_to_close')


class TradierVenue(Venue):
    """Tradier.

        venue = TradierVenue(Env.PAPER, token='...', account_id='VA000000')
        venue.limit('AAPL', Side.BUY, 10, 200.0)

    Pass the token, name a JSON file holding ``TRADIER_TOKEN`` (and
    optionally ``TRADIER_ACCOUNT_ID``), or set those environment variables.
    With no ``account_id`` the venue reads the profile and uses the account
    if there is exactly one.
    """

    name = 'tradier'
    capabilities = Capabilities(
        order_types=frozenset(TRADIER_ORDER_TYPES),
        trailing_forms=frozenset(),
        supports_paper=True,
        supports_brackets=False,
        supports_modify=True,
        supports_reduce_only=False,
        supports_quotes=True,
        notes=(
            'durations are day and gtc (pre and post through extra); whole '
            'shares only; no trailing stop. A short sale or a cover names '
            "Tradier's side in extra. A change keeps the quantity. Paper is "
            'the sandbox with its own token.'
        ),
    )

    TOKEN_VAR = 'TRADIER_TOKEN'
    ACCOUNT_VAR = 'TRADIER_ACCOUNT_ID'

    def __init__(
        self,
        env,
        *,
        token=None,
        account_id=None,
        credential_path=None,
        timeout=10,
        transport=None,
    ) -> None:
        super().__init__(env)
        self._token = token
        self._account_id = str(account_id) if account_id else None
        self._credential_path = credential_path
        self._base_url = TRADIER_HOSTS[self.env]
        self._timeout = timeout
        self._transport = transport or _http.send

    # ── lifecycle ───────────────────────────────────────────────────────────

    def connect(self) -> Venue:
        """Resolve the account, so a bad token fails here."""
        self._account()
        return self

    def _resolve_token(self) -> str:
        if self._token:
            return str(self._token)
        import os

        if self._credential_path:
            data = _read_credentials(self._credential_path, self.name)
            token = data.get(self.TOKEN_VAR)
            if not token:
                raise ConfigError(
                    '%s has no %s' % (self._credential_path, self.TOKEN_VAR),
                    venue=self.name,
                )
            if not self._account_id and data.get(self.ACCOUNT_VAR):
                self._account_id = str(data[self.ACCOUNT_VAR])
            self._token = str(token)
            return self._token
        token = os.environ.get(self.TOKEN_VAR)
        if token:
            if not self._account_id and os.environ.get(self.ACCOUNT_VAR):
                self._account_id = os.environ[self.ACCOUNT_VAR]
            self._token = token
            return token
        raise ConfigError(
            'no Tradier token was given. Use one of:\n'
            '  TradierVenue(env, token=..., account_id=...)\n'
            '  TradierVenue(env, credential_path="/your/tradier.json")\n'
            '  %s (and %s) in the environment' % (self.TOKEN_VAR, self.ACCOUNT_VAR),
            venue=self.name,
        )

    def _account(self) -> str:
        """The account this venue trades: the one named, else the only one."""
        self._resolve_token()
        if self._account_id:
            return self._account_id
        profile = self._request('GET', '/v1/user/profile').get('profile') or {}
        accounts = _many(profile.get('account'))
        numbers = [str(a.get('account_number') or '') for a in accounts]
        numbers = [n for n in numbers if n]
        if len(numbers) != 1:
            raise ConfigError(
                'this Tradier token reaches %d accounts; name one with '
                'account_id=...' % len(numbers),
                venue=self.name,
            )
        self._account_id = numbers[0]
        return self._account_id

    # ── transport ───────────────────────────────────────────────────────────

    def _request(self, verb, path, params=None) -> dict:
        write = verb != 'GET'
        headers = {
            'Authorization': 'Bearer ' + self._resolve_token(),
            'Accept': 'application/json',
            'User-Agent': 'anybroker',
        }
        url = self._base_url + path
        body = None
        encoded = urllib.parse.urlencode(params or {})
        if verb in ('POST', 'PUT'):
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
        text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        if status >= 300 or not isinstance(payload, dict):
            raise self._translate(status, payload, text, write=write)
        if payload.get('errors') or payload.get('fault'):
            raise self._translate(400, payload, text, write=write)
        return payload

    def _translate(self, status, payload, text, *, write) -> BrokerError:
        """Tradier's statuses and error bodies."""
        reason = _reason(payload) or text.strip()[:300] or 'no body'
        if 'quota violation' in reason.lower() or status == 429:
            return ThrottledError(
                'Tradier rate limited the request', venue=self.name, detail=reason
            )
        if status in (401, 403):
            return AuthError(
                'Tradier rejected the token, or it belongs to the other '
                'environment or lacks access to this account',
                venue=self.name,
                detail=reason,
            )
        if status == 404:
            return NotFoundError(reason, venue=self.name)
        if 400 <= status < 500:
            return RejectedError(
                'Tradier refused the request: %s' % reason, venue=self.name
            )
        return TransportError(
            'Tradier answered HTTP %s: %s%s'
            % (status, reason, _RECONCILE if write else ''),
            venue=self.name,
            ambiguous=write,
        )

    # ── reads ───────────────────────────────────────────────────────────────

    def get_account(self) -> Account:
        account = self._account()
        payload = self._request('GET', '/v1/accounts/%s/balances' % account)
        balances = payload.get('balances') or {}
        return Account(
            id=str(balances.get('account_number') or account),
            venue=self.name,
            cash=_f(balances.get('total_cash')),
            equity=_f(balances.get('total_equity')),
            open_pnl=_f(balances.get('open_pl')),
            raw={'balances': balances},
        )

    def list_positions(self) -> list[Position]:
        payload = self._request('GET', '/v1/accounts/%s/positions' % self._account())
        out = []
        for item in _many(_inner(payload.get('positions'), 'position')):
            qty = _f(item.get('quantity'))
            if not qty:
                continue
            # cost_basis is Tradier's total for the position, not a price.
            out.append(
                Position(
                    symbol=str(item.get('symbol') or ''),
                    venue=self.name,
                    qty=qty,
                    avg_price=abs(_f(item.get('cost_basis')) / qty),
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
        payload = self._request(
            'GET',
            '/v1/accounts/%s/orders' % self._account(),
            {'includeTags': 'true'},
        )
        items = _many(_inner(payload.get('orders'), 'order'))
        return [_order_of(item, self.name) for item in items]

    def get_order(self, order_id) -> Any:
        try:
            payload = self._request(
                'GET',
                '/v1/accounts/%s/orders/%s' % (self._account(), order_id),
                {'includeTags': 'true'},
            )
        except (NotFoundError, RejectedError):
            return None
        item = payload.get('order')
        return _order_of(item, self.name) if isinstance(item, dict) else None

    def get_quote(self, symbol) -> Quote:
        payload = self._request('GET', '/v1/markets/quotes', {'symbols': str(symbol)})
        rows = _many(_inner(payload.get('quotes'), 'quote'))
        if not rows:
            raise NotFoundError('Tradier has no quote for %s' % symbol, venue=self.name)
        row = rows[0]
        return Quote(
            symbol=str(row.get('symbol') or symbol),
            venue=self.name,
            bid=_opt(row.get('bid')),
            ask=_opt(row.get('ask')),
            last=_opt(row.get('last')),
            raw={'quote': row},
        )

    # ── writes ──────────────────────────────────────────────────────────────

    def _place(self, spec) -> Order:
        spec.validate()
        self.capabilities.require_order_type(spec.order_type, self.name)
        if spec.is_bracket:
            self.capabilities.require_brackets(self.name)
        if spec.reduce_only:
            raise UnsupportedError(
                'Tradier has no reduce-only flag; its sides say what an order '
                'does to the position (sell, buy_to_cover)',
                venue=self.name,
            )
        fields = self._order_fields(spec)
        self._persist_submission_symbol(spec, fields['symbol'])
        payload = self._request(
            'POST', '/v1/accounts/%s/orders' % self._account(), fields
        )
        answer = payload.get('order') or {}
        order_id = str(answer.get('id') or '')
        if not order_id:
            raise TransportError(
                'Tradier answered without an order id' + _RECONCILE,
                venue=self.name,
                ambiguous=True,
            )
        return Order(
            id=order_id,
            venue=self.name,
            symbol=fields.get('option_symbol') or fields['symbol'],
            side=spec.side,
            qty=float(spec.qty),
            order_type=spec.order_type,
            status='pending',
            limit_price=spec.limit_price,
            stop_price=spec.stop_price,
            client_order_id=fields.get('tag'),
            raw={'order': answer},
        )

    def _order_fields(self, spec) -> dict:
        """The form fields Tradier's order endpoint takes for this spec."""
        extra = dict(spec.extra or {})
        if spec.time_in_force not in TRADIER_DURATIONS and 'duration' not in extra:
            raise UnsupportedError(
                "Tradier's durations are day, gtc, pre and post; it has no "
                'immediate-or-cancel, fill-or-kill or good-til-date',
                venue=self.name,
            )
        if float(spec.qty) != int(float(spec.qty)):
            raise UnsupportedError(
                'Tradier takes whole-number quantities; got %s' % spec.qty,
                venue=self.name,
            )
        kind = spec.order_type
        fields: dict[str, Any] = {
            'class': 'equity',
            'symbol': str(spec.symbol).upper(),
            'side': _SIDE[spec.side],
            'quantity': str(int(float(spec.qty))),
            'type': TRADIER_ORDER_TYPES[kind],
            'duration': TRADIER_DURATIONS.get(spec.time_in_force, 'day'),
        }
        if kind in (OrderType.LIMIT, OrderType.STOP_LIMIT):
            fields['price'] = _s(spec.limit_price)
        if kind in (OrderType.STOP, OrderType.STOP_LIMIT):
            fields['stop'] = _s(spec.stop_price)
        if spec.client_order_id:
            fields['tag'] = str(spec.client_order_id)
        fields.update(extra)
        allowed = (
            TRADIER_OPTION_SIDES
            if fields['class'] == 'option'
            else TRADIER_EQUITY_SIDES
        )
        if fields['class'] in ('equity', 'option') and fields['side'] not in allowed:
            raise ConfigError(
                'a Tradier %s order takes a side of %s; got %r'
                % (fields['class'], ', '.join(allowed), fields['side']),
                venue=self.name,
            )
        if fields['class'] == 'option' and not fields.get('option_symbol'):
            raise ConfigError(
                'a Tradier option order needs option_symbol, the OCC symbol',
                venue=self.name,
            )
        return fields

    def cancel(self, order_id) -> Any:
        self._request(
            'DELETE', '/v1/accounts/%s/orders/%s' % (self._account(), order_id)
        )
        return Order(id=str(order_id), venue=self.name, status='pending_cancel')

    def modify(self, order_id, **changes) -> Any:
        """Tradier's change call: type, duration, price and stop -- not quantity."""
        mapping = {
            'limit_price': 'price',
            'stop_price': 'stop',
            'order_type': 'type',
            'time_in_force': 'duration',
        }
        fields = {}
        for key, value in changes.items():
            if key == 'qty':
                raise ConfigError(
                    'Tradier cannot change the quantity of an order; cancel '
                    'it and place a new one',
                    venue=self.name,
                )
            if key not in mapping:
                raise ConfigError(
                    'a Tradier order cannot have %r changed; it takes %s'
                    % (key, ', '.join(sorted(mapping))),
                    venue=self.name,
                )
            if key == 'order_type':
                fields['type'] = TRADIER_ORDER_TYPES[OrderType(value)]
            elif key == 'time_in_force':
                fields['duration'] = TRADIER_DURATIONS[TimeInForce(value)]
            else:
                fields[mapping[key]] = _s(value)
        self._request(
            'PUT', '/v1/accounts/%s/orders/%s' % (self._account(), order_id), fields
        )
        return self.get_order(order_id) or Order(
            id=str(order_id), venue=self.name, status='open'
        )

    def flatten(self, symbol) -> Any:
        """Close one symbol at market: ``sell`` a long, ``buy_to_cover`` a short."""
        position = self.get_position(symbol)
        if position is None or position.is_flat:
            raise NotFoundError('no open position in %s' % symbol, venue=self.name)
        from ..spec import OrderSpec

        if position.qty > 0:
            return self._place(
                OrderSpec(position.symbol, Side.SELL, position.qty, OrderType.MARKET)
            )
        return self._place(
            OrderSpec(
                position.symbol,
                Side.BUY,
                abs(position.qty),
                OrderType.MARKET,
                extra={'side': 'buy_to_cover'},
            )
        )


def _inner(container, key) -> Any:
    """Tradier writes an empty collection as the string ``"null"``."""
    return container.get(key) if isinstance(container, dict) else None


def _many(value) -> list:
    """One item arrives as an object, several as an array, none as nothing."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    return []


def _reason(payload) -> str:
    if not isinstance(payload, dict):
        return ''
    errors = payload.get('errors')
    if isinstance(errors, dict):
        found = errors.get('error')
        if isinstance(found, list):
            return '; '.join(str(e) for e in found)
        if found:
            return str(found)
    fault = payload.get('fault')
    if isinstance(fault, dict):
        return str(fault.get('faultstring') or fault)
    return ''


def _order_of(item, venue) -> Order:
    """A Tradier order, read from its own fields."""
    reverse = {v: k for k, v in TRADIER_ORDER_TYPES.items()}
    side = str(item.get('side') or '')
    kind = str(item.get('type') or '')
    return Order(
        id=str(item.get('id') or ''),
        venue=venue,
        symbol=str(item.get('option_symbol') or item.get('symbol') or ''),
        side=(Side.BUY if side in _BUYS else Side.SELL) if side else None,
        qty=_f(item.get('quantity')),
        order_type=reverse.get(kind),
        status=str(item.get('status') or ''),
        filled_qty=_f(item.get('exec_quantity')),
        avg_fill_price=_f(item.get('avg_fill_price')),
        limit_price=_opt(item.get('price')) if 'limit' in kind else None,
        stop_price=_opt(item.get('stop_price')) if 'stop' in kind else None,
        client_order_id=item.get('tag') or None,
        raw={'order': item},
    )

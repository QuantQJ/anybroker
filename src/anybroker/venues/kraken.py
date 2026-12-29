"""Kraken spot, through Kraken's own REST API. Standard library only.

This venue speaks Kraken's dialect and nothing more general. An order is a
``pair``, a ``type`` of ``buy`` or ``sell``, an ``ordertype`` and a ``volume``;
``price`` and ``price2`` mean different things for each ``ordertype``:

==================  ======================  ==================
``ordertype``        ``price``               ``price2``
==================  ======================  ==================
``market``           --                      --
``limit``            limit price             --
``stop-loss``        trigger price           --
``stop-loss-limit``  trigger price           limit price
``trailing-stop``    ``+`` trailing offset   --
==================  ======================  ==================

A trailing offset is written with a leading ``+``, and with a trailing ``%``
when it is a percentage. Private calls are form-encoded POSTs signed with
HMAC-SHA512 over the path and a SHA-256 of the nonce and body, and every
answer is ``{"error": [...], "result": {...}}`` -- a refusal arrives with HTTP
200 and a code such as ``EOrder:Insufficient funds``.

What Kraken's rules mean here:

**Times in force are GTC, IOC, GTD and FOK.** There is no day order.
``TimeInForce.DAY`` -- this library's default -- takes Kraken's default,
good-til-cancelled. A market order executes on arrival and sends none of them;
asking it for FOK or GTD, which it would not honour, is refused.

**A good-til-date order needs Kraken's ``expiretm``.** ``good_til`` is sent
as written: a unix timestamp, or ``+<n>`` for that many seconds from now.

**A trailing stop-limit takes a limit *offset*, not a limit price**, which an
``OrderSpec`` cannot express, so it is refused.

**There is no paper environment** for spot.

**A spot holding is a balance.** A position is the balance of an asset, named
by the pair it trades against ``quote`` (``ZUSD`` by default), read from
Kraken's own ``AssetPairs``. Balances Kraken holds in its earn programmes
carry a dotted suffix and are not tradable, so they are left out. Margin
positions are not read by this venue.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
from typing import Any

from .._files import shared_mode
from ..enums import OrderType, Side, TimeInForce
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

__all__ = ['KrakenVenue', 'KRAKEN_ORDER_TYPES', 'KRAKEN_TIF', 'KRAKEN_API']

KRAKEN_API = 'https://api.kraken.com'

#: Kraken's own ``ordertype`` values for the types this venue sends.
KRAKEN_ORDER_TYPES = {
    OrderType.MARKET: 'market',
    OrderType.LIMIT: 'limit',
    OrderType.STOP: 'stop-loss',
    OrderType.STOP_LIMIT: 'stop-loss-limit',
    OrderType.TRAILING_STOP: 'trailing-stop',
}

#: Kraken's own ``timeinforce`` values. DAY sends none and takes the default.
KRAKEN_TIF = {
    TimeInForce.DAY: None,
    TimeInForce.GTC: 'GTC',
    TimeInForce.IOC: 'IOC',
    TimeInForce.GTD: 'GTD',
    TimeInForce.FOK: 'FOK',
}

KRAKEN_SIDE = {Side.BUY: 'buy', Side.SELL: 'sell'}


class KrakenVenue(Venue):
    """Kraken spot.

        venue = KrakenVenue(Env.LIVE, api_key='...', api_secret='...')
        venue.limit('XBTUSD', Side.BUY, 0.01, 61250.0)

    ``api_secret`` is the base64 private key Kraken shows once when the key
    is created. Pass both values, name a JSON file holding ``KRAKEN_API_KEY``
    and ``KRAKEN_API_SECRET``, or set those two environment variables.
    """

    name = 'kraken'
    capabilities = Capabilities(
        order_types=frozenset(KRAKEN_ORDER_TYPES),
        trailing_forms=frozenset({'amount', 'percent'}),
        supports_paper=False,
        supports_brackets=False,
        supports_modify=True,
        supports_reduce_only=False,
        supports_quotes=True,
        notes=(
            'spot only. Times in force are GTC, IOC, GTD and FOK; no day '
            'order and no paper account. A trailing stop-limit '
            'takes a limit offset and is not offered here.'
        ),
    )

    KEY_VAR = 'KRAKEN_API_KEY'
    SECRET_VAR = 'KRAKEN_API_SECRET'

    def __init__(
        self,
        env,
        *,
        api_key=None,
        api_secret=None,
        credential_path=None,
        quote='ZUSD',
        base_url=KRAKEN_API,
        timeout=10,
        transport=None,
        clock=None,
    ) -> None:
        super().__init__(env)
        self._api_key = api_key
        self._api_secret = api_secret
        self._credential_path = credential_path
        self.quote = str(quote)
        self._base_url = str(base_url).rstrip('/')
        self._timeout = timeout
        self._transport = transport or _http.send
        self._clock = clock or time.time
        self._last_nonce = 0
        self._pairs: dict | None = None

    # ── lifecycle ───────────────────────────────────────────────────────────

    def connect(self) -> Venue:
        """Read the balance, so bad keys fail here and not at the first order."""
        self._private('Balance')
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
            'no Kraken key was given. Use one of:\n'
            '  KrakenVenue(env, api_key=..., api_secret=...)\n'
            '  KrakenVenue(env, credential_path="/your/kraken.json")\n'
            '  %s and %s in the environment' % (self.KEY_VAR, self.SECRET_VAR),
            venue=self.name,
        )

    # ── transport ───────────────────────────────────────────────────────────

    def _nonce(self) -> int:
        """Kraken wants every nonce larger than the last one from this key."""
        nonce = max(int(self._clock() * 1000), self._last_nonce + 1)
        self._last_nonce = nonce
        return nonce

    def _private(self, method, data=None, *, write=False) -> Any:
        key, secret = self._resolve_keys()
        path = '/0/private/' + method
        fields = dict(data or {})
        fields['nonce'] = self._nonce()
        body = urllib.parse.urlencode(fields)
        digest = hashlib.sha256((str(fields['nonce']) + body).encode()).digest()
        try:
            signature = hmac.new(
                base64.b64decode(secret), path.encode() + digest, hashlib.sha512
            )
        except (ValueError, TypeError) as exc:
            raise ConfigError(
                'the Kraken private key is not valid base64', venue=self.name
            ) from exc
        headers = {
            'API-Key': key,
            'API-Sign': base64.b64encode(signature.digest()).decode(),
            'Content-Type': 'application/x-www-form-urlencoded',
            'User-Agent': 'anybroker',
        }
        return self._call('POST', path, headers, body.encode(), write=write)

    def _public(self, method, params=None) -> Any:
        path = '/0/public/' + method
        if params:
            path += '?' + urllib.parse.urlencode(params)
        return self._call('GET', path, {'User-Agent': 'anybroker'}, None, write=False)

    def _call(self, verb, path, headers, body, *, write) -> Any:
        try:
            status, raw = self._transport(
                verb, self._base_url + path, headers, body, self._timeout
            )
        except TransportError as exc:
            exc.venue = self.name
            exc.ambiguous = write
            raise
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise TransportError(
                'Kraken answered HTTP %s with no readable body%s'
                % (status, _RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        errors = [str(e) for e in payload.get('error') or []]
        if errors:
            raise self._translate(errors, write=write)
        if status >= 400:
            raise TransportError(
                'Kraken answered HTTP %s%s' % (status, _RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        return payload.get('result') or {}

    def _translate(self, errors, *, write) -> BrokerError:
        """Kraken's error strings, classified by their own prefixes."""
        text = '; '.join(errors)
        first = errors[0]
        if first.startswith('EOrder:Unknown order') or 'Unknown asset pair' in first:
            return NotFoundError(text, venue=self.name)
        if 'Rate limit' in first or first.startswith('EAPI:Too many'):
            return ThrottledError(
                'Kraken rate limited the request', venue=self.name, detail=text
            )
        if first.startswith(('EAPI:Invalid', 'EGeneral:Permission denied')):
            return AuthError(
                'Kraken rejected the key, signature or nonce, or the key lacks '
                'the permission',
                venue=self.name,
                detail=text,
            )
        if first.startswith('EService:'):
            return TransportError(
                'Kraken is unavailable: %s%s' % (text, _RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        return RejectedError('Kraken refused the request: %s' % text, venue=self.name)

    # ── reads ───────────────────────────────────────────────────────────────

    def _asset_pairs(self) -> dict:
        if self._pairs is None:
            self._pairs = self._public('AssetPairs')
        return self._pairs

    def _pair_for(self, asset) -> str | None:
        """Kraken's ``altname`` for the pair that trades ``asset`` against ``quote``."""
        for item in self._asset_pairs().values():
            if item.get('base') == asset and item.get('quote') == self.quote:
                return str(item.get('altname') or '')
        return None

    def _base_of(self, pair) -> str | None:
        wanted = str(pair).upper()
        for name, item in self._asset_pairs().items():
            names = {name.upper(), str(item.get('altname') or '').upper()}
            names.add(str(item.get('wsname') or '').upper())
            if wanted in names:
                return str(item.get('base') or '')
        return None

    def get_account(self) -> Account:
        """Kraken's own trade balance in ``quote``: ``eb``, ``e`` and ``n``."""
        trade = self._private('TradeBalance', {'asset': self.quote})
        balances = self._private('Balance')
        return Account(
            id='kraken',
            venue=self.name,
            cash=_f(balances.get(self.quote)),
            equity=_f(trade.get('eb')),
            open_pnl=_f(trade.get('n')),
            currency=self.quote,
            raw={'TradeBalance': trade, 'Balance': balances},
        )

    def list_positions(self) -> list[Position]:
        out = []
        for asset, amount in self._private('Balance').items():
            qty = _f(amount)
            if not qty or asset == self.quote or '.' in asset:
                continue
            pair = self._pair_for(asset)
            if not pair:
                continue
            out.append(
                Position(
                    symbol=pair,
                    venue=self.name,
                    qty=qty,
                    raw={'asset': asset, 'balance': amount},
                )
            )
        return out

    def get_position(self, symbol) -> Position | None:
        wanted = str(symbol).upper()
        base = self._base_of(wanted)
        for position in self.list_positions():
            if position.symbol.upper() == wanted or position.raw['asset'] == base:
                return position
        return None

    def list_orders(self) -> list[Order]:
        opened = self._private('OpenOrders').get('open') or {}
        return [_order_of(txid, item, self.name) for txid, item in opened.items()]

    def get_order(self, order_id) -> Any:
        try:
            found = self._private('QueryOrders', {'txid': str(order_id)})
        except (NotFoundError, RejectedError):
            return None
        item = found.get(str(order_id))
        return _order_of(str(order_id), item, self.name) if item else None

    def get_quote(self, symbol) -> Quote:
        result = self._public('Ticker', {'pair': str(symbol)})
        if not result:
            raise NotFoundError('no ticker for %s' % symbol, venue=self.name)
        row = next(iter(result.values()))
        return Quote(
            symbol=str(symbol),
            venue=self.name,
            bid=_opt((row.get('b') or [None])[0]),
            ask=_opt((row.get('a') or [None])[0]),
            last=_opt((row.get('c') or [None])[0]),
            raw={'Ticker': row},
        )

    # ── writes ──────────────────────────────────────────────────────────────

    def _place(self, spec) -> Order:
        spec.validate()
        self.capabilities.require_order_type(spec.order_type, self.name)
        self.capabilities.require_trailing_form(spec, self.name)
        if spec.is_bracket:
            self.capabilities.require_brackets(self.name)
        if spec.reduce_only:
            raise UnsupportedError(
                'reduce_only applies to Kraken margin orders, which this spot '
                'venue does not send',
                venue=self.name,
            )
        fields = self._add_order_fields(spec)
        self._persist_submission_symbol(spec, fields['pair'])
        result = self._private('AddOrder', fields, write=True)
        txids = result.get('txid') or []
        if not txids:
            raise TransportError(
                'Kraken accepted AddOrder but returned no txid' + _RECONCILE,
                venue=self.name,
                ambiguous=True,
            )
        return Order(
            id=str(txids[0]),
            venue=self.name,
            symbol=fields['pair'],
            side=spec.side,
            qty=float(spec.qty),
            order_type=spec.order_type,
            status='pending',
            limit_price=spec.limit_price,
            stop_price=spec.stop_price,
            client_order_id=fields.get('cl_ord_id'),
            raw={'AddOrder': result},
        )

    def _add_order_fields(self, spec) -> dict:
        """The form fields Kraken's ``AddOrder`` takes for this spec."""
        kind = spec.order_type
        fields: dict[str, Any] = {
            'pair': str(spec.symbol),
            'type': KRAKEN_SIDE[spec.side],
            'ordertype': KRAKEN_ORDER_TYPES[kind],
            'volume': _s(spec.qty),
        }
        if kind is OrderType.LIMIT:
            fields['price'] = _s(spec.limit_price)
        elif kind is OrderType.STOP:
            fields['price'] = _s(spec.stop_price)
        elif kind is OrderType.STOP_LIMIT:
            fields['price'] = _s(spec.stop_price)
            fields['price2'] = _s(spec.limit_price)
        elif kind is OrderType.TRAILING_STOP:
            if spec.trail_amount is not None:
                fields['price'] = '+' + _s(spec.trail_amount)
            else:
                fields['price'] = '+' + _s(spec.trail_percent) + '%'
        tif = KRAKEN_TIF[spec.time_in_force]
        if kind is OrderType.MARKET:
            if spec.time_in_force in (TimeInForce.FOK, TimeInForce.GTD):
                raise UnsupportedError(
                    'a Kraken market order executes on arrival and can fill in '
                    'part; it takes no %s. Use a limit order.' % tif,
                    venue=self.name,
                )
        elif tif:
            fields['timeinforce'] = tif
        if spec.time_in_force is TimeInForce.GTD:
            fields['expiretm'] = str(spec.good_til)
        if spec.client_order_id:
            fields['cl_ord_id'] = str(spec.client_order_id)
        fields.update(spec.extra or {})
        return fields

    def cancel(self, order_id) -> Any:
        result = self._private('CancelOrder', {'txid': str(order_id)}, write=True)
        if not int(result.get('count') or 0):
            raise NotFoundError(
                'Kraken cancelled nothing for %s' % order_id, venue=self.name
            )
        status = 'pending_cancel' if result.get('pending') else 'canceled'
        return Order(id=str(order_id), venue=self.name, status=status)

    def cancel_all(self) -> list:
        """Kraken cancels every open order in one call -- ``CancelAll``."""
        working = [o.id for o in self.working_orders()]
        self._private('CancelAll', write=True)
        return working

    def modify(self, order_id, **changes) -> Any:
        """Kraken's ``AmendOrder``: the order keeps its txid and queue priority."""
        mapping = {
            'qty': 'order_qty',
            'limit_price': 'limit_price',
            'stop_price': 'trigger_price',
        }
        fields = {'txid': str(order_id)}
        for key, value in changes.items():
            if key not in mapping:
                raise ConfigError(
                    'a Kraken order cannot have %r amended; it takes %s'
                    % (key, ', '.join(sorted(mapping))),
                    venue=self.name,
                )
            fields[mapping[key]] = _s(value)
        self._private('AmendOrder', fields, write=True)
        return self.get_order(order_id) or Order(
            id=str(order_id), venue=self.name, status='open'
        )

    def flatten(self, symbol) -> Any:
        """Sell the whole balance of the pair's base asset at market."""
        position = self.get_position(symbol)
        if position is None or position.qty <= 0:
            raise NotFoundError('no balance to sell in %s' % symbol, venue=self.name)
        from ..spec import OrderSpec

        return self._place(
            OrderSpec(str(symbol), Side.SELL, position.qty, OrderType.MARKET)
        )


_RECONCILE = (
    ' -- if this was a write, it may or may not have been accepted. Read '
    'order state before sending anything else.'
)


def _order_of(txid, item, venue) -> Order:
    """A Kraken order, read from its own ``descr`` and volume fields."""
    descr = item.get('descr') or {}
    kind = str(descr.get('ordertype') or '')
    reverse = {v: k for k, v in KRAKEN_ORDER_TYPES.items()}
    side = str(descr.get('type') or '')
    limit = stop = None
    if kind == 'limit':
        limit = _opt(descr.get('price'))
    elif kind == 'stop-loss':
        stop = _opt(descr.get('price'))
    elif kind == 'stop-loss-limit':
        stop, limit = _opt(descr.get('price')), _opt(descr.get('price2'))
    return Order(
        id=str(txid),
        venue=venue,
        symbol=str(descr.get('pair') or ''),
        side=Side(side) if side in ('buy', 'sell') else None,
        qty=_f(item.get('vol')),
        order_type=reverse.get(kind),
        status=str(item.get('status') or ''),
        filled_qty=_f(item.get('vol_exec')),
        avg_fill_price=_f(item.get('price')),
        limit_price=limit,
        stop_price=stop,
        client_order_id=item.get('cl_ord_id') or None,
        raw={'order': item},
    )


def _read_credentials(path, venue) -> dict:
    """A JSON credential file the caller named, refused if others can read it."""
    import pathlib

    target = pathlib.Path(path).expanduser()
    if not target.exists():
        raise ConfigError('no credential file at %s' % target, venue=venue)
    mode = shared_mode(target)
    if mode is not None:
        raise ConfigError(
            '%s is readable by others (mode %o); run: chmod 600 %s'
            % (target, mode, target),
            venue=venue,
        )
    try:
        data = json.loads(target.read_text())
    except ValueError as exc:
        raise ConfigError(
            '%s is not valid JSON: %s' % (target, exc), venue=venue
        ) from exc
    if not isinstance(data, dict):
        raise ConfigError('%s is not a JSON object' % target, venue=venue)
    return data


def _s(value) -> str:
    """A number as a plain decimal string, no exponent."""
    text = format(float(value), '.12f').rstrip('0').rstrip('.')
    return text or '0'


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _opt(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

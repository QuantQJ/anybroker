"""OKX, through its own v5 REST API. Standard library only.

This venue speaks OKX's dialect. An order is an ``instId`` such as
``BTC-USDT`` (spot), ``BTC-USDT-SWAP`` (perpetual) or ``BTC-USD-250328``
(expiry future), a ``tdMode``, a ``side``, an ``ordType`` and a ``sz``. OKX
keeps two order books of its own, and this venue uses both:

**Ordinary orders** go to ``/api/v5/trade/order``. The ``ordType`` carries the
time in force: ``market``, ``limit``, ``ioc`` and ``fok``.

**Algo orders** go to ``/api/v5/trade/order-algo`` and are identified by an
``algoId``, not an ``ordId``. A stop is OKX's ``trigger`` order --
``triggerPx``, and an ``orderPx`` of ``-1`` for a market order when it fires
or a price for a limit order. A trailing stop is OKX's ``move_order_stop`` --
``callbackSpread`` for a price distance, ``callbackRatio`` for a ratio, where
``0.01`` is one percent.

Those names and values were read from OKX's published v5 reference.

What OKX's rules mean here:

**There is no day order and no good-til-date.** ``TimeInForce.DAY`` -- this
library's default -- and ``GTC`` both send a resting ``limit``.

**A spot market buy is sized in the quote currency unless told otherwise.**
OKX's default ``tgtCcy`` is ``quote_ccy`` for a buy. This venue sends
``tgtCcy: base_ccy`` on every spot market order, so ``qty`` is always the
base quantity, as it is on every other venue.

**``tdMode`` is yours to choose.** ``cash`` (the default here) is spot without
margin; derivatives need ``cross`` or ``isolated``. Set it once on the venue or
per order through ``extra``.

**Every cancel and amend needs the ``instId``.** The venue remembers it for
orders it placed and finds it in the pending lists for any other. An order that
is in neither -- finished, or from an earlier session -- is reached by naming its
``symbol``; one that filled in the last three days is found through its fills.

**Paper is OKX demo trading**: the same host with the header
``x-simulated-trading: 1`` and demo keys. A venue built for ``Env.PAPER``
sends that header on every request.

**The host depends on where the account was registered.** OKX's reference
gives ``us.okx.com`` for accounts registered on app.okx.com and
``eea.okx.com`` for my.okx.com; pass ``region='us'`` or ``region='eea'``.

**``clOrdId`` is enforced by OKX** (code 51016), raised as
``DuplicateOrderError``. It takes letters and digits only, up to 32.
"""

from __future__ import annotations

import base64
import datetime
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

__all__ = ['OkxVenue', 'OKX_HOSTS', 'OKX_LIMIT_ORD_TYPES', 'OKX_ALGO_ORD_TYPES']

#: OKX's API hosts, by where the account was registered.
OKX_HOSTS = {
    'global': 'https://openapi.okx.com',
    'us': 'https://us.okx.com',
    'eea': 'https://eea.okx.com',
}

#: The ``ordType`` a limit order takes for each time in force.
OKX_LIMIT_ORD_TYPES = {
    TimeInForce.DAY: 'limit',
    TimeInForce.GTC: 'limit',
    TimeInForce.IOC: 'ioc',
    TimeInForce.FOK: 'fok',
}

#: The algo ``ordType`` values this venue places and lists.
OKX_ALGO_ORD_TYPES = ('trigger', 'move_order_stop', 'conditional,oco')

OKX_SIDE = {Side.BUY: 'buy', Side.SELL: 'sell'}

_ORD_TYPES = {
    'market': OrderType.MARKET,
    'limit': OrderType.LIMIT,
    'post_only': OrderType.LIMIT,
    'ioc': OrderType.LIMIT,
    'fok': OrderType.LIMIT,
    'move_order_stop': OrderType.TRAILING_STOP,
}

_THROTTLED = {'50011', '50061', '50013'}
_AMBIGUOUS = {'50001', '50004', '50026', '51149'}
_NOT_FOUND = {'51001', '51400', '51401', '51402', '51603'}


class OkxVenue(Venue):
    """OKX.

        venue = OkxVenue(Env.PAPER, api_key='...', api_secret='...',
                         passphrase='...')
        venue.limit('BTC-USDT', Side.BUY, 0.01, 61250.0)

    Pass the key, secret and passphrase, name a JSON file holding
    ``OKX_API_KEY``, ``OKX_API_SECRET`` and ``OKX_API_PASSPHRASE``, or set
    those three environment variables. Demo keys are not live keys.
    """

    name = 'okx'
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
            'ordType carries the time in force: limit, ioc or fok. No day '
            'order and no good-til-date. Stops and trailing stops are algo '
            'orders with an algoId; they can be cancelled but not amended '
            'here. Paper is demo trading with demo keys.'
        ),
    )

    KEY_VAR = 'OKX_API_KEY'
    SECRET_VAR = 'OKX_API_SECRET'
    PASSPHRASE_VAR = 'OKX_API_PASSPHRASE'

    def __init__(
        self,
        env,
        *,
        api_key=None,
        api_secret=None,
        passphrase=None,
        credential_path=None,
        region='global',
        td_mode='cash',
        quote_currency='USDT',
        timeout=10,
        transport=None,
        clock=None,
    ) -> None:
        super().__init__(env)
        if region not in OKX_HOSTS:
            raise ConfigError(
                'region must be one of %s, not %r' % (', '.join(OKX_HOSTS), region),
                venue=self.name,
            )
        self._api_key = api_key
        self._api_secret = api_secret
        self._passphrase = passphrase
        self._credential_path = credential_path
        self._base_url = OKX_HOSTS[region]
        self.td_mode = str(td_mode)
        self.quote_currency = str(quote_currency).upper()
        self._timeout = timeout
        self._transport = transport or _http.send
        self._clock = clock or time.time
        self._inst_ids: dict[str, str] = {}
        self._algo_ids: set[str] = set()

    # ── lifecycle ───────────────────────────────────────────────────────────

    def connect(self) -> Venue:
        """Read the account configuration, so bad keys fail here."""
        self._request('GET', '/api/v5/account/config')
        return self

    def _resolve_keys(self) -> tuple:
        if self._api_key and self._api_secret and self._passphrase:
            return self._api_key, self._api_secret, self._passphrase
        names = (self.KEY_VAR, self.SECRET_VAR, self.PASSPHRASE_VAR)
        if self._credential_path:
            data = _read_credentials(self._credential_path, self.name)
            values = tuple(data.get(n) for n in names)
            if not all(values):
                raise ConfigError(
                    '%s has no %s' % (self._credential_path, ' / '.join(names)),
                    venue=self.name,
                )
            return values
        import os

        values = tuple(os.environ.get(n) for n in names)
        if all(values):
            return values
        raise ConfigError(
            'no OKX key was given. Use one of:\n'
            '  OkxVenue(env, api_key=..., api_secret=..., passphrase=...)\n'
            '  OkxVenue(env, credential_path="/your/okx.json")\n'
            '  %s in the environment' % ', '.join(names),
            venue=self.name,
        )

    # ── transport ───────────────────────────────────────────────────────────

    def _timestamp(self) -> str:
        """ISO 8601 UTC with milliseconds, as OKX signs it."""
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        return now.strftime('%Y-%m-%dT%H:%M:%S.') + '%03dZ' % (now.microsecond // 1000)

    def _request(self, verb, path, params=None, body=None, *, private=True) -> list:
        """One call. Returns OKX's ``data`` array; raises on any other code."""
        write = verb != 'GET'
        if params:
            path += '?' + urllib.parse.urlencode(params)
        payload = '' if body is None else json.dumps(body, separators=(',', ':'))
        headers = {'Content-Type': 'application/json', 'User-Agent': 'anybroker'}
        if self.env is Env.PAPER:
            headers['x-simulated-trading'] = '1'
        if private:
            key, secret, passphrase = self._resolve_keys()
            stamp = self._timestamp()
            digest = hmac.new(
                str(secret).encode(),
                (stamp + verb + path + payload).encode(),
                hashlib.sha256,
            ).digest()
            headers.update(
                {
                    'OK-ACCESS-KEY': key,
                    'OK-ACCESS-SIGN': base64.b64encode(digest).decode(),
                    'OK-ACCESS-TIMESTAMP': stamp,
                    'OK-ACCESS-PASSPHRASE': passphrase,
                }
            )
        try:
            status, raw = self._transport(
                verb,
                self._base_url + path,
                headers,
                payload.encode() if write else None,
                self._timeout,
            )
        except TransportError as exc:
            exc.venue = self.name
            exc.ambiguous = write
            raise
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise TransportError(
                'OKX answered HTTP %s with no readable body%s'
                % (status, _RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        code = str(answer.get('code', ''))
        data = answer.get('data') or []
        if code == '0':
            return data
        # With code 1 or 2 the reason is per item, in sCode and sMsg.
        first = data[0] if data and isinstance(data[0], dict) else {}
        item_code = str(first.get('sCode') or '')
        if item_code and item_code != '0':
            code, message = item_code, str(first.get('sMsg') or '')
        else:
            message = str(answer.get('msg') or '')
        raise self._translate(code, message, status, write=write)

    def _translate(self, code, message, status, *, write) -> BrokerError:
        """OKX's own error codes."""
        detail = {'code': code, 'msg': message}
        text = 'OKX %s: %s' % (code or status, message or 'no message')
        if code in _THROTTLED or status == 429:
            return ThrottledError(
                'OKX rate limited the request', venue=self.name, detail=detail
            )
        if code.startswith('501') or status == 401:
            return AuthError(
                'OKX rejected the key, signature, passphrase or timestamp',
                venue=self.name,
                detail=detail,
            )
        if code == '51016':
            return DuplicateOrderError(
                'OKX already has an order with that clOrdId, and enforces it '
                'itself. Give the new one its own id.',
                venue=self.name,
            )
        if code in _NOT_FOUND:
            return NotFoundError(text, venue=self.name)
        if code in _AMBIGUOUS or status >= 500:
            return TransportError(
                text + (_RECONCILE if write else ''),
                venue=self.name,
                ambiguous=write,
            )
        return RejectedError(text, venue=self.name, detail=detail)

    # ── reads ───────────────────────────────────────────────────────────────

    def get_account(self) -> Account:
        """``totalEq`` is OKX's own total, denominated in USD."""
        config = self._request('GET', '/api/v5/account/config')
        balance = self._request('GET', '/api/v5/account/balance')
        row = balance[0] if balance else {}
        cash = 0.0
        for detail in row.get('details') or []:
            if str(detail.get('ccy') or '').upper() == self.quote_currency:
                cash = _f(detail.get('cashBal'))
        return Account(
            id=str((config[0] if config else {}).get('uid') or ''),
            venue=self.name,
            cash=cash,
            equity=_f(row.get('totalEq')),
            open_pnl=_f(row.get('upl')),
            raw={'balance': row, 'config': config[0] if config else {}},
        )

    def list_positions(self) -> list[Position]:
        """Derivative and margin positions, then spot balances as ``CCY-QUOTE``."""
        out = []
        for item in self._request('GET', '/api/v5/account/positions'):
            qty = _f(item.get('pos'))
            if not qty:
                continue
            if str(item.get('posSide') or '') == 'short':
                qty = -abs(qty)
            out.append(
                Position(
                    symbol=str(item.get('instId') or ''),
                    venue=self.name,
                    qty=qty,
                    avg_price=_f(item.get('avgPx')),
                    open_pnl=_f(item.get('upl')),
                    raw={'position': item},
                )
            )
        balance = self._request('GET', '/api/v5/account/balance')
        for detail in (balance[0] if balance else {}).get('details') or []:
            ccy = str(detail.get('ccy') or '').upper()
            qty = _f(detail.get('cashBal'))
            if not ccy or not qty or ccy == self.quote_currency:
                continue
            out.append(
                Position(
                    symbol='%s-%s' % (ccy, self.quote_currency),
                    venue=self.name,
                    qty=qty,
                    raw={'balance': detail},
                )
            )
        return out

    def list_orders(self) -> list[Order]:
        """Pending ordinary orders, then pending algo orders."""
        out = [
            self._remember(_order_of(item, self.name))
            for item in self._request('GET', '/api/v5/trade/orders-pending')
        ]
        for kind in OKX_ALGO_ORD_TYPES:
            found = self._request(
                'GET', '/api/v5/trade/orders-algo-pending', {'ordType': kind}
            )
            out.extend(self._remember(_algo_order_of(i, self.name)) for i in found)
        return out

    def _remember(self, order) -> Order:
        self._inst_ids[order.id] = order.symbol
        if 'algo' in order.raw:
            self._algo_ids.add(order.id)
        return order

    def _recorded_symbol(self, order_id) -> str:
        """The symbol of a submission recorded against this order id, if any."""
        for submission in self._submissions.values():
            if submission.order_id == order_id:
                return submission.symbol
        return ''

    def _inst_id(self, order_id, symbol=None) -> str:
        """The ``instId`` OKX needs alongside an order id, to change the order.

        The pending lists are read even when the symbol is given: they are what
        tells an algo order from an ordinary one.
        """
        key = str(order_id)
        if key not in self._inst_ids:
            self.list_orders()
        found = self._inst_ids.get(key) or symbol or self._recorded_symbol(key)
        if not found:
            raise NotFoundError(
                'OKX has no pending order %s, and needs its instId to look '
                'any further; pass symbol=' % key,
                venue=self.name,
            )
        return str(found)

    def _filled_inst_id(self, order_id) -> str:
        """The ``instId`` from the order's own recent fills, which need no symbol."""
        for fill in self._request('GET', '/api/v5/trade/fills', {'ordId': order_id}):
            if str(fill.get('ordId') or '') == order_id:
                return str(fill.get('instId') or '')
        return ''

    def get_order(self, order_id, symbol=None) -> Any:
        """One order, working or finished.

        OKX reads a finished order only with its ``instId``. That comes from
        this venue's own record of the order, from ``symbol``, from the pending
        lists or from the order's fills over the last three days. Name the
        ``symbol`` for an order from another session that was cancelled unfilled;
        nothing else here can find that one, and the answer without it is None.
        """
        key = str(order_id)
        inst_id = self._inst_ids.get(key) or symbol or self._recorded_symbol(key)
        if not inst_id:
            self.list_orders()
            inst_id = self._inst_ids.get(key) or self._filled_inst_id(key)
        if inst_id and key not in self._algo_ids:
            params = {'instId': str(inst_id), 'ordId': key}
            order = self._read_one('/api/v5/trade/order', params, _order_of)
            if order is not None or key in self._inst_ids:
                return order
        return self._read_one(
            '/api/v5/trade/order-algo', {'algoId': key}, _algo_order_of
        )

    def _read_one(self, path, params, convert) -> Any:
        try:
            found = self._request('GET', path, params)
        except NotFoundError:
            return None
        return self._remember(convert(found[0], self.name)) if found else None

    def _read_order(self, order_id, symbol) -> Any:
        return self.get_order(order_id, symbol=symbol)

    def get_quote(self, symbol) -> Quote:
        found = self._request(
            'GET', '/api/v5/market/ticker', {'instId': str(symbol)}, private=False
        )
        if not found:
            raise NotFoundError('no ticker for %s' % symbol, venue=self.name)
        row = found[0]
        return Quote(
            symbol=str(row.get('instId') or symbol),
            venue=self.name,
            bid=_opt(row.get('bidPx')),
            ask=_opt(row.get('askPx')),
            last=_opt(row.get('last')),
            raw={'ticker': row},
        )

    # ── writes ──────────────────────────────────────────────────────────────

    def _place(self, spec) -> Order:
        spec.validate()
        self.capabilities.require_order_type(spec.order_type, self.name)
        self.capabilities.require_trailing_form(spec, self.name)
        if spec.is_bracket:
            self.capabilities.require_brackets(self.name)
        algo = spec.order_type not in (OrderType.MARKET, OrderType.LIMIT)
        body = self._algo_body(spec) if algo else self._order_body(spec)
        self._persist_submission_symbol(spec, body['instId'])
        path = '/api/v5/trade/order-algo' if algo else '/api/v5/trade/order'
        try:
            data = self._request('POST', path, body=body)
        except DuplicateOrderError as exc:
            exc.key = spec.idempotency_key
            raise
        row = data[0] if data else {}
        order_id = str(row.get('algoId' if algo else 'ordId') or '')
        if not order_id:
            raise TransportError(
                'OKX accepted the order but returned no id' + _RECONCILE,
                venue=self.name,
                ambiguous=True,
            )
        self._inst_ids[order_id] = body['instId']
        if algo:
            self._algo_ids.add(order_id)
        return Order(
            id=order_id,
            venue=self.name,
            symbol=body['instId'],
            side=spec.side,
            qty=float(spec.qty),
            order_type=spec.order_type,
            status='live',
            limit_price=spec.limit_price,
            stop_price=spec.stop_price,
            client_order_id=body.get('algoClOrdId' if algo else 'clOrdId'),
            raw={'algo' if algo else 'order': row},
        )

    def _base(self, spec) -> dict:
        body: dict[str, Any] = {
            'instId': str(spec.symbol),
            'tdMode': self.td_mode,
            'side': OKX_SIDE[spec.side],
            'sz': _s(spec.qty),
        }
        if spec.reduce_only:
            body['reduceOnly'] = True
        return body

    def _client_id(self, spec) -> str | None:
        value = spec.client_order_id
        if not value:
            return None
        text = str(value)
        if not (text.isascii() and text.isalnum() and len(text) <= 32):
            raise ConfigError(
                'OKX takes a clOrdId of letters and digits only, up to 32; '
                'got %r' % text,
                venue=self.name,
            )
        return text

    def _order_body(self, spec) -> dict:
        """The body OKX's ``/trade/order`` takes for a market or limit order."""
        body = self._base(spec)
        tif = spec.time_in_force
        if spec.order_type is OrderType.MARKET:
            if tif not in (TimeInForce.DAY, TimeInForce.GTC, TimeInForce.IOC):
                raise UnsupportedError(
                    'an OKX market order has no time in force to choose',
                    venue=self.name,
                )
            body['ordType'] = 'market'
            if body['instId'].count('-') == 1:
                body['tgtCcy'] = 'base_ccy'
        else:
            if tif not in OKX_LIMIT_ORD_TYPES:
                raise UnsupportedError(
                    'OKX has no good-til-date; a limit order is limit, ioc or fok',
                    venue=self.name,
                )
            body['ordType'] = OKX_LIMIT_ORD_TYPES[tif]
            body['px'] = _s(spec.limit_price)
        client_id = self._client_id(spec)
        if client_id:
            body['clOrdId'] = client_id
        body.update(spec.extra or {})
        return body

    def _algo_body(self, spec) -> dict:
        """The body OKX's ``/trade/order-algo`` takes for a stop or a trail."""
        if spec.time_in_force not in (TimeInForce.DAY, TimeInForce.GTC):
            raise UnsupportedError(
                'an OKX algo order rests until it triggers or is cancelled; '
                'it takes no time in force',
                venue=self.name,
            )
        body = self._base(spec)
        if spec.order_type is OrderType.TRAILING_STOP:
            body['ordType'] = 'move_order_stop'
            if spec.trail_amount is not None:
                body['callbackSpread'] = _s(spec.trail_amount)
            else:
                body['callbackRatio'] = _s(float(spec.trail_percent) / 100.0)
        else:
            body['ordType'] = 'trigger'
            body['triggerPx'] = _s(spec.stop_price)
            if spec.order_type is OrderType.STOP_LIMIT:
                body['orderPx'] = _s(spec.limit_price)
            else:
                body['orderPx'] = '-1'
        client_id = self._client_id(spec)
        if client_id:
            body['algoClOrdId'] = client_id
        body.update(spec.extra or {})
        return body

    def cancel(self, order_id, symbol=None) -> Any:
        key = str(order_id)
        inst_id = self._inst_id(key, symbol)
        if key in self._algo_ids:
            self._request(
                'POST',
                '/api/v5/trade/cancel-algos',
                body=[{'instId': inst_id, 'algoId': key}],
            )
        else:
            self._request(
                'POST',
                '/api/v5/trade/cancel-order',
                body={'instId': inst_id, 'ordId': key},
            )
        return Order(id=key, venue=self.name, symbol=inst_id, status='canceled')

    def modify(self, order_id, **changes) -> Any:
        """OKX's ``amend-order``: ``newSz`` is the new total size, ``newPx`` the price.

        ``symbol`` says which instrument the order is on; it is not a change.
        """
        key = str(order_id)
        inst_id = self._inst_id(key, changes.pop('symbol', None))
        if key in self._algo_ids:
            raise UnsupportedError(
                'this venue does not amend OKX algo orders; cancel and replace',
                venue=self.name,
            )
        mapping = {'qty': 'newSz', 'limit_price': 'newPx'}
        body = {'instId': inst_id, 'ordId': key}
        for name, value in changes.items():
            if name not in mapping:
                raise ConfigError(
                    'an OKX order cannot have %r amended; it takes %s'
                    % (name, ', '.join(sorted(mapping))),
                    venue=self.name,
                )
            body[mapping[name]] = _s(value)
        self._request('POST', '/api/v5/trade/amend-order', body=body)
        return self.get_order(key, symbol=inst_id) or Order(
            id=key, venue=self.name, symbol=inst_id, status='live'
        )

    def flatten(self, symbol) -> Any:
        """Close a derivative or margin position with OKX's ``close-position``;
        sell a spot balance at market."""
        wanted = str(symbol).upper()
        for position in self.list_positions():
            if position.symbol.upper() != wanted or position.is_flat:
                continue
            item = position.raw.get('position')
            if item is None:
                from ..spec import OrderSpec

                return self._place(
                    OrderSpec(
                        position.symbol, Side.SELL, position.qty, OrderType.MARKET
                    )
                )
            body = {
                'instId': position.symbol,
                'mgnMode': str(item.get('mgnMode') or 'cross'),
            }
            pos_side = str(item.get('posSide') or 'net')
            if pos_side != 'net':
                body['posSide'] = pos_side
            data = self._request('POST', '/api/v5/trade/close-position', body=body)
            return Order(
                id='',
                venue=self.name,
                symbol=position.symbol,
                side=position.side.opposite,
                qty=abs(position.qty),
                order_type=OrderType.MARKET,
                status='live',
                raw={'close-position': data[0] if data else {}},
            )
        raise NotFoundError('no open position in %s' % symbol, venue=self.name)


def _side(value) -> Side | None:
    text = str(value or '')
    return Side(text) if text in ('buy', 'sell') else None


def _order_of(item, venue) -> Order:
    """An OKX ordinary order, read from its own fields."""
    return Order(
        id=str(item.get('ordId') or ''),
        venue=venue,
        symbol=str(item.get('instId') or ''),
        side=_side(item.get('side')),
        qty=_f(item.get('sz')),
        order_type=_ORD_TYPES.get(str(item.get('ordType') or '')),
        status=str(item.get('state') or ''),
        filled_qty=_f(item.get('accFillSz')),
        avg_fill_price=_f(item.get('avgPx')),
        limit_price=_opt(item.get('px')),
        client_order_id=item.get('clOrdId') or None,
        raw={'order': item},
    )


def _algo_order_of(item, venue) -> Order:
    """An OKX algo order. A trigger with an ``ordPx`` of -1 fires at market."""
    kind = str(item.get('ordType') or '')
    limit = stop = None
    order_type = _ORD_TYPES.get(kind)
    if kind == 'trigger':
        stop, price = _opt(item.get('triggerPx')), _opt(item.get('ordPx'))
        market = price is None or price < 0
        order_type = OrderType.STOP if market else OrderType.STOP_LIMIT
        limit = None if market else price
    elif kind in ('conditional', 'oco'):
        stop, price = _opt(item.get('slTriggerPx')), _opt(item.get('slOrdPx'))
        if stop is not None:
            market = price is None or price < 0
            order_type = OrderType.STOP if market else OrderType.STOP_LIMIT
            limit = None if market else price
    return Order(
        id=str(item.get('algoId') or ''),
        venue=venue,
        symbol=str(item.get('instId') or ''),
        side=_side(item.get('side')),
        qty=_f(item.get('sz')),
        order_type=order_type,
        status=str(item.get('state') or ''),
        limit_price=limit,
        stop_price=stop,
        client_order_id=item.get('algoClOrdId') or None,
        raw={'algo': item},
    )

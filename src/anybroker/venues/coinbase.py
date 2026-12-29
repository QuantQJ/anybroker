"""Coinbase Advanced Trade -- spot and US futures -- through ``coinbase-advanced-py``.

This venue speaks Coinbase's own API, not a generic crypto dialect. An order
is a ``product_id``, a ``side`` of ``BUY`` or ``SELL`` and one
``order_configuration`` whose key names the type and the time in force
together: ``market_market_ioc``, ``limit_limit_gtc``, ``limit_limit_gtd``,
``limit_limit_fok``, ``sor_limit_ioc``, ``stop_limit_stop_limit_gtc`` and
``stop_limit_stop_limit_gtd``. Sizes and prices travel as strings. Those names
were read from the installed SDK's ``OrderConfiguration`` type, and the test
that asserts the whole set fails if Coinbase adds or removes one.

What follows from Coinbase's own rules, and is refused here rather than
substituted:

**There is no stop-market and no trailing stop.** A stop is a stop-limit with
a ``stop_direction`` -- ``STOP_DIRECTION_STOP_UP`` for a buy stop above the
market, ``STOP_DIRECTION_STOP_DOWN`` for a sell stop below it.

**There is no day order.** ``TimeInForce.DAY`` -- this library's default --
takes Coinbase's own default for the type: immediate for a market order,
good-til-cancelled for a limit or a stop-limit.

**There is no paper environment.** Coinbase's sandbox serves canned responses
and holds no account, so ``Env.PAPER`` raises.

**``client_order_id`` is enforced by Coinbase.** A repeat returns the order
that already exists instead of creating a second, which backs up the check in
``Venue.place``.

**An order lands in the portfolio the key belongs to.** Coinbase takes no
portfolio on an order from a CDP key, so the account and positions are read from
that same portfolio. ``portfolio_uuid`` can name another one to read, and then
nothing is sent: the order would land somewhere other than the account you see.

A spot holding is a balance, so a spot position is the balance of the base
currency, named as the product against ``quote_currency``. A futures position
is whole contracts on a product such as ``BIT-27NOV26-CDE``, read from the
futures (FCM) endpoints and closed with Coinbase's own close-position call.
"""

from __future__ import annotations

import uuid
from typing import Any

from .._files import shared_mode
from ..enums import OrderType, Side, TimeInForce
from ..errors import (
    INSTALL_HINT,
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

__all__ = [
    'CoinbaseVenue',
    'COINBASE_ORDER_CONFIGURATIONS',
    'COINBASE_SIDE',
    'STOP_UP',
    'STOP_DOWN',
]

#: Every key Coinbase accepts in ``order_configuration``, and the neutral
#: order type it carries. ``trigger_bracket_*`` is an exit pair for an open
#: position, which this library has no single order type for.
COINBASE_ORDER_CONFIGURATIONS = {
    'market_market_ioc': OrderType.MARKET,
    'sor_limit_ioc': OrderType.LIMIT,
    'limit_limit_gtc': OrderType.LIMIT,
    'limit_limit_gtd': OrderType.LIMIT,
    'limit_limit_fok': OrderType.LIMIT,
    'stop_limit_stop_limit_gtc': OrderType.STOP_LIMIT,
    'stop_limit_stop_limit_gtd': OrderType.STOP_LIMIT,
    'trigger_bracket_gtc': None,
    'trigger_bracket_gtd': None,
}

COINBASE_SIDE = {Side.BUY: 'BUY', Side.SELL: 'SELL'}

STOP_UP = 'STOP_DIRECTION_STOP_UP'
STOP_DOWN = 'STOP_DIRECTION_STOP_DOWN'

#: Which configuration a limit order takes for each time in force. DAY has no
#: Coinbase equivalent and takes the default, good-til-cancelled.
_LIMIT_CONFIG = {
    TimeInForce.DAY: 'limit_limit_gtc',
    TimeInForce.GTC: 'limit_limit_gtc',
    TimeInForce.GTD: 'limit_limit_gtd',
    TimeInForce.IOC: 'sor_limit_ioc',
    TimeInForce.FOK: 'limit_limit_fok',
}

_STOP_LIMIT_CONFIG = {
    TimeInForce.DAY: 'stop_limit_stop_limit_gtc',
    TimeInForce.GTC: 'stop_limit_stop_limit_gtc',
    TimeInForce.GTD: 'stop_limit_stop_limit_gtd',
}


class CoinbaseVenue(Venue):
    """Coinbase Advanced Trade: spot products and US futures.

        venue = CoinbaseVenue(Env.LIVE, credential_path='/secure/cdp_api_key.json')
        venue.limit('BTC-USD', Side.BUY, 0.01, 61250.00)
        venue.market('BIT-27NOV26-CDE', Side.SELL, 1)

    The credential is the CDP key Coinbase issues: a ``name`` of the form
    ``organizations/<org>/apiKeys/<key>`` and a ``privateKey`` in PEM. Pass
    the JSON file Coinbase gave you as ``credential_path``, pass the two
    values, or set ``COINBASE_API_KEY`` and ``COINBASE_API_SECRET``.
    """

    name = 'coinbase'
    capabilities = Capabilities(
        order_types=frozenset(
            {OrderType.MARKET, OrderType.LIMIT, OrderType.STOP_LIMIT}
        ),
        trailing_forms=frozenset(),
        supports_paper=False,
        supports_brackets=False,
        supports_modify=True,
        supports_reduce_only=False,
        supports_quotes=True,
        notes=(
            'no stop-market, no trailing stop, no day order and no paper '
            'account. Only a good-til-cancelled limit order can be edited. '
            'client_order_id is enforced by Coinbase itself.'
        ),
    )

    KEY_VAR = 'COINBASE_API_KEY'
    SECRET_VAR = 'COINBASE_API_SECRET'

    def __init__(
        self,
        env,
        *,
        api_key=None,
        api_secret=None,
        credential_path=None,
        portfolio_uuid=None,
        quote_currency='USD',
        client=None,
    ) -> None:
        super().__init__(env)
        self._client = client
        self._api_key = api_key
        self._api_secret = api_secret
        self._credential_path = credential_path
        self._named_portfolio = str(portfolio_uuid) if portfolio_uuid else ''
        self._portfolio_uuid = self._named_portfolio
        self._key_portfolio_uuid: str | None = None
        self.quote_currency = str(quote_currency).upper()

    # ── lifecycle ───────────────────────────────────────────────────────────

    def connect(self) -> Venue:
        """Build the client and read the portfolio, so bad keys fail here."""
        self._portfolio()
        return self

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                from coinbase.rest import RESTClient
            except ImportError as exc:
                raise ConfigError(
                    'coinbase-advanced-py is not installed; '
                    + INSTALL_HINT % 'coinbase',
                    venue=self.name,
                ) from exc
            key, secret = self._resolve_keys()
            self._client = RESTClient(api_key=key, api_secret=secret)
        return self._client

    def _resolve_keys(self) -> tuple:
        """Keys from the constructor, a named file, or the environment.

        No default path: nothing opens a credential file the caller did not
        name.
        """
        if self._api_key and self._api_secret:
            return self._api_key, self._api_secret
        if self._credential_path:
            import json
            import pathlib

            path = pathlib.Path(self._credential_path).expanduser()
            if not path.exists():
                raise ConfigError('no credential file at %s' % path, venue=self.name)
            mode = shared_mode(path)
            if mode is not None:
                raise ConfigError(
                    '%s is readable by others (mode %o); run: chmod 600 %s'
                    % (path, mode, path),
                    venue=self.name,
                )
            try:
                data = json.loads(path.read_text())
            except ValueError as exc:
                raise ConfigError(
                    '%s is not valid JSON: %s' % (path, exc), venue=self.name
                ) from exc
            key = data.get('name') or data.get(self.KEY_VAR)
            secret = data.get('privateKey') or data.get(self.SECRET_VAR)
            if not (key and secret):
                raise ConfigError(
                    '%s has no name / privateKey; it should be the CDP API key '
                    'file Coinbase issued' % path,
                    venue=self.name,
                )
            return key, secret
        import os

        key = os.environ.get(self.KEY_VAR)
        secret = os.environ.get(self.SECRET_VAR)
        if key and secret:
            return key, secret.replace('\\n', '\n')
        raise ConfigError(
            'no Coinbase key was given. Use one of:\n'
            '  CoinbaseVenue(env, credential_path="/your/cdp_api_key.json")\n'
            '  CoinbaseVenue(env, api_key=..., api_secret=...)\n'
            '  %s and %s in the environment' % (self.KEY_VAR, self.SECRET_VAR),
            venue=self.name,
        )

    # ── reads ───────────────────────────────────────────────────────────────

    def _key_portfolio(self) -> str:
        """The portfolio this key trades, or '' when Coinbase does not say."""
        if self._key_portfolio_uuid is None:
            try:
                response = self._guard(self.client.get_api_key_permissions)
            except TransportError as exc:
                exc.ambiguous = False  # a read, even on the way to an order
                raise
            self._key_portfolio_uuid = str(_d(response).get('portfolio_uuid') or '')
        return self._key_portfolio_uuid

    def _require_key_portfolio(self) -> None:
        """Refuse to trade when the order would land outside what is read."""
        named = self._named_portfolio
        if named and named != self._key_portfolio():
            raise ConfigError(
                '%s, and Coinbase puts an order in the portfolio its key '
                'belongs to. Nothing was sent; use a key made for the '
                'portfolio_uuid you named, or leave it out.'
                % (
                    'this key belongs to another portfolio'
                    if self._key_portfolio()
                    else 'Coinbase did not say which portfolio this key belongs to'
                ),
                venue=self.name,
            )

    def _portfolio(self) -> str:
        """The portfolio this venue reads: the one named, else the key's own.

        Coinbase's DEFAULT is the fallback when it names none for the key.
        """
        if self._portfolio_uuid:
            return self._portfolio_uuid
        if self._key_portfolio():
            self._portfolio_uuid = self._key_portfolio()
            return self._portfolio_uuid
        portfolios = _d(self._guard(self.client.get_portfolios)).get('portfolios') or []
        chosen = None
        for item in portfolios:
            if _d(item).get('type') == 'DEFAULT':
                chosen = _d(item).get('uuid')
                break
        if chosen is None and portfolios:
            chosen = _d(portfolios[0]).get('uuid')
        if not chosen:
            raise NotFoundError('Coinbase returned no portfolio', venue=self.name)
        self._portfolio_uuid = str(chosen)
        return self._portfolio_uuid

    def _breakdown(self) -> dict:
        response = self._guard(
            self.client.get_portfolio_breakdown, portfolio_uuid=self._portfolio()
        )
        return _d(_d(response).get('breakdown'))

    def get_account(self) -> Account:
        breakdown = self._breakdown()
        balances = _d(breakdown.get('portfolio_balances'))
        total = _d(balances.get('total_balance'))
        cash = _d(balances.get('total_cash_equivalent_balance'))
        futures_pnl = _d(balances.get('futures_unrealized_pnl'))
        return Account(
            id=self._portfolio(),
            venue=self.name,
            cash=_f(cash.get('value')),
            equity=_f(total.get('value')),
            open_pnl=_f(futures_pnl.get('value')),
            currency=str(total.get('currency') or self.quote_currency),
            raw={'breakdown': breakdown},
        )

    def list_positions(self) -> list[Position]:
        """Spot balances that are not cash, then open futures contracts."""
        out = []
        for raw in self._breakdown().get('spot_positions') or []:
            item = _d(raw)
            if item.get('is_cash'):
                continue
            qty = _f(item.get('total_balance_crypto'))
            if not qty:
                continue
            asset = str(item.get('asset') or '').upper()
            out.append(
                Position(
                    symbol='%s-%s' % (asset, self.quote_currency),
                    venue=self.name,
                    qty=qty,
                    avg_price=_f(_d(item.get('average_entry_price')).get('value')),
                    open_pnl=_f(item.get('unrealized_pnl')),
                    raw={'spot_position': item},
                )
            )
        out.extend(self._futures_positions())
        return out

    def _futures_positions(self) -> list[Position]:
        try:
            response = self._guard(self.client.list_futures_positions)
        except (AuthError, NotFoundError, RejectedError):
            # A key or an account without futures answers the futures
            # endpoints with a client error; that account has no contracts.
            return []
        out = []
        for raw in _d(response).get('positions') or []:
            item = _d(raw)
            contracts = _f(item.get('number_of_contracts'))
            if not contracts:
                continue
            if str(item.get('side') or '').upper() == 'SHORT':
                contracts = -contracts
            out.append(
                Position(
                    symbol=str(item.get('product_id') or ''),
                    venue=self.name,
                    qty=contracts,
                    avg_price=_f(item.get('avg_entry_price')),
                    open_pnl=_f(item.get('unrealized_pnl')),
                    raw={'futures_position': item},
                )
            )
        return out

    def list_orders(self) -> list[Order]:
        """Orders Coinbase reports as ``OPEN``, following its cursor to the end."""
        out: list[Order] = []
        cursor = None
        while True:
            kw: dict[str, Any] = {'order_status': ['OPEN']}
            if cursor:
                kw['cursor'] = cursor
            page = _d(self._guard(self.client.list_orders, **kw))
            out.extend(_order_of(o, self.name) for o in page.get('orders') or [])
            cursor = page.get('cursor')
            if not page.get('has_next') or not cursor:
                return out

    def get_order(self, order_id) -> Any:
        try:
            response = self._guard(self.client.get_order, str(order_id))
        except NotFoundError:
            return None
        order = _d(response).get('order')
        return _order_of(order, self.name) if order else None

    def get_quote(self, symbol) -> Quote:
        response = self._guard(self.client.get_best_bid_ask, product_ids=[str(symbol)])
        books = _d(response).get('pricebooks') or []
        if not books:
            raise NotFoundError('no price book for %s' % symbol, venue=self.name)
        book = _d(books[0])
        bids = book.get('bids') or []
        asks = book.get('asks') or []
        return Quote(
            symbol=str(book.get('product_id') or symbol),
            venue=self.name,
            bid=_opt(_d(bids[0]).get('price')) if bids else None,
            ask=_opt(_d(asks[0]).get('price')) if asks else None,
            raw={'pricebook': book},
        )

    # ── writes ──────────────────────────────────────────────────────────────

    def _place(self, spec) -> Order:
        spec.validate()
        self.capabilities.require_order_type(spec.order_type, self.name)
        if spec.is_bracket:
            self.capabilities.require_brackets(self.name)
        if spec.reduce_only:
            raise UnsupportedError(
                'Coinbase has no reduce-only flag; use flatten(), which sizes '
                'the close from the open position.',
                venue=self.name,
            )
        product_id = str(spec.symbol).upper()
        configuration = self._order_configuration(spec)
        client_order_id = str(spec.client_order_id or uuid.uuid4())
        self._require_key_portfolio()
        self._persist_submission_symbol(spec, product_id)
        response = _d(
            self._guard(
                self.client.create_order,
                client_order_id=client_order_id,
                product_id=product_id,
                side=COINBASE_SIDE[spec.side],
                order_configuration=configuration,
            )
        )
        if not response.get('success'):
            raise self._refusal(response)
        accepted = _d(response.get('success_response'))
        key = next(iter(configuration))
        body = configuration[key]
        return Order(
            id=str(accepted.get('order_id') or response.get('order_id') or ''),
            venue=self.name,
            symbol=str(accepted.get('product_id') or product_id),
            side=spec.side,
            qty=_f(body.get('base_size')),
            order_type=spec.order_type,
            status='PENDING',
            limit_price=_opt(body.get('limit_price')),
            stop_price=_opt(body.get('stop_price')),
            client_order_id=str(accepted.get('client_order_id') or client_order_id),
            raw={'response': response},
            quote_qty=_opt(body.get('quote_size')),
        )

    def _order_configuration(self, spec) -> dict:
        """The single ``order_configuration`` entry Coinbase takes for this spec."""
        size = _s(spec.qty)
        kind = spec.order_type
        tif = spec.time_in_force
        extra = dict(spec.extra or {})
        if kind is OrderType.MARKET:
            if tif not in (TimeInForce.DAY, TimeInForce.IOC):
                raise UnsupportedError(
                    'a Coinbase market order is immediate-or-cancel '
                    '(market_market_ioc); it takes no other time in force',
                    venue=self.name,
                )
            # quote_size is Coinbase's own way to buy by amount spent; it
            # replaces base_size and never accompanies it.
            body = (
                {'quote_size': str(extra.pop('quote_size'))}
                if 'quote_size' in extra
                else {'base_size': size}
            )
            body.update(extra)
            return {'market_market_ioc': body}
        if kind is OrderType.LIMIT:
            name = _LIMIT_CONFIG[tif]
            body = {'base_size': size, 'limit_price': _s(spec.limit_price)}
            if name == 'limit_limit_gtd':
                body['end_time'] = str(spec.good_til)
            body.update(extra)
            return {name: body}
        if tif not in _STOP_LIMIT_CONFIG:
            raise UnsupportedError(
                'a Coinbase stop-limit is good-til-cancelled or good-til-date '
                '(stop_limit_stop_limit_gtc / _gtd)',
                venue=self.name,
            )
        name = _STOP_LIMIT_CONFIG[tif]
        body = {
            'base_size': size,
            'limit_price': _s(spec.limit_price),
            'stop_price': _s(spec.stop_price),
            # A buy stop rests above the market and fires as price rises; a
            # sell stop rests below and fires as it falls.
            'stop_direction': STOP_UP if spec.side is Side.BUY else STOP_DOWN,
        }
        if name == 'stop_limit_stop_limit_gtd':
            body['end_time'] = str(spec.good_til)
        body.update(extra)
        return {name: body}

    def cancel(self, order_id) -> Any:
        response = _d(self._guard(self.client.cancel_orders, order_ids=[str(order_id)]))
        results = response.get('results') or []
        result = _d(results[0]) if results else {}
        if not result.get('success'):
            reason = str(result.get('failure_reason') or 'no result returned')
            if 'UNKNOWN_CANCEL_ORDER' in reason:
                raise NotFoundError(
                    'Coinbase has no order %s to cancel' % order_id, venue=self.name
                )
            raise RejectedError(
                'Coinbase did not cancel %s: %s' % (order_id, reason), venue=self.name
            )
        return Order(id=str(order_id), venue=self.name, status='CANCEL_QUEUED')

    def modify(self, order_id, **changes) -> Any:
        """Edit a resting order's size or price -- Coinbase's ``edit_order``.

        Coinbase edits good-til-cancelled limit orders only, and only these
        two fields; anything else is a cancel and a new order.
        """
        mapping = {'qty': 'size', 'limit_price': 'price'}
        kw = {}
        for key, value in changes.items():
            if key not in mapping:
                raise ConfigError(
                    'a Coinbase order cannot have %r edited; it takes %s'
                    % (key, ', '.join(sorted(mapping))),
                    venue=self.name,
                )
            kw[mapping[key]] = _s(value)
        response = _d(self._guard(self.client.edit_order, str(order_id), **kw))
        if not response.get('success'):
            errors = response.get('errors') or []
            reasons = [
                str(
                    _d(e).get('edit_failure_reason')
                    or _d(e).get('preview_failure_reason')
                    or e
                )
                for e in errors
            ]
            raise RejectedError(
                'Coinbase did not edit %s: %s'
                % (order_id, ', '.join(reasons) or 'no reason given'),
                venue=self.name,
            )
        return self.get_order(order_id) or Order(
            id=str(order_id), venue=self.name, status='OPEN'
        )

    def flatten(self, symbol) -> Any:
        """Close one product at market.

        A futures product is closed with Coinbase's own close-position call,
        which sizes the order from the open contracts. A spot product is a
        market sell of the whole balance of its base currency.
        """
        product_id = str(symbol).upper()
        position = self.get_position(product_id)
        if position is None or position.is_flat:
            raise NotFoundError('no open position in %s' % product_id, venue=self.name)
        if 'futures_position' in position.raw:
            self._require_key_portfolio()
            client_order_id = str(uuid.uuid4())
            response = _d(
                self._guard(
                    self.client.close_position,
                    client_order_id=client_order_id,
                    product_id=product_id,
                )
            )
            if not response.get('success'):
                raise self._refusal(response)
            accepted = _d(response.get('success_response'))
            return Order(
                id=str(accepted.get('order_id') or ''),
                venue=self.name,
                symbol=product_id,
                side=position.side.opposite,
                qty=abs(position.qty),
                order_type=OrderType.MARKET,
                status='PENDING',
                client_order_id=str(accepted.get('client_order_id') or client_order_id),
                raw={'response': response},
            )
        from ..spec import OrderSpec

        return self._place(
            OrderSpec(product_id, Side.SELL, abs(position.qty), OrderType.MARKET)
        )

    # ── errors ──────────────────────────────────────────────────────────────

    def _refusal(self, response) -> BrokerError:
        """Coinbase answered 200 with ``success: false`` and said why."""
        error = _d(response.get('error_response'))
        code = str(
            error.get('error')
            or error.get('preview_failure_reason')
            or _d(response.get('failure_reason')).get('error')
            or response.get('failure_reason')
            or 'UNKNOWN_FAILURE_REASON'
        )
        message = str(error.get('message') or error.get('error_details') or '')
        return RejectedError(
            'Coinbase refused the order: %s%s'
            % (code, ' -- ' + message if message else ''),
            venue=self.name,
            detail=error or response,
        )

    def _guard(self, fn, *args, **kw) -> Any:
        try:
            return fn(*args, **kw)
        except BrokerError:
            raise
        except Exception as exc:
            raise self._translate(exc) from exc

    def _translate(self, exc) -> BrokerError:
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None)
        detail = str(exc)
        if status in (401, 403):
            return AuthError(
                'Coinbase rejected the credentials or the key lacks the scope',
                venue=self.name,
                detail=detail,
            )
        if status == 404:
            return NotFoundError(detail, venue=self.name)
        if status == 429:
            return ThrottledError(
                'Coinbase rate limited the request', venue=self.name, detail=detail
            )
        if status is not None and 400 <= status < 500:
            return RejectedError(
                'Coinbase refused the request: %s' % detail, venue=self.name
            )
        if status is not None and status >= 500:
            return TransportError(
                'Coinbase server error (%s): %s -- if this was a write, the '
                'order may or may not have been accepted. Read order state '
                'before sending anything else.' % (status, detail),
                venue=self.name,
                ambiguous=True,
            )
        if type(exc).__name__ == 'AuthenticationError':
            return AuthError(
                'Coinbase could not sign the request with this key',
                venue=self.name,
                detail=detail,
            )
        return TransportError(
            '%s: %s -- this may or may not have been accepted. Read order '
            'state before sending anything else.' % (type(exc).__name__, detail),
            venue=self.name,
            ambiguous=True,
        )


def _order_of(raw, venue) -> Order:
    """A Coinbase order, read from its own fields."""
    item = _d(raw)
    configuration = _d(item.get('order_configuration'))
    name, body = '', {}
    for key in COINBASE_ORDER_CONFIGURATIONS:
        if configuration.get(key):
            name, body = key, _d(configuration[key])
            break
    side = str(item.get('side') or '').upper()
    filled = _f(item.get('filled_size'))
    quote_qty = _opt(body.get('quote_size'))
    return Order(
        id=str(item.get('order_id') or ''),
        venue=venue,
        symbol=str(item.get('product_id') or ''),
        side={'BUY': Side.BUY, 'SELL': Side.SELL}.get(side),
        # Sized by amount spent: the only base size there is is what filled.
        qty=_f(body.get('base_size')) if quote_qty is None else filled,
        order_type=COINBASE_ORDER_CONFIGURATIONS.get(name),
        status=str(item.get('status') or ''),
        filled_qty=filled,
        avg_fill_price=_f(item.get('average_filled_price')),
        limit_price=_opt(body.get('limit_price')),
        stop_price=_opt(body.get('stop_price') or body.get('stop_trigger_price')),
        client_order_id=item.get('client_order_id') or None,
        raw={'order': item},
        quote_qty=quote_qty,
    )


def _d(value) -> dict:
    """An SDK response object, or a plain dict, as a dict."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    to_dict = getattr(value, 'to_dict', None)
    if callable(to_dict):
        return to_dict()
    return dict(getattr(value, '__dict__', {}) or {})


def _s(value) -> str:
    """A number as Coinbase wants it: a plain decimal string, no exponent."""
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

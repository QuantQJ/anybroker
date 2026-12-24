"""Run one order lifecycle on a paper account and say what happened.

    anybroker check alpaca
    anybroker check alpaca --symbol AAPL --price 150 --confirm-paper
    anybroker check alpaca --symbol AAPL --price 150 --amend-price 151 --confirm-paper

The first form only reads: account, positions, working orders. With a symbol
it reads a quote as well. With ``--confirm-paper`` it places one limit order
at the price you give, reads it back, changes its price if you gave a second
one, cancels it and confirms it is gone.

Some venues have no quote call. There the check cannot tell a resting price
from a filling one, so it places only when you add ``--unquoted``, which is
you saying you looked at the market yourself.

Only the paper environment is ever opened. There is no flag for live, and a
venue with no paper environment is refused. The symbol, the price and the
quantity are yours: nothing here picks them for you. A limit, first or second,
that the quote says would fill at once is refused before anything is sent,
because the point is an order that rests.

The report names no account and prints no broker response body, so it can be
pasted into an issue as it is.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .enums import Env, OrderType, Side
from .errors import BrokerError, UnsupportedError
from .registry import open_venue
from .spec import OrderSpec

__all__ = ['Step', 'Report', 'run_check', 'main']

PASS, FAIL, SKIP = 'pass', 'fail', 'skip'


@dataclass
class Step:
    name: str
    result: str
    detail: str = ''


@dataclass
class Report:
    venue: str
    version: str
    started: str
    symbol: str | None = None
    steps: list[Step] = field(default_factory=list)
    #: An order this run placed and could not confirm gone.
    left_working: str | None = None

    @property
    def ok(self) -> bool:
        return self.left_working is None and not any(
            s.result == FAIL for s in self.steps
        )

    def add(self, name, result, detail='') -> Step:
        step = Step(name, result, detail)
        self.steps.append(step)
        return step

    def as_dict(self) -> dict:
        out = asdict(self)
        out['env'] = Env.PAPER.value
        out['ok'] = self.ok
        return out

    def as_text(self) -> str:
        width = max([len(s.name) for s in self.steps] + [4])
        lines = [
            'anybroker %s  check %s  PAPER  %s'
            % (self.version, self.venue, self.started),
            '',
        ]
        for s in self.steps:
            line = '  %-*s  %-4s' % (width, s.name, s.result.upper())
            lines.append(line + ('  ' + s.detail if s.detail else ''))
        lines.append('')
        if self.left_working:
            lines.append(
                'ORDER %s MAY STILL BE WORKING on the paper account. '
                'Look at the broker and cancel it there.' % self.left_working
            )
        lines.append('result: %s' % ('ok' if self.ok else 'NOT OK'))
        return '\n'.join(lines)


def _why(exc) -> str:
    """The kind of failure, without the broker's own words."""
    kind = type(exc).__name__
    if getattr(exc, 'ambiguous', False):
        return kind + ' (outcome unknown)'
    return kind


def _same(a, b) -> bool:
    return a is not None and b is not None and math.isclose(float(a), float(b))


def _settled(venue, order_id, wait, pause):
    """Read the order until it is finished or the wait runs out.

    An order the venue does not show is read again: it may be late, and a
    missing order says nothing about whether it was cancelled or filled.
    """
    deadline = time.monotonic() + wait
    while True:
        order = venue.get_order(order_id)
        if order is not None and order.is_done:
            return order
        if time.monotonic() >= deadline:
            return order
        time.sleep(pause)


def _held(positions) -> list:
    return sorted((p.symbol, float(p.qty)) for p in positions if not p.is_flat)


def run_check(
    venue,
    *,
    symbol=None,
    price=None,
    qty=1,
    side=Side.BUY,
    amend_price=None,
    place=False,
    unquoted=False,
    wait=10.0,
    pause=0.5,
    version='',
) -> Report:
    """Run the lifecycle against an already opened paper venue.

    ``venue`` must have been opened for paper; anything else is refused
    before a single call is made.
    """
    if Env(venue.env) is not Env.PAPER:
        raise ValueError('the check runs on a paper venue only')
    side = Side(side)
    report = Report(
        venue=venue.name,
        version=version,
        started=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%MZ'),
        symbol=symbol,
    )

    def attempt(name, call, describe=lambda _value: ''):
        try:
            value = call()
        except BrokerError as exc:
            report.add(name, FAIL, _why(exc))
            return None, False
        report.add(name, PASS, describe(value))
        return value, True

    _, connected = attempt('connect', venue.connect)
    if not connected:
        return report
    _, account_ok = attempt('account', venue.get_account, lambda _account: 'answered')
    before, positions_ok = attempt(
        'positions', venue.list_positions, lambda p: '%d open' % len(p)
    )
    attempt('working orders', venue.working_orders, lambda o: '%d working' % len(o))

    quote = None
    quotes = True
    if symbol:
        try:
            quote = venue.get_quote(symbol)
            report.add('quote', PASS, 'bid %s ask %s' % (quote.bid, quote.ask))
        except UnsupportedError:
            quotes = False
            report.add('quote', SKIP, 'this venue has no quote call')
        except BrokerError as exc:
            report.add('quote', FAIL, _why(exc))
    else:
        report.add('quote', SKIP, 'no --symbol given')

    order_steps = ('place', 'read back', 'amend', 'cancel', 'confirm cancelled')

    def skip_orders(reason):
        for name in order_steps:
            report.add(name, SKIP, reason)
        return report

    if not place:
        return skip_orders('reads only; pass --confirm-paper to place an order')
    if not symbol or price is None:
        return skip_orders('placing needs --symbol and --price')
    if not account_ok:
        return skip_orders('the account did not answer')
    touch = None if quote is None else (quote.ask if side is Side.BUY else quote.bid)
    if not quotes and not unquoted:
        return skip_orders(
            'no quote call here; add --unquoted once you have checked the price rests'
        )
    if quotes and not touch:
        return skip_orders(
            'no quote, so a resting price cannot be told from a filling one'
        )
    for what, limit in (('limit', price), ('amend', amend_price)):
        if (
            touch
            and limit is not None
            and (limit >= touch if side is Side.BUY else limit <= touch)
        ):
            return skip_orders(
                'a %s %s at %s would fill against the quoted %s'
                % (side.value, what, limit, touch)
            )

    # Letters and digits only: OKX takes nothing else in a client order id.
    key = 'check' + uuid.uuid4().hex[:12]
    spec = OrderSpec(
        symbol, side, qty, OrderType.LIMIT, limit_price=price, client_order_id=key
    )
    try:
        order = venue.place(spec)
    except BrokerError as exc:
        report.add('place', FAIL, _why(exc))
        if getattr(exc, 'ambiguous', False):
            report.left_working = 'with client id ' + key
        for name in order_steps[1:]:
            report.add(name, SKIP, 'no order to work with')
        return report
    order_id = order.id
    report.add('place', PASS, 'limit %s %s %s at %s' % (side.value, qty, symbol, price))
    report.left_working = str(order_id)

    def read_back():
        seen = venue.get_order(order_id)
        if seen is None:
            return FAIL, 'the venue does not show the order'
        if not seen.is_working:
            return FAIL, 'status %s' % (seen.status or 'unknown')
        if not _same(seen.limit_price, price):
            return FAIL, 'limit reads %s, sent %s' % (seen.limit_price, price)
        return PASS, 'working'

    try:
        report.add('read back', *read_back())
    except BrokerError as exc:
        report.add('read back', FAIL, _why(exc))

    if amend_price is None:
        report.add('amend', SKIP, 'no --amend-price given')
    else:
        try:
            changed = venue.modify(order_id, limit_price=amend_price)
            # Some venues replace the order and answer with a new id.
            new_id = getattr(changed, 'id', None)
            if new_id:
                order_id = new_id
                report.left_working = str(order_id)
            seen = venue.get_order(order_id)
            if seen is not None and _same(seen.limit_price, amend_price):
                report.add('amend', PASS, 'limit now %s' % amend_price)
            else:
                report.add(
                    'amend',
                    FAIL,
                    'limit reads %s after the change'
                    % (None if seen is None else seen.limit_price),
                )
        except BrokerError as exc:
            report.add('amend', FAIL, _why(exc))

    try:
        venue.cancel(order_id)
        report.add('cancel', PASS, 'requested')
    except BrokerError as exc:
        report.add('cancel', FAIL, _why(exc))
        report.add('confirm cancelled', SKIP, 'the cancel did not go through')
        return report

    try:
        final = _settled(venue, order_id, wait, pause)
    except BrokerError as exc:
        report.add('confirm cancelled', FAIL, _why(exc))
        return report
    if final is None:
        # Some venues stop showing an order once it is finished, cancelled or
        # filled alike, so the positions have to say which it was.
        report.left_working = None
        if not positions_ok:
            report.add(
                'confirm cancelled',
                FAIL,
                'no longer shown, and with no positions to compare it may have filled',
            )
            return report
        try:
            after = venue.list_positions()
        except BrokerError as exc:
            report.add('confirm cancelled', FAIL, _why(exc))
            return report
        if _held(after) != _held(before):
            report.add(
                'confirm cancelled',
                FAIL,
                'no longer shown, and positions changed, so it may have filled',
            )
        else:
            report.add(
                'confirm cancelled', PASS, 'no longer shown, positions unchanged'
            )
        return report
    if not final.is_done:
        report.add(
            'confirm cancelled',
            FAIL,
            'still %s after %s s' % (final.status or 'unknown', wait),
        )
        return report
    report.left_working = None
    filled = float(final.filled_qty or 0.0)
    # A venue can say an order filled without saying how much: Tradovate does.
    if filled or final.status.lower() in ('filled', 'closed'):
        report.add(
            'confirm cancelled', FAIL, 'gone, but %s filled first' % (filled or 'it')
        )
    else:
        report.add('confirm cancelled', PASS, 'no longer working, nothing filled')
    return report


def _positive(value) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('must be finite and positive')
    return number


def _option(text):
    key, sep, value = text.partition('=')
    if not sep or not key:
        raise argparse.ArgumentTypeError('write it as name=value')
    return key, int(value) if value.lstrip('-').isdigit() else value


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog='anybroker', description='Tools for checking an anybroker setup.'
    )
    commands = cli.add_subparsers(dest='command', required=True)
    check = commands.add_parser(
        'check',
        help='run one order lifecycle on a paper account',
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    check.add_argument('venue', help='a venue name, as open_venue takes it')
    check.add_argument('--symbol', help='the symbol to quote and trade')
    check.add_argument('--price', type=_positive, help='limit price for the order')
    check.add_argument(
        '--qty', type=_positive, default=1, help='order size (default 1)'
    )
    check.add_argument('--side', choices=('buy', 'sell'), default='buy')
    check.add_argument('--amend-price', type=_positive, help='change the limit to this')
    check.add_argument(
        '--confirm-paper',
        action='store_true',
        help='place, change and cancel one paper order; without it only reads run',
    )
    check.add_argument(
        '--unquoted',
        action='store_true',
        help='place even though the venue has no quote call to check the price against',
    )
    check.add_argument(
        '--wait',
        type=_positive,
        default=10.0,
        help='seconds to wait for the cancel to show (default 10)',
    )
    check.add_argument(
        '--opt',
        action='append',
        type=_option,
        default=[],
        metavar='NAME=VALUE',
        help='passed to the venue, e.g. --opt client_id=7 or --opt account_id=VA000000',
    )
    check.add_argument('--json', action='store_true', help='print the report as JSON')
    return cli


def main(argv=None) -> int:
    from . import __version__

    args = parser().parse_args(argv)
    try:
        venue = open_venue(args.venue, Env.PAPER, **dict(args.opt))
    except (BrokerError, TypeError) as exc:
        print('cannot open %s for paper: %s' % (args.venue, exc), file=sys.stderr)
        return 2
    try:
        report = run_check(
            venue,
            symbol=args.symbol,
            price=args.price,
            qty=args.qty,
            side=args.side,
            amend_price=args.amend_price,
            place=args.confirm_paper,
            unquoted=args.unquoted,
            wait=args.wait,
            version=__version__,
        )
    finally:
        try:
            venue.close()
        except BrokerError:
            pass
    print(json.dumps(report.as_dict(), indent=2) if args.json else report.as_text())
    return 0 if report.ok else 1

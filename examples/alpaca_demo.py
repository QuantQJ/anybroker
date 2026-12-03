"""Read an Alpaca paper account or deliberately submit/cancel one paper order."""

import argparse
import json
import math
import sys

from anybroker import (
    BrokerError,
    ConfigError,
    Env,
    OrderSpec,
    OrderType,
    Side,
    open_venue,
)


class DemoRefusal(ConfigError):
    """Safe, locally authored explanation; never a broker response body."""


def positive_price(value):
    price = float(value)
    if not math.isfinite(price) or price <= 0:
        raise argparse.ArgumentTypeError('price must be finite and positive')
    return price


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest='command', required=True)
    for name in ('account', 'submit', 'status', 'cancel'):
        command = commands.add_parser(name)
        command.add_argument(
            '--account', required=True, help='paper account number shown by Alpaca'
        )
        if name in ('submit', 'cancel'):
            command.add_argument('--confirm-paper', required=True, action='store_true')
        if name in ('status', 'cancel'):
            command.add_argument('--order-id', required=True)
        if name == 'submit':
            command.add_argument('--symbol', required=True)
            command.add_argument('--price', required=True, type=positive_price)
            command.add_argument('--request-id', required=True)
            command.add_argument(
                '--state-path',
                required=True,
                help='reuse this local SQLite file across restarts',
            )
    return cli


def connect(_args):
    return open_venue('alpaca', Env.PAPER)


def run(args):
    with connect(args) as broker:
        account = broker.get_account()
        if str(account.id) != args.account:
            raise DemoRefusal('connected paper account does not match --account')
        if args.command == 'account':
            return {
                'account': account.id,
                'positions': len(broker.list_positions()),
                'working_orders': len(broker.working_orders()),
            }
        if args.command in ('status', 'cancel'):
            order = broker.get_order(args.order_id)
            if order is None:
                raise DemoRefusal('order not found; inspect the paper dashboard')
            if args.command == 'status':
                return {
                    'order_id': order.id,
                    'status': order.status,
                    'filled_qty': order.filled_qty,
                }
            if not order.is_working:
                raise DemoRefusal(
                    'order is no longer working; check fills and positions'
                )
            broker.cancel(order.id)
            return {
                'cancel_requested': order.id,
                'confirmed_cancelled': False,
                'next_step': 'run status and inspect positions; cancellation may race a fill',
            }
        if (
            any(not p.is_flat for p in broker.list_positions())
            or broker.working_orders()
        ):
            raise DemoRefusal('use an empty paper account for this example')
        broker.enable_persistence(args.state_path)
        order = broker.place(
            OrderSpec(
                args.symbol,
                Side.BUY,
                1,
                OrderType.LIMIT,
                limit_price=args.price,
                client_order_id=args.request_id,
            )
        )
        return {
            'submitted': True,
            'order_id': order.id,
            'status': order.status,
            'next_step': 'run status; acceptance does not mean filled',
        }


def main(argv=None):
    args = parser().parse_args(argv)
    print(
        'Environment: Alpaca PAPER. Exiting does not cancel orders or close positions.',
        file=sys.stderr,
    )
    try:
        result = run(args)
    except DemoRefusal as exc:
        print('Operation refused: ' + str(exc), file=sys.stderr)
        return 1
    except BrokerError as exc:
        print('Operation failed: ' + type(exc).__name__, file=sys.stderr)
        if getattr(exc, 'ambiguous', False):
            print(
                'Outcome UNKNOWN. Inspect broker orders and fills before resending.',
                file=sys.stderr,
            )
        else:
            print(
                'See docs/alpaca-paper.md for account, setup and recovery steps.',
                file=sys.stderr,
            )
        return 1
    print(json.dumps(result, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

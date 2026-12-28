# anybroker

[![PyPI](https://img.shields.io/pypi/v/anybroker)](https://pypi.org/project/anybroker/)
[![CI](https://github.com/QuantQJ/anybroker/actions/workflows/ci.yml/badge.svg)](https://github.com/QuantQJ/anybroker/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)


Use one Python order interface across Tradovate, IBKR, Alpaca, Tradier, Coinbase, Kraken, Kraken Futures, OKX and CCXT venues.

**Developer preview.** Start offline, then validate in your own broker demo account.
The examples are educational. This is execution infrastructure; no profitable strategy,
production-readiness certification, or performance advantage is established here.

**Free and open source (MIT).** Use, modify and share the library under its license.
There is no library subscription or paid setup requirement. Your broker may charge
for API access, market data and trading.

New to the project? [Start here](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/start-here.md) explains which library to choose,
what to run first and what each example actually does.

## Who this helps

Python developers building their own trading tools who want to spend less time on
broker integration. You still choose the strategy, data source, account permissions,
and operating limits.

- Reuse `OrderSpec`, position and account interfaces across supported adapters.
- Ask each adapter which order features it supports before using them.
- Route TradingView alerts through the included `anyhook` command.
- Surface duplicate and unresolved submissions so the application can reconcile them.

Choose [tradovate-client](https://github.com/QuantQJ/tradovate-client) when you only need Tradovate and want its full REST and streaming API.

## Install the library

```sh
python -m pip install "anybroker[tradovate]==0.3.0"
# Other venue extras: ibkr, alpaca, crypto, all
```

The package installs the library. To run the repository examples, follow the clone
walkthrough below, which selects the matching release tag. If PyPI does not yet list
the pinned version, use the clone walkthrough instead; it installs the same version
from that tag.

## First run: no account or credentials

Requires Git and Python 3.10–3.13. Python 3.12 is the documented walkthrough environment.
Run these commands from a terminal:

```sh
git clone --branch v0.3.0 https://github.com/QuantQJ/anybroker.git
cd anybroker
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python examples/demo.py preview
python examples/offline_strategy.py
```

Windows: create the environment with `py -3.12 -m venv .venv` and activate it with
`.\.venv\Scripts\Activate.ps1` in PowerShell; subsequent `python` commands are the
same. If PowerShell blocks scripts (for example under the `Restricted` execution
policy), skip activation and use `.\.venv\Scripts\python.exe` in place of `python`,
and `.\.venv\Scripts\python.exe -m anybroker` in place of `anybroker`. See the
[start-here troubleshooting](docs/start-here.md#if-installation-gets-stuck).

`preview` prints JSON with `"mode": "offline"`, `"submitted": false`, and an order
for the invented symbol `SYNTHETIC`. It does not authenticate or contact a broker.
The strategy demo processes five invented prices: an assumed buy at 102, an assumed
sell at 98, and a final position of zero. This deliberately unprofitable sequence
shows signal → order → assumed fill → position transitions, without a returns claim.

## Next: read a demo account, then try one demo order

Follow the [step-by-step guide](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/getting-started.md) for credentials, required
API access, expected output, account selection, an explicit one-contract demo limit
order, cancellation, and troubleshooting. All supplied broker commands are fixed to
Tradovate demo/paper. They have no live switch.

A demo limit order can fill immediately. Exiting a script does not cancel a working
order or close a position. Cancellation requests are not proof that an order did not fill.

## What is verified

The automated suite uses simulated broker responses. New examples cover offline
operation, invalid inputs, explicit submission confirmation, account filtering and
synthetic strategy transitions. **The maintainer reports live and paper trading with the brokers and crypto
exchanges used in these projects. These automated checks do not independently
verify that history or every adapter/order type.** See [validation status](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/validation.md)
for the exact evidence and the remaining broker-demo procedure.

Broker features differ. No unified market-data streaming, no TradeStation adapter. The submission registry is in memory by default; a restart can lose deduplication state. The Tradovate dependency is pinned to the reviewed client release 0.2.2; this adapter does not expose the standalone client's full streaming API.

## Tradier and the native crypto venues

Tradier, Coinbase Advanced Trade, Kraken spot, Kraken Futures and OKX each have a venue
that speaks that broker's own API: its own order types, field names, times in
force, signing and error codes. An order type or time in force an exchange does
not have is refused with `UnsupportedError`; nothing is substituted.

```python
from anybroker import Env, Side, open_venue

kraken = open_venue("kraken", Env.LIVE, api_key="...", api_secret="...")
kraken.limit("XBTUSD", Side.BUY, 0.01, 61250.0)

okx = open_venue("okx", Env.PAPER, api_key="...", api_secret="...", passphrase="...")
okx.stop("BTC-USDT", Side.SELL, 0.01, 59000.0)  # OKX trigger order

tradier = open_venue("tradier", Env.PAPER, token="...", account_id="VA000000")
tradier.limit("AAPL", Side.BUY, 10, 200.0)
```

Tradier, Kraken, Kraken Futures and OKX need no extra install. Coinbase uses the official
SDK: `python -m pip install "anybroker[coinbase]==0.3.0"`. Other exchanges still
open through CCXT, and `open_venue("ccxt:kraken", ...)` opens the CCXT version
of an exchange that also has a native venue. See
[native crypto venues](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/native-crypto-venues.md)
for each exchange's rules and what has been checked against the real services.

## Persistent tracking and Alpaca onboarding

The library includes [persistent submission tracking](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/recovery.md)
and an [Alpaca paper-account walkthrough](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/alpaca-paper.md). Install `python -m pip install "anybroker[alpaca]==0.3.0"`
and use the example from the matching checkout above. Persistence is opt-in; default behavior remains in memory.

## Guides and reference

- [Getting started and troubleshooting](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/getting-started.md)
- [Comparison with alternatives](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/comparisons.md)
- [Tradier and the native crypto venues: Coinbase, Kraken, Kraken Futures, OKX](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/native-crypto-venues.md)
- [Detailed API reference](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/api-reference.md)
- [Evidence and broker-demo validation](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/validation.md)
- [Who should use this, tradeoffs and alternatives](https://github.com/QuantQJ/anybroker/blob/v0.3.0/docs/positioning.md)
- [Contributing](https://github.com/QuantQJ/anybroker/blob/v0.3.0/CONTRIBUTING.md) · [Changelog](https://github.com/QuantQJ/anybroker/blob/v0.3.0/CHANGELOG.md)

## Development

```sh
python -m pip install -e ".[dev]"
pytest -q
ruff check .
ruff format --check .
mypy src --ignore-missing-imports
```

For reproducibility, use a reviewed release tag or commit rather than tracking `main`
in a deployed application. The clone walkthrough uses the versioned source and examples.

## Feedback

- Bug reports: please [open an issue](https://github.com/QuantQJ/anybroker/issues/new) with the broker, the package version and the call that failed. Do not paste API keys, tokens or account numbers.
- Requests for another broker or order type are welcome as issues.
- Pull requests are welcome; for anything larger than a fix, open an issue first.

## License and support

MIT. Not affiliated with any broker or exchange. Report reproducible software issues
through [GitHub Issues](https://github.com/QuantQJ/anybroker/issues), including your version,
Python version, environment and a redacted traceback. Never include passwords, API
secrets, access tokens or account-identifying logs. Account access and rejected trading
permissions need the broker's support. No support response time is promised.

Current [release verification](docs/validation.md), [request-limit guidance](docs/rate-limits.md), and [first-run feedback form](https://github.com/QuantQJ/anybroker/issues/new?template=first-run.yml).

[Anyhook local-preview and paper routing guide](docs/anyhook-paper.md).

## Check a paper account

```sh
anybroker check alpaca                 # reads only
anybroker check tradier --symbol YOUR_SYMBOL --price YOUR_LIMIT --confirm-paper
```

`anybroker check` runs one order lifecycle on a paper account (place, read back, change,
cancel) and reports each step. It has no live option. See the
[paper check guide](docs/paper-check.md).

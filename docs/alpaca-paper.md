# Your first Alpaca paper-account workflow

This walkthrough accompanies anybroker 0.2.2. Install and download its matching examples:

```sh
python -m pip install "anybroker[alpaca]==0.2.2"
git clone --branch v0.2.2 https://github.com/QuantQJ/anybroker.git
cd anybroker
```
No live option is exposed by the script.

## Set up your paper account

Create or select an Alpaca paper account and generate its paper API keys. Paper
keys differ from live keys. Find the paper **account number** in the dashboard;
use it for `--account`, rather than guessing a UUID or using a live account number.
The script verifies the account returned by Alpaca before proceeding.

[Alpaca's paper documentation](https://docs.alpaca.markets/docs/paper-trading)
explains account setup and simulation limitations. The adapter constructs
[TradingClient with paper=True](https://alpaca.markets/sdks/python/api_reference/trading/trading-client.html).
Market data and account permissions still depend on the account.

Set `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` in the terminal where you run the
example. For macOS/Linux Bash or Zsh, prompts avoid putting literal keys in commands:

```sh
printf 'Paper API key: '; read -r APCA_API_KEY_ID
printf 'Paper secret: '; read -rs APCA_API_SECRET_KEY; printf '\n'
export APCA_API_KEY_ID APCA_API_SECRET_KEY
```

PowerShell:

```powershell
$env:APCA_API_KEY_ID = Read-Host 'Paper API key'
$env:APCA_API_SECRET_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Paper secret' -AsSecureString)).Password
```

The variables are read by the adapter. Close the shell when finished. Windows
instructions are documented but have not been executed during this review.

## Read without trading

Replace the uppercase placeholders in all commands:

```sh
python examples/alpaca_demo.py account --account YOUR_PAPER_ACCOUNT_NUMBER
```

Expect an Alpaca PAPER label and JSON with account, position and working-order
counts. This operation does not submit or cancel orders.

## Submit one paper limit order

Use an empty paper account. Choose a tradable stock symbol and valid positive
limit price from Alpaca. A marketable limit can fill immediately. This example
buys exactly one share; it does not select a symbol or price for you.

```sh
python examples/alpaca_demo.py submit --account YOUR_PAPER_ACCOUNT_NUMBER --symbol YOUR_SYMBOL --price YOUR_LIMIT_PRICE --request-id UNIQUE_INTENT_ID --state-path ./alpaca-paper-orders.sqlite3 --confirm-paper
```

Keep that SQLite file and reuse its path. The output includes the order ID and
reported status. Acceptance is not proof of a fill. If the outcome is UNKNOWN,
inspect the broker and use the [reconciliation guide](recovery.md); do not change
the request ID just to bypass a blocked repeat.

## Observe the broker's status

Alpaca order IDs are strings (usually UUIDs):

```sh
python examples/alpaca_demo.py status --account YOUR_PAPER_ACCOUNT_NUMBER --order-id YOUR_ORDER_ID
```

Expect `order_id`, `status` and `filled_qty`. Repeat a read if you need a later
observation; the script does not poll indefinitely.

## Cancel a working order and verify

```sh
python examples/alpaca_demo.py cancel --account YOUR_PAPER_ACCOUNT_NUMBER --order-id YOUR_ORDER_ID --confirm-paper
python examples/alpaca_demo.py status --account YOUR_PAPER_ACCOUNT_NUMBER --order-id YOUR_ORDER_ID
python examples/alpaca_demo.py account --account YOUR_PAPER_ACCOUNT_NUMBER
```

Cancellation returns `confirmed_cancelled: false` because it is only a request.
Check the subsequent status and dashboard. A fill can race the cancellation;
cancelling does not close a position. Manage any paper position in Alpaca.
Exiting the script does not cancel or liquidate anything.

## If a step fails

| Message/symptom | Next step |
| --- | --- |
| Account does not match | Check the paper keys and account number |
| Use an empty paper account | Inspect existing positions and orders in Alpaca |
| Authentication error | Confirm both variables contain paper keys for that account |
| Rejected order | Check tradability, price increments, permissions and broker details |
| UnresolvedOrderError | Follow the recovery guide; reuse the registry file |
| PersistenceError | Repair storage, reopen, and reconcile before new orders |
| UNKNOWN | Inspect orders, fills and positions before any resend |
| Order no longer working | Check whether it filled or was already cancelled |

Tests simulate broker responses and verify paper selection, account matching,
input checks and command behavior. No new Alpaca paper or live order was placed
while developing this walkthrough.

# Check a paper account end to end

`anybroker check` runs one order lifecycle on a broker's paper account and prints
what happened at each step. Use it to confirm a new setup works before you write any
code, and paste its report into an issue when something does not.

It opens the paper environment only. There is no option for live, and a venue with no
paper environment is refused.

## Read first

```sh
anybroker check alpaca
anybroker check alpaca --symbol AAPL
```

This connects, reads the account, counts positions and working orders, and with a
symbol reads a quote where the venue has a quote call. It places nothing.

```text
anybroker 0.3.0  check alpaca  PAPER  2026-12-08T12:00Z

  connect            PASS
  account            PASS  answered
  positions          PASS  0 open
  working orders     PASS  0 working
  quote              SKIP  this venue has no quote call
  place              SKIP  reads only; pass --confirm-paper to place an order
  ...

result: ok
```

Credentials are read the way each venue normally reads them (environment variables or
a key file; see the venue's own page). Pass anything else a venue needs with `--opt`:

```sh
anybroker check ibkr --opt client_id=7
anybroker check tradier --opt account_id=VA000000
```

## Then place, change and cancel one order

```sh
anybroker check tradier --symbol YOUR_SYMBOL --price YOUR_LIMIT --amend-price YOUR_SECOND_LIMIT --confirm-paper
```

With `--confirm-paper` the check:

1. places one limit order at `--price` (`--qty` defaults to 1, `--side` to buy),
2. reads it back and compares the price,
3. changes the limit to `--amend-price`, if you gave one, and reads it back again,
4. cancels it,
5. waits up to `--wait` seconds for the venue to show it finished with nothing filled.

Some venues, Kraken Futures among them, stop showing an order once it is finished,
whether it was cancelled or filled. There the check waits out `--wait` in case the order
shows late, then compares positions with the ones it read at the start. It passes only if
none changed. Other trading on the same paper account in that time makes it fail.

You choose the symbol and both prices. Pick a limit that rests: below the ask for a
buy, above the bid for a sell. The check reads the quote and refuses to send a limit
that would fill at once. If either price would, it sends nothing.

Where a venue has no quote call the check cannot make that comparison, so it places
only if you add `--unquoted`. That flag is you saying you looked at the market
yourself.

## Reading the result

Each step is `PASS`, `FAIL` or `SKIP`. A failed step shows the kind of error
(`AuthError`, `RejectedError`, ...) and never the broker's own message or your account
number, so the report is safe to share. The command exits 0 when nothing failed.

If the check placed an order and could not confirm it gone, the report ends with

```text
ORDER 12345 MAY STILL BE WORKING on the paper account. Look at the broker and cancel it there.
```

A step that says `outcome unknown` means the venue did not answer a write. Follow the
[reconciliation guide](recovery.md) before running the check again.

`--json` prints the same report as JSON.

## From Python

```python
from anybroker import Env, open_venue
from anybroker.check import run_check

report = run_check(open_venue("okx", Env.PAPER), symbol="BTC-USDT")
print(report.as_text())
```

`run_check` raises `ValueError` if the venue was not opened for paper.

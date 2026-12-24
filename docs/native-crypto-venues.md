# Native crypto venues

Coinbase Advanced Trade, Kraken spot, Kraken Futures and OKX each have a venue of
their own. Each one speaks that exchange's API as the exchange defines it. The
neutral `OrderSpec` is translated into the exchange's own request, and anything the
exchange does not have is refused with `UnsupportedError` before a request is sent.

Every other crypto exchange still opens through CCXT. `open_venue("ccxt:kraken", ...)`
opens the CCXT version of an exchange that also has a native venue.

What was checked against the real services is recorded in [validation](validation.md).
No order has been placed on these four exchanges as part of that record: start with
the smallest size your exchange allows and read the order back.

## At a glance

| | Coinbase | Kraken spot | Kraken Futures | OKX |
| --- | --- | --- | --- | --- |
| `open_venue` name | `coinbase` | `kraken` | `krakenfutures` | `okx` |
| Install | `anybroker[coinbase]` | none | none | none |
| Paper | no | no | demo host, demo keys | demo trading header, demo keys |
| Market | `market_market_ioc` | `market` | `mkt` | `market` |
| Limit | `limit_limit_gtc` | `limit` | `lmt` | `limit` |
| Limit IOC / FOK | `sor_limit_ioc` / `limit_limit_fok` | `timeinforce` `IOC` / `FOK` | `ioc` / `fok` | `ioc` / `fok` |
| Good-til-date | `limit_limit_gtd` + `end_time` | `GTD` + `expiretm` | refused | refused |
| Stop (market) | refused | `stop-loss` | `stp` | `trigger`, `orderPx` `-1` |
| Stop-limit | `stop_limit_stop_limit_gtc` | `stop-loss-limit` | `stp` + `limitPrice` | `trigger` + `orderPx` |
| Trailing stop | refused | `trailing-stop`, `+offset` or `+n%` | `trailing_stop` | `move_order_stop` |
| Reduce-only | refused | refused | `reduceOnly` | `reduceOnly` |
| Client order id | `client_order_id` | `cl_ord_id` | `cliOrdId` | `clOrdId` / `algoClOrdId` |
| Amend | `edit_order` (size, price) | `AmendOrder` | `editorder` | `amend-order` (not algo orders) |

`TimeInForce.DAY` is this library's default and none of these exchanges has a day
order. `DAY` takes the exchange's own default: immediate for a Coinbase market order,
good-til-cancelled for a resting order everywhere.

`OrderSpec.extra` is merged into the request under the exchange's own field names, so
anything without a neutral name stays reachable: Kraken's `oflags`, Kraken Futures'
`orderType: post`, OKX's `tdMode`, `posSide` or `ordType: post_only`, Coinbase's
`quote_size`.

## Coinbase Advanced Trade

```python
venue = open_venue("coinbase", Env.LIVE, credential_path="/secure/cdp_api_key.json")
venue.limit("BTC-USD", Side.BUY, 0.01, 61250.0)
```

- The credential is the CDP key file Coinbase issues (`name` and `privateKey`), or
  `COINBASE_API_KEY` and `COINBASE_API_SECRET`. A key file readable by other users is refused.
- One `order_configuration` key names the order type and time in force together.
  Sizes and prices travel as decimal strings.
- A stop is a stop-limit with a `stop_direction`: `STOP_DIRECTION_STOP_UP` for a buy,
  `STOP_DIRECTION_STOP_DOWN` for a sell.
- `extra={"quote_size": "250.00"}` on a market order buys by amount spent; it replaces `base_size`.
  The returned order carries that amount as `quote_qty`. Its `qty` is the base size filled so far, so it is
  0 while the order is pending.
- Coinbase puts an order in the portfolio its key belongs to, and that is the portfolio read by default.
  `portfolio_uuid` can name another one to read; orders and `flatten()` are then refused with `ConfigError`.
- A spot position is the balance of the base currency, named as the product against
  `quote_currency` (`USD` by default). A futures position is whole contracts, closed
  by `flatten()` through Coinbase's close-position call.
- A refusal arrives as `success: false` and is raised as `RejectedError` carrying Coinbase's reason.

## Kraken spot

```python
venue = open_venue("kraken", Env.LIVE, api_key="...", api_secret="...")
venue.stop_limit("XBTUSD", Side.SELL, 0.01, limit_price=58900.0, stop_price=59000.0)
```

- `api_secret` is the base64 private key. Keys also come from a JSON file holding
  `KRAKEN_API_KEY` and `KRAKEN_API_SECRET`, or from those environment variables.
- `price` is the limit price of a `limit` order and the trigger price of every stop;
  `price2` is the limit price of a `stop-loss-limit`.
- A trailing offset is written `+250` for a price distance and `+1.5%` for a percentage.
- A market order executes on arrival and can fill in part. It accepts `DAY`, `GTC` and `IOC`, which
  change nothing, and refuses `FOK` and `GTD`.
- A good-til-date order sends `good_til` as Kraken's `expiretm`: a unix timestamp, or `+<n>` seconds.
- Errors arrive with HTTP 200 as strings such as `EOrder:Insufficient funds` and are
  classified by their prefix.
- A position is a balance, named by the pair that trades it against `quote` (`ZUSD` by
  default). Margin positions and earn balances are not read.

## Kraken Futures

```python
venue = open_venue("krakenfutures", Env.PAPER, api_key="...", api_secret="...")
venue.limit("PF_XBTUSD", Side.BUY, 1, 61250.0)
```

- Kraken Futures keys are separate from Kraken spot keys, and demo keys from live keys.
- The `orderType` carries the time in force: `lmt`, `ioc`, `fok`.
- A refused order answers `result: success` with a `sendStatus.status` other than
  `placed`; that status is raised as `RejectedError`. `clientOrderIdAlreadyExist` is `DuplicateOrderError`.
- `Env.PAPER` uses `demo-futures.kraken.com` and has no route to the live host. A
  redirect is never followed; the venue reports it and stops.
- `flatten()` is a reduce-only market order against the open position.
- `enable_persistence` is refused: Kraken calls every multi-collateral account `flex`, so two
  accounts could not be told apart.

## OKX

```python
venue = open_venue(
    "okx",
    Env.PAPER,
    api_key="...",
    api_secret="...",
    passphrase="...",
    region="us",
    td_mode="cash",
)
venue.trailing_stop("BTC-USDT-SWAP", Side.SELL, 1, trail_percent=1.5)
```

- `region` chooses the host OKX documents for where the account was registered:
  `global`, `us` or `eea`.
- `td_mode` is `cash` for spot without margin; derivatives need `cross` or `isolated`.
- A spot market order is sent with `tgtCcy: base_ccy`, so `qty` is the base quantity.
  OKX's own default for a market buy is the quote currency.
- Stops and trailing stops are algo orders with an `algoId`. They are listed and
  cancelled like any other order; they are not amended.
- `trail_percent=1.5` is sent as `callbackRatio: 0.015`.
- OKX needs the instrument to read, cancel or amend an order. The venue knows it for its own orders,
  including ones restored from the submission registry, and finds it for pending orders and for orders
  that filled in the last three days. For anything else pass it: `get_order(order_id, symbol="BTC-USDT")`.
- `clOrdId` takes letters and digits only, up to 32. Anything else is refused before sending.
- `Env.PAPER` adds `x-simulated-trading: 1` to every request.
- Codes OKX documents as proving nothing about the outcome (50004, 51149) are raised
  as an ambiguous `TransportError`, which blocks a blind resend.

## Tradier

Tradier is a stock and options broker, not a crypto exchange; it is documented here
because it follows the same rule of speaking the broker's own API.

```python
venue = open_venue("tradier", Env.PAPER, token="...", account_id="VA000000")
venue.limit("AAPL", Side.BUY, 10, 200.0)
venue.market("AAPL", Side.SELL, 10, extra={"side": "sell_short"})
```

- `open_venue` name `tradier`; no extra install. `Env.PAPER` is `sandbox.tradier.com`
  with its own token.
- `type` is `market`, `limit`, `stop` or `stop_limit`; the limit price is `price` and
  the stop price is `stop`. There is no trailing stop. Quantities are whole numbers.
- `duration` is `day` or `gtc`; `pre` and `post` through `extra`. IOC, FOK and
  good-til-date are refused.
- `Side.BUY` sends `buy` and `Side.SELL` sends `sell`. A short sale or a cover names
  Tradier's side in `extra` (`sell_short`, `buy_to_cover`); `flatten()` chooses it
  from the position.
- An option order sets `extra={"class": "option", "option_symbol": "<OCC symbol>",
  "side": "buy_to_open"}` with the underlying as the symbol.
- `client_order_id` travels as `tag`. Tradier does not refuse a repeated tag.
- A change keeps the quantity: `modify()` takes `limit_price`, `stop_price`,
  `order_type` and `time_in_force`.
- Tradier answers `status: ok` when it receives an order; a later system can still
  reject it, so read the order back.
- A rate limit arrives as HTTP 400 with a quota-violation body and is raised as `ThrottledError`.

## After an uncertain write

All five venues follow the library's rule: a write whose outcome is unknown raises
`TransportError` with `ambiguous=True`, and the same intent is refused until you read
the order state and call `resolve` or `forget`. See [recovery](recovery.md).

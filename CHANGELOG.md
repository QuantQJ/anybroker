# Changelog

## Unreleased

- Read credential files and the anyhook `--config` file on Windows. The permission check tested POSIX mode bits, which Windows reports as 666 for every file, so all of them were refused. On Windows the check is now skipped: access there is set by the file's ACL, which is not checked. macOS and Linux still refuse a file others can read.
- Run the tests on Windows in CI.

## 0.3.0 — 2026-12-07

- Add native venues for Coinbase Advanced Trade (spot and US futures), Kraken spot, Kraken Futures and OKX. Each one sends that exchange's own order types, field names, times in force and identifiers, signs requests the way the exchange documents, and classifies the exchange's own error codes.
- Add a native Tradier venue for US stocks, ETFs and options: Tradier's own sides (`sell_short`, `buy_to_cover`, the option sides), durations, `tag`, change and cancel calls, with the sandbox as paper. Standard library only.
- Add `anybroker check <venue>`: reads a paper account and, with `--confirm-paper`, places, reads back, changes and cancels one limit order, reporting each step. Paper only; see `docs/paper-check.md`.
- An order type or time in force an exchange does not have is refused with `UnsupportedError` before anything is sent.
- Kraken, Kraken Futures and OKX use the standard library only. Coinbase uses the official SDK through the new `coinbase` extra.
- **Changed:** `open_venue('coinbase' | 'kraken' | 'krakenfutures' | 'okx', ...)` now returns the native venue, whose secret argument is `api_secret` (OKX also takes `passphrase`). The CCXT version of any exchange remains available as `open_venue('ccxt:<id>', ...)`.
- `available()` lists the standard-library venues as always ready.
- Opt-in SQLite submission tracking also accepts Coinbase, OKX and Tradier. It is refused on Kraken Futures, which calls every multi-collateral account `flex`.
- `enable_persistence` is refused on every CCXT venue, including `ccxt:okx`, `ccxt:coinbase` and `ccxt:krakenfutures`, whose names match a native venue but whose account ids are not specific to an account.
- Kraken spot refuses a fill-or-kill or good-til-date market order, which it could not honour.
- OKX reads finished orders after a restart: through the recorded submission, the order's recent fills, or `symbol=` on `get_order`, `cancel` and `modify`.
- Coinbase reads the portfolio its key trades, and sends nothing when `portfolio_uuid` names a different one.
- `Order.quote_qty` carries the amount to spend on a Coinbase order sized with `quote_size`; `qty` is what has filled so far.
- Order status words used by these exchanges (`pending`, `queued`, `placed`, `untouched`, `live`, `pause`, `failed`) are recognised as working or done.

## 0.2.2 — 2026-12-03

- Fix anyhook Alpaca account routing: keep the expected account for read-back verification without passing an unsupported constructor argument.
- Cover CLI matching and mismatching accounts, normalized Alpaca aliases, and bridge submission/deduplication through the actual adapter.
- Replace the documented constructor workaround with the supported CLI setup.

## 0.2.1 — 2026-12-02

- Keep unrelated acknowledged intents intact when another executor wins a SQLite claim.
- Commit IBKR qualified symbols and uppercase Alpaca request symbols before sending, so a lost acknowledgment does not break symbol reconciliation.
- Preserve strict order identity checks and block sends if the resolved symbol cannot be persisted.

## 0.2.0 — 2026-12-02

- Add opt-in SQLite submission tracking for native brokers and explicit broker-order reconciliation.
- Preserve unknown native SDK submission failures as ambiguous; block repeat intents after restart.
- Fail visibly on IBKR state-file corruption and save errors instead of silently losing state.
- Show specific local demo refusal messages without dumping broker response bodies.
- Add an Alpaca paper-only account/order/status/cancel walkthrough with tests.
- Use the published PyPI package in optional-driver installation hints.

## 0.1.1 — 2026-12-02

- First PyPI release with free-project onboarding, offline examples and versioned documentation.
- Includes reviewed uncertain-write handling and whole-contract validation.
- Depend on tradovate-client 0.2.1 from PyPI instead of a Git URL.

### Execution correctness and public onboarding included in 0.1.1

- Update the pinned Tradovate client to include uncertain-write handling and futures quantity validation fixes.
- Add real-client adapter regression tests proving uncertain submissions block a second send and fractional contracts never reach the transport.
- Attribute the maintainer's reported live/paper usage separately from automated and release-specific verification.
- Add offline order previews and a synthetic strategy with next-sample assumed fills.
- Add explicit Tradovate demo-account read, submit and cancel commands; no live switch.
- Filter working orders by the selected account in the new examples.
- Reorganize the README around a first run and retain advanced material in docs/api-reference.md.
- Document validation limits, troubleshooting, tradeoffs and developer-preview announcement drafts.


## 0.1.0 — 2026-11-27

- Python API for IBKR, Tradovate, Alpaca, and CCXT venues.
- Orders, brackets, cancellation, modification, positions, accounts, and quotes,
  subject to each venue's capabilities.
- Submission deduplication and tracking of unresolved writes.
- IBKR reconnection, bracket recovery, and optional submission-state persistence.
- TradingView webhook server, JSON/text alerts, shared-secret authentication,
  and SQLite journaling, available through `anyhook`.
- Tradovate bulk cancellation resolves the account before sending requests and
  filters working orders by account. Bulk cancellation and liquidation check
  broker rejection responses and stop on the first failure.
- Tradovate dependency pinned to a commit; included in `[all]` and `[dev]`.

This release is a GitHub prerelease. Tests use simulated brokers and SDK request
models; they do not establish broker acceptance or execution in paper or live
accounts. Bulk operations are sequential and cannot roll back earlier requests.

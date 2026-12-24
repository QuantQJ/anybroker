# Keep order intent across restarts

Persistence is opt-in. Use anybroker 0.2.1 or later for the recovery fixes.
Install this checkout with `python -m pip install -e ".[tradovate]"` to try it.

Enable the registry before placing any orders:

```python
from anybroker import Env, open_venue

with open_venue(
    "tradovate", Env.PAPER, credential_path="/secure/demo.json", account="DEMO1234"
) as broker:
    broker.enable_persistence("/local/state/demo-orders.sqlite3")
    print(broker.unresolved())
```

Enabling persistence reads the broker account; it does not place an order.
Reuse the same local file after every restart. The scope includes venue,
environment and the selected account identity reported by the adapter. Tradovate,
Alpaca, IBKR, Coinbase, OKX and Tradier are supported. CCXT adapters, Kraken spot and
Kraken Futures do not currently expose a sufficiently specific account identity for this
feature, so enabling it there raises.

The default without `enable_persistence` remains in-memory tracking. The SQLite
registry is separate from the webhook event journal; enabling a webhook server
does not automatically enable durable submission tracking.

## What happens when a request fails?

1. A unique intent key is inserted and committed before the broker request.
2. A successful response records the broker order ID.
3. A definite refusal removes the intent so a corrected request can be attempted.
4. A timeout or unexpected response failure preserves an unresolved intent.
5. A restart restores every retained intent as unresolved, including previously
   acknowledged ones. A repeat is blocked until you check broker state.

Set a distinct `client_order_id` for every genuinely new intent. Persisted orders
cannot use `allow_duplicate=True`; choose a new ID deliberately. Fingerprints
exclude `extra` fields, so use explicit IDs when those fields affect the order.
Atomic SQLite claims prevent two processes using the same file and scope from
both claiming a new key. This is not a distributed exactly-once execution system.

## Reconcile without sending another order

Stop the strategy's order-producing loop first. Inspect broker orders, fills and
positions. Use the recorded broker order ID, or find the ID by your client order
ID in the broker's records. Then:

```python
pending = broker.unresolved()
for submission in pending:
    print(submission.key, submission.symbol, submission.order_id)

# After locating the matching order in broker records:
broker.reconcile("my-strategy:2026-12-03:entry-1", order_id="BROKER_ORDER_ID")
```

`reconcile` fetches that order and checks its ID, symbol and client order ID.
Starting in 0.2.1, IBKR's resolved contract symbol and Alpaca's uppercase request
symbol are committed before sending, so a crash before acknowledgment does not
leave only the original alias on disk. A failed claim refreshes only the conflicting
intent; it does not downgrade other acknowledged orders.

Existing 0.2.0 records are not rewritten: an old ambiguous record containing an
unqualified symbol may still require manual mapping with `resolve` after you
verify the actual instrument, account and client order ID in broker records.
Do not requalify an old futures root against today's contract to guess its identity.

For a fingerprinted intent, it requires the broker ID recorded by the original
submission. It never places or cancels an order. A missing order or a broker read
error leaves the intent unresolved: absence from a query is not proof of rejection.
Some adapters cannot retrieve every historical order or client ID. Inspect the
broker's own records if automatic matching cannot establish the relationship.

`resolve(key, order_id=...)` remains the lower-level manual acknowledgment API:
it trusts your mapping. `forget(key)` removes an intent only when you have
independently established that the broker never accepted it. Neither method proves
anything at the broker. Do not use them just to silence an unresolved error.

## Persistence failure

`PersistenceError` derives from `TransportError`. Before sending, a persistence
failure blocks the order. After sending, it reports an ambiguous outcome. Either
failure blocks subsequent `place()` calls on that object, even with a new intent ID.
Repair the storage problem, open a fresh venue, load the same registry and reconcile.
Reads and direct cancellation remain available to inspect or manage broker state.

Deleting or changing the database path loses its protection. Use a persistent local
disk, not a temporary directory or network filesystem. Keep one active executor per
account; all writers must use the same registry. Pause writers before manual
reconciliation, forgetting entries, or backups. This registry does not coordinate
applications using different files, direct SDK calls or manual broker orders.
It does not implement position limits, automatic exits or a fill-driven strategy.

## Existing IBKR JSON state

`state_path` still stores legacy IBKR bracket/submission state. Save failures now
raise and block new submissions; unreadable/corrupt JSON fails startup instead of
silently starting empty. A missing file is still treated as a first run.
Do not combine `state_path` and SQLite persistence. There is no automatic migration;
reconcile existing orders before changing storage. SQLite tracks order intents,
not the legacy bracket-group metadata. IBKR's broker resync remains a separate step.

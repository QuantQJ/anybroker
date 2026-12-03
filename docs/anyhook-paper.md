# Anyhook: local preview, then deliberate paper routing

For **anybroker 0.2.1**. No completion-time promise: broker access and hosting setup
are separate. This guide starts on localhost with no broker connection or orders.
The `anyhook` CLI itself supports live configuration; this guide uses only paper.

## 1. Install and create a local dry-run configuration

```sh
python -m pip install "anybroker[alpaca]==0.2.1"
python - <<'PY'
import json, os, secrets
from pathlib import Path
path = Path.home() / '.config/anybroker/paper-bridge.json'
path.parent.mkdir(parents=True, exist_ok=True)
config = {
    'secret': secrets.token_urlsafe(32),
    'venue': 'alpaca', 'env': 'paper',
    'host': '127.0.0.1', 'port': 8080,
    'allow_ips': ['127.0.0.1'], 'dry_run': True,
    'journal': str(path.parent / 'paper-events.sqlite3')
}
# Refuse to overwrite an existing setup.
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as f:
    json.dump(config, f, indent=2)
print(path)
PY
anyhook serve --no-connect --config "$HOME/.config/anybroker/paper-bridge.json"
```

Keep this terminal running. In a second terminal using the same Python environment:

```sh
python - <<'PY'
import json, urllib.request
from pathlib import Path
config = json.loads((Path.home()/'.config/anybroker/paper-bridge.json').read_text())
body = json.dumps({'secret': config['secret'], 'id': 'offline-example-1',
                   'action': 'buy', 'symbol': 'SYNTHETIC', 'qty': 1, 'price': 1}).encode()
request = urllib.request.Request('http://127.0.0.1:8080/alert', data=body,
                                 headers={'Content-Type': 'application/json'})
with urllib.request.urlopen(request, timeout=5) as response:
    print(response.read().decode())
PY
anyhook journal --config "$HOME/.config/anybroker/paper-bridge.json" --limit 5
```

Expect a `dry_run` outcome in the journal. A receipt saying an alert was accepted
for routing is not proof of broker acceptance or a fill. Stop the listener with Ctrl-C.
These commands use macOS/Linux shell syntax. Windows execution remains unverified.

## 2. Read a real paper account before enabling submission

Follow [Alpaca paper setup](alpaca-paper.md) for paper credentials and the expected
account number. Keep credentials outside the alert payload. Add `account` with that
paper account number to the configuration. Keep `env` as `paper` and `dry_run` as
`true`. For Alpaca in 0.2.1, use this explicit read-only setup:

```python
from pathlib import Path
from anybroker import Env
from anybroker.venues.alpaca import AlpacaVenue
from anybroker.webhook.config import Config
from anybroker.webhook.router import Router

config = Config.from_file(Path.home() / '.config/anybroker/paper-bridge.json')
if config.venue != 'alpaca' or config.env != 'paper' or not config.account:
    raise ValueError('Expected an Alpaca paper configuration with an account number')
router = Router(config, venue=AlpacaVenue(Env.PAPER))
try:
    router.connect()
    print('Paper account verified; no order sent')
finally:
    router.close()
```

The 0.2.1 CLI forwards `account` to the Alpaca constructor, which does not accept
that keyword. Therefore `anyhook check/serve` with an Alpaca expected-account config
is not the connected path for this release. The injected router above and below
retains account verification without passing that unsupported constructor option.

This reads the broker account and verifies it against the configured number; it
does not place an order. For Tradovate, use its [demo prerequisites](getting-started.md),
set `venue` to `tradovate`, retain `env: paper`, and supply `credential_path` inside
`venue_options`. Do not assume an app login provides API access.

## 3. Understand the two SQLite files before a restart

The event `journal` records alert receipts and routing outcomes. It is **not** the
order-intent registry. The CLI in 0.2.1 has no order-registry path option and does
not call `enable_persistence` for you. The default submission registry is in memory.
The worker queue is also in memory: a received alert may be lost if the process
stops before routing. The journal does not automatically replay queued alerts.

For persistent order tracking, an application must explicitly connect a venue,
enable persistence before submitting anything, and inject it into the router. A
minimal Python setup is below; it performs an account read when run, then waits for
requests. Keep `dry_run: true` for the first pass.

```python
from pathlib import Path
from anybroker import Env
from anybroker.venues.alpaca import AlpacaVenue
from anybroker.webhook.config import Config
from anybroker.webhook.router import Router
from anybroker.webhook.server import Bridge, make_server

config = Config.from_file(Path.home() / '.config/anybroker/paper-bridge.json')
if config.venue != 'alpaca' or config.env != 'paper' or not config.account:
    raise ValueError('This walkthrough requires paper and an expected account')
router = Router(config, venue=AlpacaVenue(Env.PAPER))
venue = router.connect()  # verifies the configured account
venue.enable_persistence(Path.home() / '.config/anybroker/paper-orders.sqlite3')
bridge = Bridge(config, router=router)
server, bridge = make_server(config, bridge=bridge)
bridge.start(connect=False)
try:
    server.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    bridge.stop()
    server.server_close()
    router.close()
```

Retain both files, but reconcile order intent using the order registry and broker
records as described in [recovery](recovery.md). Pause the listener before manual
reconciliation. One executor per account on local disk is the supported model.
An unknown outcome is not permission to change the alert ID and send again.

## 4. One deliberate paper alert

Only after checking the paper account, its existing positions and working orders,
choose a valid stock or contract, side, quantity and limit price. Change `dry_run`
to `false` deliberately and restart your chosen setup. Send those explicit values
using the same payload shape as the local example and a new unique intent `id`.
Do not use the invented `SYNTHETIC` symbol for a connected order.

A repeated entry alert must reuse its original ID. A genuinely new intent needs a
new ID. The broker may fill a limit immediately. Read broker orders, fills and
positions; the HTTP receipt is not the final outcome. This guide does not claim
persistent exactly-once handling for flatten commands or multi-process execution.
Use the broker or the paper walkthrough to request cancellation, and verify the
final order state. Cancellation does not close a filled position.

## 5. Hosting and TradingView

The localhost example is not a public deployment. Before external delivery, use an
HTTPS reverse proxy and keep the Python listener bound to localhost. Configure the
real sender allowlist; the local test's loopback-only list will reject TradingView.
Trust forwarded-address headers only from the exact reverse proxy you control,
configured through `trusted_proxies`. Do not use `allow_any_ip` to work around setup.
Keep webhook tokens and broker credentials out of access logs and published examples.

TradingView's [official webhook guide](https://www.tradingview.com/support/solutions/43000529348-how-to-configure-webhook-alerts/)
lists accepted ports, sender addresses, the response deadline and delivery limits.
Check those current values when deploying. TradingView cannot reach your localhost.
Validate the HTTPS route in dry-run mode first and compare TradingView's delivery
log with the anyhook journal. No hosting provider, TLS deployment, external delivery
or real broker execution was validated by this documentation work.

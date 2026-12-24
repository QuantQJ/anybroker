# Validation status

Assessment date: 2026-12-03. This document concerns public onboarding and execution correctness fixes;
see the PR/commit containing this file for its exact source revision.

## Version 0.3.0 — native Tradier, Coinbase, Kraken, Kraken Futures and OKX venues

Checked on 2026-12-07:

| Venue | Automated tests | Against the real service |
| --- | --- | --- |
| Coinbase | 53, fake SDK client; two run against the installed SDK's own types and signatures | Signed account, positions, open-orders and best-bid-ask reads succeeded on a live account |
| Kraken spot | 51, fake transport, signature recomputed independently | Public ticker and asset pairs; signed balance, trade-balance and open-orders reads succeeded on a live account |
| Kraken Futures | 42, fake transport, signature recomputed independently | Public ticker on the live host. Signed calls **NOT RUN**. The demo host answered with a redirect to Kraken's website, so paper was **NOT RUN** |
| OKX | 58, fake transport, signature recomputed independently | Public ticker on the global, US and demo routes. Signed calls **NOT RUN** |
| Tradier | 38, fake transport | **NOT RUN**: every Tradier call needs a token, and none was available |

**No order was placed, amended or cancelled on any of these five venues.** Request
field names, allowed values and error codes were read from each exchange's published
API reference and, for Coinbase, from the installed SDK. Tradier's response shapes
(a single item as an object, several as an array, none as the string `null`) are
covered by tests but were not observed from the service in this work. The full local suite passes
**804 tests** on Python 3.13.

### Paper lifecycle check

`anybroker check` ([guide](paper-check.md)) is covered by 37 tests, most against an in-memory
venue and one through the OKX venue on a fake transport: the reads-only default, the full place, read back, change and cancel run, the
refusal of a limit the quote says would fill, and every failure path including an order
left working. A complete run against a broker's paper account is **NOT RUN** yet; the
table of per-venue paper results will be recorded here as each one is run.

## Version 0.2.2 — Alpaca webhook account routing

The 0.2.2 fix keeps the expected account in the webhook router's read-back check,
while omitting it from Alpaca constructor options. Regression tests traverse the
real CLI, configuration, router, registry and Alpaca adapter, replacing only the SDK
network boundary. Matching accounts succeed; mismatches are refused; aliases select
the paper SDK mode; repeated entry alerts produce one simulated broker submission.

The current full local suite passes **513 tests** on Python 3.12. The existing
`eventkit` deprecation warning remains. A real Tradovate demo account-read attempt on December 3 returned **AuthError**
before account enumeration. Order lifecycle and actual-service recovery remain
**NOT RUN**; see the dated record below. Package publication and CI are recorded in the release PR and
GitHub Release; the artifact record below describes the earlier releases explicitly.

## December 3, 2026 — published-package service check

The fresh public-PyPI environment contained **anybroker 0.2.2** and
**tradovate-client 0.2.2**. Dependency checks, offline preview, synthetic strategy,
and CLI help passed. Both anybroker artifact SHA-256 hashes matched PyPI.
[Main CI passed](https://github.com/QuantQJ/anybroker/actions/runs/47181489570).

At 19:11:43 UTC, a read-only account-list attempt using an existing maintainer
credential configuration and the explicit Tradovate **demo** environment returned
`AuthError`. No account list was obtained and no order was submitted. The exception
class alone does not establish whether credentials, account permissions, or another
authentication requirement caused the refusal. No live endpoint was tested.

| Check | Result |
| --- | --- |
| Fresh public-package install and offline checks | PASS |
| Tradovate demo authentication/account enumeration | FAIL — AuthError |
| anybroker account/position/order reads | NOT RUN — authentication prerequisite failed |
| Demo submission, observed final status and cancellation | NOT RUN |
| Actual-service disconnect/reconnect and persistent restart | NOT RUN |
| Alpaca paper service validation | NOT RUN — recovered configuration targets live |

The [redacted service result](https://github.com/QuantQJ/anybroker/releases/download/v0.2.2/demo-service-check.json)
is attached to the release. This is a blocked real-service acceptance attempt,
not a completed broker validation or evidence of a defect in order routing.
A working demo login is required before continuing the remaining checks.

## Prior release verification

Release versions: **tradovate-client 0.2.2** and **anybroker 0.2.1** (December 2, 2026 CT).

- Local full suites passed: **414** tradovate-client tests and **506** anybroker tests.
- GitHub Actions passed on Python 3.9–3.13 for tradovate-client and 3.10–3.13 for anybroker.
- Ruff lint/format, mypy, isolated wheel/source builds and strict Twine metadata checks passed.
- Published PyPI SHA-256 hashes matched the checked local wheel and source artifacts.
- Fresh environments installed the published packages; dependency checks and offline examples passed. The anybroker install included Tradovate and Alpaca extras, and Alpaca CLI help passed.
- A separate AI code-review agent reviewed the anybroker patch and ran 119 targeted tests. This was not an external human audit or certification. Public patch review and checks are linked below.

Scope: automated tests use simulated broker responses and real local storage. These
release checks placed **no new paper or live trades** and do not establish live-service
reliability, execution quality or trading results. Both packages remain developer previews.

Evidence: [Tradovate main CI](https://github.com/QuantQJ/tradovate-client/actions/runs/47033334840),
[anybroker main CI](https://github.com/QuantQJ/anybroker/actions/runs/47041788392),
[anybroker recovery patch and checks](https://github.com/QuantQJ/anybroker/pull/3),
and [published artifact record](release-artifacts.json).

## Evidence boundaries

| Layer | Status | What it establishes |
| --- | --- | --- |
| Existing tests | Baseline passed | Simulated protocol/adapter behavior before onboarding changes |
| Full suite with examples | 513 tests passed locally on Python 3.12 | Existing behavior plus offline examples, invalid input, explicit confirmation, demo selection, cross-account cancellation refusal and uncertain-outcome reporting |
| Lint and formatting | Checked with Ruff | Static style checks, not trading correctness |
| Type checking | Checked with mypy | Existing source type checks; examples also exercised by tests |
| Package build | Wheel and source archive checked with build/twine | Packaging metadata and artifact generation |
| Clean-install walkthrough | Passed locally on Python 3.12 | Wheel installed into a fresh environment; preview, synthetic strategy and CLI help run with Python isolated mode outside the repository and without Tradovate environment variables |
| Broker-demo order lifecycle | **Not performed in this onboarding work** | No claim of observed broker submission, fills or cancellation |
| Actual-service disconnect/reconnect | **Not performed in this onboarding work** | Simulated reconnect tests are not actual-service evidence |
| Maintainer trading experience | **Maintainer reports live and paper trading with brokers and crypto exchanges used in these projects** | Firsthand usage report; exact versions, venues, order types and dates have not been recorded here |
| Live trading during this review | **Not performed** | No new broker executions or independent live-readiness certification |
| Strategy profitability or comparison benchmark | **Not evaluated** | No claimed trading edge or advantage over other projects |

Tests use fake transports/SDK responses rather than real account credentials. The
new synthetic strategy assumes fills at the next invented price and omits costs,
liquidity and rejection behavior. Passing tests do not establish profitable trading.

## Repeat the software checks

```sh
python -m pip install -e ".[dev]" build twine
pytest -q
ruff check .
ruff format --check .
mypy src --ignore-missing-imports
python -m build
python -m twine check dist/*
python examples/demo.py preview
python examples/offline_strategy.py
```

CI declares additional Python versions. A local Python 3.12 run is not a claim that
all remote CI matrix jobs passed. Use the PR checks for that evidence.

## Release-specific demo-account validation record — pending

Use an account the tester owns and is allowed to automate. Do not run on live funds.
Follow [getting started](getting-started.md), then record the following without secrets:

- Commit/tag, date, OS/Python, broker environment, SDK versions and permissions.
- Read-only account result matches the selected account in Tradovate.
- Exactly one deliberate demo limit submission appears at the broker with matching
  side, contract, quantity, price and request ID.
- A still-working order is cancelled; final broker status is observed. Record any
  fill/cancel race separately instead of treating a request acknowledgment as completion.
- A deliberately filled demo order matches broker positions and fills. Clean up
  the demo position explicitly in Tradovate and record the resulting flat state.
- Where streaming is supported, disconnect/reconnect and verify state reconciliation
  against the broker; do not deliberately blind-resend an uncertain order.
- Restart behavior and the default in-memory deduplication limitation are understood.
- Another account's order cannot be cancelled by the example's selected-account command.

The maintainer's previous live/paper usage is separate from this repeatable release-specific record.

Use statuses **PASS**, **FAIL**, or **NOT RUN** for each, with a short redacted
observation. Keep this section pending until those observations exist.

The local suite emits one existing `eventkit` deprecation warning about the absence of a current event loop. It does not fail the run; the IBKR dependency maintenance risk is documented in positioning.md.

## Version 0.2.0 verification

Version 0.2.0 includes the durable registry and Alpaca walkthrough.
Local Python 3.12 verification: 499 tests passed; Ruff lint/format, mypy, isolated
wheel/source builds, strict Twine checks and fresh wheel installation passed.
Both offline examples and Alpaca CLI help ran outside the checkout with installed
wheels. The existing eventkit event-loop deprecation warning remains.

Real SQLite tests cover restart, process death after simulated send, competing
claims, separate account/environment scopes, corrupt state and storage failure.
Native adapter regressions cover an Alpaca post-send SDK exception and IBKR contract
qualification. Independent review identified both integration gaps; they were
reproduced, fixed and rechecked. No real broker order was placed.

Scope limits: local disk, opt-in native-adapter persistence, one active executor per
account, quiescent manual reconciliation, no migration from IBKR JSON state, no
automatic matching of unknown broker IDs, and no distributed exactly-once guarantee.

## Version 0.2.1 recovery corrections

Regression coverage reproduces both post-release Bugbot findings: an unrelated
acknowledged intent remains usable after a claim collision; native IBKR and Alpaca
adapters recover normalized symbols after a simulated crash, lost response or
post-acceptance save failure. Resolved-symbol storage failure blocks sending, and
a matching client order ID does not bypass the exact-symbol check. No broker
orders are placed by these tests. Older 0.2.0 records retain their original data;
see [recovery](recovery.md) for manual mapping when necessary.

Use the [redacted validation worksheet](demo-validation-record.md) for the pending broker run.

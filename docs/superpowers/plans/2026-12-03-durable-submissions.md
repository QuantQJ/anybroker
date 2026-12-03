# Approved next-version work

User approved applying the proposed clearer demo errors, durable submission registry
and another broker walkthrough. Implementation remains separate from published tags.

Use standard-library SQLite, opt-in via Venue.enable_persistence(path), scoped to
native broker/environment/account. Commit claims before sending, restore retained
intents as unresolved, and require explicit broker read reconciliation. Fail closed
for new submissions after persistence errors. Do not claim distributed exactly-once
execution or automatic strategy recovery. Keep default in-memory behavior and legacy
IBKR state compatibility except that corrupt/save-failed state now raises.

Add Alpaca paper-only CLI and guide. No live flag, no automatic symbol/price choices,
no new broker trades. Print only locally authored refusal explanations.

Validation: reproduce restart/disk/SDK-failure bugs before fixes; test real SQLite,
process death and native adapter translation; full suites, Ruff, mypy, build/Twine,
clean wheel install and example help. Independent reviewer checks persistence and
paper command behavior. Fix important findings before publishing branches/PRs.

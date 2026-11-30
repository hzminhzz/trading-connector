# Agent ledger — trading-connector

Generated inventory for the compiled context layer. **Nothing in this file is a
deletion order.** Each entry is a candidate that needs the owner's decision, and
the method that produced it is stated so the next session can re-run it.

Refresh the atlas (authority map, module coverage, CLI, doc index):

```
uv run --frozen python scripts/aistudio/build_atlas.py     # or python3, stdlib only
```

Generate or refresh the agent skill:

```
PATH=$HOME/.hermes/node/bin:$PATH uv run --frozen python scripts/aistudio/pack.py --skill
```

## What the layer says

Provider transports and their verification stages (see atlas §1). The Propr REST/WS pair, native evidence contract, execution bridge, shadow broker, and the Bybit/Hyperliquid/MyFundedPerpetuals transports are the sanctioned paths.

## Inventory

| Measure | Value |
|---|---|
| Tracked files | 151 |
| Python files | 92 |
| Test files | 41 |
| Docs (`docs/**/*.md`) | 28 |
| Uncommitted (modified) | 10 |
| Uncommitted (untracked) | 43 |
| Byte-identical doc duplicates | 0 |

### Oldest docs (last touched)

| Doc | Last commit |
|---|---|
| `docs/DATA_CATALOG.md` | 2026-10-15 |
| `docs/README.md` | 2026-10-15 |
| `docs/ml4t-backtest/index.md` | 2026-10-15 |
| `docs/ml4t-backtest/risk-management.md` | 2026-10-15 |
| `docs/ml4t-backtest/strategies.md` | 2026-10-15 |
| `docs/ml4t-diagnostic/backtest-tearsheets.md` | 2026-10-15 |
| `docs/ml4t-diagnostic/index.md` | 2026-10-15 |
| `docs/ml4t-diagnostic/statistical-tests.md` | 2026-10-15 |
| `docs/ml4t-engineer/dataset-builder.md` | 2026-10-15 |
| `docs/ml4t-engineer/features.md` | 2026-10-15 |

Most recent: `docs/ml4t-live/user-guide/risk.md` 2026-10-15, `docs/architecture.md` 2026-11-06, `docs/PROVIDER-DRAFT-DISPOSITION-20261107.md` 2026-11-07

### Python files with no textual reference (1)

Provider modules are imported by dotted path, so the scan matched on module names, not filenames. A hit here is genuinely unreferenced textually — but the library is consumed from other repos, so a public name can be imported elsewhere.

| File |
|---|
| `deploy_portfolio_parallel.py` |

### Docs with no inbound reference (1)

Listed, not judged: a leaf acceptance record legitimately has no inbound link.

| Doc |
|---|
| `docs/DATA_CATALOG.md` |



## Kept on purpose

| Path | Why it stays |
|---|---|
| `connectors/*/examples/` | operator-facing read-only inspection and shadow drills; run by hand, so no in-repo caller |
| `connectors/propr/*.md` | RELEASE_REPORT, PRE_SHIP_AUDIT, TRANSPORT_HARDENING are acceptance evidence for the shipped transport |
| `docs/ml4t-*` | vendored upstream interface notes the bridge targets; check against the installed ml4t-live version before pruning |

## Uncommitted work

None — the tree is clean as of 2026-11-30. The 53 entries that were uncommitted
went in as reviewable commits: the Bybit fill-price fix, the credential-precedence
change isolated on its own (it needs a reviewer, not a rubber stamp), the
dependency/lockfile change, and the three provider drafts committed **as drafts**.
The disposition doc carries an addendum saying so; tracking a draft is not
accepting it.

## How this was measured

`git ls-files` for the tracked set; module references resolved by dotted module
name **and** the last two path segments, excluding self-references, so a normal
import counts; docs by file stem. Static analysis cannot see dynamic dispatch,
framework registration (`conftest.py`, pytest plugins), or a caller in a sibling
repo — which is exactly why the trading repos are not purged on its verdict.

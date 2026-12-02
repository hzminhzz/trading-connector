# Trading Connectors

Provider transports, native data normalization and optional framework bridges.
Strategies, portfolio selection and account finance belong to their consuming
applications. This remains a multi-provider library.

## Providers and authority

| Provider | Scope | Guide |
| --- | --- | --- |
| Propr | Native read-only evidence and synthetic shadow; remote mutations denied | [Provider](connectors/propr/README.md), [native evidence](connectors/propr/NATIVE_EVIDENCE.md), [operator runbook](connectors/propr/OPERATOR_RUNBOOK.md) |
| Bybit | Separate Demo read-only account observer, provider transport and optional ML4T bridge | [Provider](connectors/bybit/README.md), [order boundary](connectors/bybit/PLAN.md) |
| Hyperliquid | Independent provider and market-data integration | [Provider](connectors/hyperliquid/README.md) |
| MyFundedPerps | Beta REST reads, account/market streams and guarded standard order preparation | [Provider](connectors/myfundedperpetuals/README.md), [scope](connectors/myfundedperpetuals/PLAN.md) |
| Vanta | Account-bound REST reads and guarded order preparation; remote mutations denied | [Provider](connectors/vanta/README.md), [scope](connectors/vanta/PLAN.md) |

Existing explicit order-capable diagnostics do not grant permission to run them.
Reconciliation work defaults to SHADOW / NO_TRADE; do not submit orders, cancel
positions, change leverage or use account-wide actions without separate authority.
A named Beta or Demo environment is not sufficient proof of account permissions.

The official Propr SDK owns its endpoints. `propr_native_evidence_v1` preserves
provider identity, equity provenance and explicit UNKNOWN cash/history cutoff.
Do not manufacture cash as equity minus unrealized PnL or infer coherent history
from two matching REST snapshots.

Guardian in prop-production owns protected follower finance, risk permits and
durable production intents. It consumes native clients rather than connector-owned
ML4T journals. Standalone ML4T bridges remain separate optional consumers of the
installed `ml4t-live==0.2.0` protocol.

## Sizing boundary

Default copying uses signed `FIXED_K_NATIVE_QUANTITY`: k × selected leader
quantity × source mark gives notional, converted at the follower quote.
Leader whole-account NAV is optional. Follower equity/headroom, selected source
scope, causal clocks, reconciliation, provider constraints and the owning risk
authority remain mandatory. Explicit legacy NAV-relative sizing belongs to the
planner/research policy. A transport cannot pick k or grant risk authorization.

See [architecture](docs/architecture.md), [agent instructions](AGENTS.md) and the [2026-11-07 unfinished provider/account disposition](docs/PROVIDER-DRAFT-DISPOSITION-20261107.md). Optional local provider drafts are not active release dependencies.

## Development and verification

The reviewed source baseline is GitHub `main`; inspect the current default branch,
remote SHA, dirty files and active worktrees before changes. Preserve other sessions.
Private credentials, account responses, datasets and journals remain outside Git.
This source repository is public; the program's private data is not publishable.

The authoritative installed ML4T integration is in the operator's quant-research
environment. Inspect its actual protocol before modifying an adapter. Copies under
`docs/ml4t-live/` are reference material, not runtime source.

Python 3.14 is the default development and primary CI target (`.python-version`).
The package supports Python 3.13 and 3.14; 3.11 and 3.12 are retired. Retain
3.13 compatibility for Prop-Production's existing verification matrix. The
ML4T extra pins `ml4t-live==0.2.0` on both supported versions.

Use the committed uv lock. The dependency-light provider suite runs without
ML4T; the complete suite includes the optional ML4T/CCXT dependencies required
by Bybit and Hyperliquid tests.

```bash
uv sync --locked --extra test
uv run --locked --extra test python -m pytest -q connectors/propr/tests connectors/myfundedperpetuals/tests connectors/vanta/tests connectors/vest/tests
uv run --locked --extra test --extra ml4t python scripts/verify_types.py
uv run --locked --extra test --extra ml4t python -m pytest -q connectors scripts/test_verify_types.py
uv run --locked --extra test --extra ml4t ruff check connectors propr_sdk.py scripts/verify_types.py scripts/test_verify_types.py
uv run --locked --extra test --extra ml4t ruff check --select E9,F63,F7,F82 scripts deploy_*.py
uv build --offline
```

Repeat the test commands with `--python 3.13` for downstream compatibility.

Default tests use synthetic responses. Credential-dependent integration tests
remain skipped unless their separately authorized environment is supplied.
GitHub Actions runs the locked baseline and full suites on Python 3.14 and
3.13, plus the [complete locked ty gate](docs/PYTHON-TYPES.md), lint and the Python 3.14 package build. Record exact commit,
dependencies, pass/skip counts and build results. Cross-repository pins are owned by
`prop-production/src/prop_production/compatibility.json` and checked by its
`scripts/verify-local.sh all`; do not introduce another independent pin list.

Passing unit tests establishes deterministic engineering behavior. It does not
qualify provider semantics, executable follower PnL or trading authorization.

# Python verification

Python 3.14 is the primary development target. Python 3.13 remains supported for
the current Prop-Production compatibility matrix. Use the locked uv environment
and the pinned `ty==1.0.0` development dependency.

## Engineering gate

```bash
uv run --locked --extra test --extra ml4t python scripts/verify_types.py
uv run --locked --extra test --extra ml4t python -m pytest -q connectors scripts/test_verify_types.py
```

The same commands with `--python 3.13` verify the supported compatibility target.
The gate selects the actual interpreter minor, independently enumerates every
tracked and nonignored new Python/stub file, and requires the exact positive
indexed count. It rejects checker-version drift, missing or symlinked files,
diagnostics (including warnings), missing success evidence, and narrowed scope.
The receipt reports the checker version, Python target, file count and inventory
SHA-256. There are no configured source exclusions. Git-ignored tracked files
remain in scope; caches and installed environments are not owned source.

The coverage includes provider modules, tests, helper scripts, the SDK and all
five historical root deployment scripts. Type verification does not execute
deployment scripts, activate a broker or use account credentials.

Legacy `type: ignore` comments cannot suppress ty, and blanket `ty: ignore`
comments are errors. The only deliberate diagnostic-specific exceptions are:

- Four `invalid-await` exceptions for CCXT's generated synchronous annotations
  on the actual asynchronous Bybit REST endpoints, exercised by existing mocks.
- Four negative runtime fixtures: invalid fake venue, forbidden transport-policy
  constructor argument, invalid reconciler on a refused endpoint, and malformed
  Vanta cursor. These preserve the original refusal tests.

Historical research examples resolve their optional external modules at their
existing import boundaries. No retired research modules are restored or added
as dependencies; their unavailable integrations remain explicitly unqualified.
The optional ML4T bridge still requires the installed pinned extra; the
credential-free dependency-light suite remains a separate verification stage.

The regression suite exercises the actual locked checker against invalid
arguments, returns, optional values, assignments, protocols, dataclass and
TypedDict inputs, ineffective legacy ignores, blanket ignores, warnings, wrong
checker versions, and empty or narrowed inventories.

ty does not require every function to have complete annotations and cannot
prove arbitrary dynamic provider payloads, execution semantics or financial
correctness. Existing runtime guards, protocol and synthetic fault tests remain
authoritative. Passing this gate confers neither scientific qualification nor
permission to execute real orders.

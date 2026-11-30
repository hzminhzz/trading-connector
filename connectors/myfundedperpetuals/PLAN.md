# MyFundedPerps connector — current scope and release plan

## Scope

Beta developer API transport for a single explicitly selected challenge or
sandbox account. Provider docs: https://docs.myfundedperpetuals.com/quickstart
and https://docs.myfundedperpetuals.com/openapi.yaml.

Implemented: account/policy/market/quote reads, position/order/fill reads with
opaque cursor pagination, account stream with bounded REST reconciliation,
public market stream, and exact preparation plus pure response mapping for
market/limit orders, individual modify/cancel and individual position close.

Not implemented: advanced order types, attached exits, strategy parents,
isolated-margin changes, copy-group mutation, account-wide cancel/close, ML4T
bridge, production journals or intent IDs.

## Safety posture

- Mutations are denied at the HTTP transport boundary for live and test; no
  configuration flag, environment variable or injected transport can enable
  them. Enabling dispatch requires a separate reviewed change and explicit
  account/order authority.
- The configured account is mandatory. Provider data for another account is
  rejected rather than merged.
- Provider `balance`, `available_balance`, equity, margin, policy limits and
  unknown fields stay distinct. Missing marks leave mark-dependent fields null.
- Policy snapshots are advisory and reserve nothing; placement and settlement
  remain authoritative.
- Timeouts are unknown outcomes, never rejections. No automatic retry exists.
- No account-wide flattening or cancellation is exposed.

## Verification stages

1. Synthetic unit tests: `python -m pytest -q connectors/myfundedperpetuals/tests`.
2. Read-only credentialed inspection: `examples/read_only.py` with an explicitly
   supplied environment, key and account.
3. Sandbox stream observation with no order mutation.
4. Any real order dispatch is NO-GO pending separate authorization, account
   binding, risk ownership and reconciliation evidence.

Deterministic tests do not qualify provider semantics, executable follower PnL
or trading authorization.

## Open provider questions

- Quote `slippage_bps` is documented in prose but absent from the OpenAPI schema.
- Account stream availability contradicts one sentence in the market-streaming
  guide.
- `GET /v1/fills` returns order-shaped records; streamed fills carry a unique
  `id`.
- Market-order `expected_price` is required by the guide and quickstart but not
  by the OpenAPI `required` list; this connector requires it.

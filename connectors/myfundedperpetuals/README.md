# MyFundedPerps connector

Independent provider transport for the beta MyFundedPerps developer API. It owns
REST normalization, account and market streams, and the exact standard order
wire shapes. It does not own strategy, risk authorization, production intent
IDs or copy-trading configuration.

## Scope

- Reads: accounts, account risk snapshot, advisory trading policy, markets,
  execution quotes, open/closed positions, orders, fills.
- Streams: authenticated account events with bounded REST reconciliation, and
  the public market feed (ticks, books, trades, candles, market stats, provider
  status).
- Standard lifecycle: market and limit order preparation, individual modify and
  cancel, and individual full/partial position close.

Advanced order types, attached exits, TWAP/VWAP, scaled ladders, isolated-margin
changes, copy-group mutation, account-wide cancel-all and close-all are not
implemented.

## Identity and environments

`MyFundedPerpetualsConfig` requires an explicit environment, API key and
account ID. There is no ambient credential fallback and no automatic account
selection.

| Environment | Key prefix | REST host |
| --- | --- | --- |
| `live` | `fp_live_` | `https://developers.myfundedperpetuals.com` |
| `test` | `fp_test_` | `https://sandbox.myfundedperpetuals.com` |

A mismatched prefix fails before any I/O. The provider describes both
environments as paper execution over real market data; live keys still reach
challenge accounts and existing copy groups can propagate orders to followers.
Beta status is not trading authority.

## Mutation boundary

`place_order`, `close_position`, `modify_order` and `cancel_order` build and
validate the exact provider request, then raise `MutationDenied` before any
network call. A wrapping `httpx` transport also rejects every non-read method,
so an injected transport cannot bypass the denial. Response mapping is
available as pure functions (`interpret_order_response`,
`interpret_cancel_response`) for tests and for a later separately authorized
change. No mutation is retried automatically; an ambiguous transport failure is
reported as `AmbiguousOrderOutcome` with the original identifiers.

A cancel acknowledgement is not proof that the order did not fill. Only observed
provider state can establish that.

## Streams

`AccountStream` uses `wss://account-stream.myfundedperpetuals.com/v1/stream`
(live) or `/v1/sandbox/stream` (test) with the Bearer key on the upgrade. It
stores `stream_id`, `last_seq` and the last frame time, resumes with
`resume`/`last_seq`/`since` when available, and treats each snapshot as the
complete state of the configured account. Incomplete replay, sequence gaps,
missing snapshots, account removal and failed REST recovery leave state
explicitly uncertain; reconciliation reads open positions, working orders,
tracked unresolved orders and paginated fills.

`MarketStream` uses the public
`wss://api-stream.myfundedperpetuals.com/v1/market-data` socket. It accepts no
credential argument and sends no authorization header. Books are complete
snapshots and replace prior state; candles replace by provider/symbol/interval/
open time; market statistics are patches where an omitted field is preserved and
`null` clears it. There is no durable replay cursor, so a reconnect rebuilds
books and ticks from fresh snapshots and deduplicates trades by provider,
symbol and trade ID. Market trades are never treated as account fills. A
`draining` frame opens a replacement connection, resubscribes, waits for every
subscription's snapshot boundary, and only then closes the old socket. If the
replacement fails or times out, the old socket keeps serving and its state is
restored.

Account-stream close code `4001` (revoked or expired credential) stops without
retrying; `4008` (slow reader) discards the resume identity so the next
connection takes a fresh snapshot; other closes retry with bounded backoff.

## Known documentation disagreements

- Quote `slippage_bps` appears in the guides but not in the OpenAPI `Quote`
  schema; it is parsed as optional and raw payloads are retained.
- The market-streaming guide says private account streaming is unavailable,
  while the dedicated account-streaming guide and API capabilities document it.
  This connector implements the dedicated account-stream contract and marks its
  external availability unverified.
- `GET /v1/fills` returns order-shaped records. Streamed fills carry a unique
  `id`; the connector never invents a fill identity beyond the provider field.

## Verification

```bash
python -m pytest -q connectors/myfundedperpetuals/tests
python connectors/myfundedperpetuals/examples/read_only.py --help
```

Default tests use synthetic HTTP and WebSocket fixtures only. They prove
deterministic mapping and failure behavior, not provider compatibility or
trading permission.

## Official sources

- https://docs.myfundedperpetuals.com/quickstart.md
- https://docs.myfundedperpetuals.com/openapi.yaml
- https://docs.myfundedperpetuals.com/authentication.md
- https://docs.myfundedperpetuals.com/trading-with-api.md
- https://docs.myfundedperpetuals.com/trading-policy.md
- https://docs.myfundedperpetuals.com/idempotency.md
- https://docs.myfundedperpetuals.com/sandbox.md
- https://docs.myfundedperpetuals.com/errors-and-rate-limits.md
- https://docs.myfundedperpetuals.com/account-streaming.md
- https://docs.myfundedperpetuals.com/market-streaming.md

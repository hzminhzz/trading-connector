# Vanta connector: scope and release plan

## Scope

Provider-isolated transport for a single explicitly selected Vanta prop account.
Provider docs: <https://app.vantatrading.io/docs> and
<https://app.vantatrading.io/docs/openapi.json> (v1.5.1, 2026-10-27).

Implemented: HMAC-SHA256 request signing, account snapshot, open positions,
pending orders, trade history, paginated payouts, trade pairs, key details, and
exact preparation of `POST /api/v1/trading/orders` payloads.

Not implemented: order dispatch, sandbox environment, market data, streaming,
account administration, payouts requests, bulk flattening/cancellation,
copy/follower/mirror features, strategy, ML4T bridge, production journals or
intent IDs.

## Safety posture

- `place_order` raises `MutationDenied` before any network request, and the
  wrapping HTTP transport rejects every non-read method. No flag, environment
  variable or injected transport can enable dispatch.
- The configured account is mandatory. `get_account()` rejects a snapshot whose
  `accountId` differs; `get_key()` exposes the key's bound account and scopes.
- Order placement is not idempotent. Timeouts and transport failures are
  unknown outcomes; no automatic retry exists.
- `prepare_order` rejects unknown fields, because the provider silently drops
  them and would otherwise place a different order than requested.
- JSON numbers are `Decimal`; identifiers, timestamps and nullable/unknown
  fields are preserved. A 503 read is an outage, never a zeroed account.
- Third-party copy trading is prohibited by Vanta's FAQ and is not exposed.

## Verification stages

1. Synthetic unit tests: `python -m pytest -q connectors/vanta/tests`.
2. Read-only credentialed inspection with explicitly supplied key id, secret and
   account id, using only GET endpoints (`examples/read_only.py` loads repo-root
   `.env` with `override=False` while still requiring `--account-id`).
3. Order dispatch is NO-GO pending a separate reviewed change, explicit trading
   authority, account binding evidence and reconciliation ownership.

Deterministic tests do not qualify provider semantics, account eligibility or
trading authorization.

## Provider constraints and open questions

- No sandbox and no paper credentials: every key reaches the live bound account.
- No idempotency key; `409` is nonce replay protection, not order deduplication.
- Only payouts document pagination; other reads return their full current set.
  `GET /api/v1/trading/payouts` clamps `limit > 200` server-side while the client
  enforces `1 <= limit <= 200`.
- Response shapes are documented by example, not a strict schema; fields may be
  added without notice and unknown enum values must not crash a client.
- The provider ignores unrecognised request fields, so local rejection is the
  only reliable typo protection.
- No endpoint requires `trade:close`; `POST /api/v1/trading/orders` requires
  `trade:place` for all execution types.
- `403` covers personal limits (daily loss, max entries/day, max order size) and
  `Payment required`, in addition to `insufficient_scope` and account mismatch;
  `403` refusals count toward the 30-in-10-minute `429 too_many_failed_requests`
  cooldown. `502` indicates upstream trade-history errors.
- Account snapshot semantics (v1.5.0 and v1.5.1): `evaluation.title` ends in
  `"Classic"`; `proTrack.transitionEndsAtMs` applies as the latest transition end
  for offered promotions while automatic promotions start when flat or after 7
  days; `drawdownRules.dailyLoss.dayStartEquity` is start-of-day balance on
  standard accounts (`evaluation`, `funded`, `transition`) and start-of-day
  equity on Pro, Instant Funded, and Hyperliquid-linked accounts.
- `netQuantity` (`GET /api/v1/trading/positions`) and `order.quantity`
  (`POST /api/v1/trading/orders`) are signed (negative for `SHORT`, `null` =
  unknown).
- `FLAT_ALL` request preparation is supported for contract inspection only;
  every dispatch, including account-wide flattening, is denied. Its `order_uuid`
  selector is capped at 256 characters upstream (4 position IDs per batch
  recommended; client `_identifier` enforces `<= 256`).
- `LIMIT_EDIT` resting-limit editing by `order_uuid` is referenced in Vanta's
  Errors page while Placing Orders worked payloads only specify bracket editing
  (`bracket_orders`), so `prepare_order` keeps `LIMIT_EDIT` strict to the worked
  bracket payload.

## Official sources

- <https://app.vantatrading.io/docs/quickstart>
- <https://app.vantatrading.io/docs/authentication>
- <https://app.vantatrading.io/docs/endpoints>
- <https://app.vantatrading.io/docs/orders>
- <https://app.vantatrading.io/docs/errors>
- <https://app.vantatrading.io/docs/changelog>
- <https://www.vantatrading.io/faq>

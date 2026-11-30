# Vest connector

Read-only transport for the Vest Markets web session API. Vest has no public
trading API and no API key; the client uses the short-lived user JWT that the
Vest page holds in memory.

## Safety boundary

- Every trading mutation is refused at the HTTP transport boundary
  (`VestMutationDenied`) before a request is sent. The only POST allowed is
  `/v3/auth/account-token`, which mints a per-account read token.
- The token is only ever sent to `https://api-gateway.hz.vestmarkets.com`.
- With `account_id` configured, all-account reads (`/v3/accounts`,
  `/v3/positions/opened`, `/v3/positions/opened-orders`, active capital
  account) are filtered to that account; a row without an account id fails
  closed, and a per-call `account_id` that conflicts with the configured one is
  rejected before any request.
- Tokens are not persisted by this package; the caller supplies a
  `TokenSource` and owns its lifetime.
- Vest docs state API trading is unavailable on Funded Accounts, Evaluation and
  Live. Do not point dispatch at a Funded Account.

## Auth

Login is a wallet signature in the browser, and the access/refresh tokens are
memory-only in the page. A connector therefore needs a live token source: a
small extension/userscript bridge implementing `TokenSource`, or a manually
copied token via `VestConfig.user_token`. A browser profile alone is not
enough.

### Bridge

```bash
python -m connectors.vest.bridge          # prints port and key
```

Paste both into `connectors/vest/bridge.user.js`, load it in Tampermonkey or
Violentmonkey, then open the Vest tab. The script taps Vest's own
`Authorization` header and the `vest-session-sync` channel and posts the JWT to
the loopback bridge. It only reads requests to
`api-gateway.hz.vestmarkets.com` and only forwards an unexpired user JWT
(`userId` present, no `accountId`); account tokens and third-party bearers are
ignored. The bridge re-validates the same claims. Delivery is retried with
backoff until the bridge accepts the token or it expires. It binds `127.0.0.1`
only, requires the key, never logs or echoes the token, and keeps it in memory.

Then either run the example with `--bridge` (it starts the bridge itself) or
wire it in:

```python
from connectors.vest import VestClient, VestConfig
from connectors.vest.bridge import TokenBridge

bridge = TokenBridge().start()
async with VestClient(VestConfig(account_id), tokens=bridge) as client:
    ...
```

## Usage

```python
from connectors.vest import VestClient, VestConfig

async with VestClient(VestConfig(user_token, account_id)) as client:
    accounts = await client.get_accounts()
    positions = await client.get_positions()
    orders = await client.get_open_orders()
    trades = await client.get_history("trades", limit=50)
    info = await client.get_exchange_info()
```

`examples/read_only.py` prints accounts, positions, resting orders and market
count from `VEST_USER_TOKEN` / `VEST_ACCOUNT_ID`.

## Implemented reads

`/v3/accounts`, `/v3/capital/accounts/active`, `/v3/positions`,
`/v3/positions/opened`, `/v3/positions/opened-orders`, `/v3/exchangeInfo`,
`/v3/history/{orders,trades,funding,deposits,withdrawals,payouts}` (cursor
paged), and `POST /v3/auth/account-token`.

Not implemented: order dispatch, TP/SL mutation, private WebSocket, payouts,
transfers, ML4T bridge, journals.

## Tests

```bash
python -m pytest -q connectors/vest/tests
```

Synthetic `httpx.MockTransport` only; no credentials are required or used.

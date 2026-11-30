# Vest connector — feasibility and scope

Investigated 2026-11-11 against `ax4p/better-vest` 9.6.3 (commit `4776a48`),
the `next.vestmarkets.com` web bundle, and Vest's public docs. This is a scope
document, not an accepted provider. It does not authorize order dispatch.

## Verdict

A transport connector is buildable, but not as a normal API-key integration.
Vest has no public trading API and no API key: the web app authenticates with a
wallet signature and then calls an undocumented REST/WS gateway with short-lived
bearer JWTs. The extension is proof that those endpoints accept ordinary HTTP
requests carrying a token; it trades multiple accounts from one browser tab.

The hard part is authentication, not transport. Login is EIP-712 wallet
signature (`/v3/auth/challenge` + `/v3/auth/register`). Tokens are **not**
persisted: `localStorage["vest-auth-session"]` holds only
`{refreshTokenId, accessTokenExpiresAt, refreshTokenExpiresAt, rememberMe,
deviceKeyId}`, while the access and refresh tokens live in the page's in-memory
auth store. `localStorage["vest-account"]` persists only
`{id, address, registeredAt, authParams}`. Refresh
(`POST /v3/auth/refresh`) may require an ECDSA P-256 `deviceSignature` produced
by a non-extractable CryptoKey in IndexedDB. A connector therefore cannot
authenticate from a profile file: it needs a live page to capture the token
(XHR/WS tap or `vest-session-sync` BroadcastChannel) and to renew it, i.e. a
small extension/userscript bridge or a persistent browser context kept open.

## Provider constraint (blocking for funded accounts)

Vest docs, "Requirements & limits": **"API trading is not currently available
on any Funded Account, in the Evaluation Phase or Live."** The FAQ allows
scalping, news and high-frequency trading, and the ToS prohibits manipulation
and coordinated abuse, not automated order placement. Still, driving the web
session API on a Funded Account is outside the sanctioned API and carries
account-closure risk. Target the Primary account for any live work; treat
Funded accounts as read-only evidence.

Better Vest is proprietary (read-only licence). Use it as behavioral evidence,
never copy its code.

### Terms reading (not legal advice)

Better Vest's own position is that "Vest's terms don't mention browser
extensions or copy trading. The automation they rule out is manipulation", and
that it places orders "from your own Vest tab", with "nothing on a server".
That is accurate for the text: neither the Exchange ToS nor the Program Terms
contain a no-bots, no-automation or no-API clause.

Relevant clauses:

- Exchange ToS §5: prohibited uses are interference, detrimental conduct,
  security compromise, VPN/anonymization to circumvent restrictions, and
  breach of the agreement. No automated-access clause.
- Program Terms: same shape, plus `(l)` manipulation via "bots, entities under
  your control", `(m)` exploiting latency or technical errors, and `(o)` VPN or
  anonymization tools used to circumvent restrictions.
- Program Terms define "Program Rules" as product-specific eligibility, fee,
  simulation, risk, conduct and compensation rules "incorporated into this
  Agreement". Whether the docs page is part of those rules, and whether an
  availability statement counts as a conduct rule, is not established.
- Docs: **"API trading is not currently available on any Funded Account, in the
  Evaluation Phase or Live."** That describes availability, not a prohibition.
  Using the web-session API there is unsupported, not a proven ToS breach.
- Exchange ToS IP clause bars reverse engineering or access "in order to build
  a competitive product or service"; a personal connector is not that, but the
  clause is broad.

Our design is not the same as Better Vest's: it calls the gateway from a
server, not from the Vest tab. That removes the "nothing runs on a server"
defence and, on Funded Accounts, uses the API path the docs say is unavailable.
A VPS in another jurisdiction can also engage the VPN/anonymization clause.
Primary-account reads are the lowest-risk scope; funded-account dispatch is not
supported by the docs. Permission is unresolved: written confirmation from
Vest is required before any dispatch.

## Verified API surface

Base `https://api-gateway.hz.vestmarkets.com`. `Authorization: Bearer <token>`,
`content-type: application/json`. Observed `x-ratelimit-limit: 200` per minute.
Account scoping is carried by the token, not a header: a user token has
`userId` and no `accountId`; an account token is minted per account.

Auth:
- `POST /v3/auth/account-token` `{accountId}` with the user token →
  `{accessToken, accessExpiresAtMs, ...}`.
- `POST /v3/auth/refresh` `{refreshToken, requestId, deviceSignature?}`.
- `POST /v3/auth/challenge`, `POST /v3/auth/register`, `POST /v3/auth/logout`,
  `GET /v3/auth/2fa`.

Reads:
- `GET /v3/accounts?active=true&limit=500` → `{accounts:[{account_id,
  account_type, amount, balance_version, updated_at}]}`.
- `GET /v3/capital/accounts/active` → active account with prices and positions.
- `GET /v3/positions?account_id=&limit=&offset=` → camelCase positions
  (`positionId, symbol, side LONG|SHORT, quantity, leverage, openPrice, pnl,
  funding, fee, collateral, takeProfits[], stopLosses[], openDate, closeDate,
  closeReason`).
- `GET /v3/positions/opened` → every account's open positions, rows carry
  `account_id`.
- `GET /v3/positions/opened-orders` → resting orders, rows carry `account_id`.
- `GET /v3/exchangeInfo` → 64 symbols with `sizeDecimals`, `priceDecimals`,
  `tickSizes`, `minTickSize`, `initMarginRatio`, `maintMarginRatio`,
  `takerFee`, `makerFee`, `tradingStatus`.
- `GET /v3/exchangeInfo/leverageLimits`.
- `GET /v3/history/{orders|trades|funding}` (account-scoped) and
  `{deposits|withdrawals|payouts}` (user-scoped); params `sort_by, sort_dir,
  account_id, from, to, limit, cursor`; `/v3/history/{resource}/export` returns
  CSV.
- `GET /v3/capital/accounts/history`, `/v3/capital/withdrawals`,
  `/v3/capital/plans`.

Writes (account token):
- `POST /v3/positions/open`
  `{orderType, leverage, side, symbol, quantity, timeInForce, takeProfits[],
  stopLosses[], price?}`.
- `POST /v3/positions/append`
  `{symbol, positionId, orderType, quantity, leverage, isBuy, timeInForce,
  price?}`.
- `POST /v3/positions/reduce`
  `{positionId, orderType, quantity, timeInForce, reduceOnly, price?,
  leverage?}`; the app also sends `symbol`.
- `POST /v3/positions/close`
  `{symbol, positionId, orderType, limitPrice?, leverage?}`.
- `POST /v3/positions/cancel-order` `{orderId}`.
- `PUT /v3/positions/take-profit|stop-loss`
  `{positionId, executionType, triggerPrice, limitPrice?, quantity?,
  takeProfitId|stopLossId}`. The extension additionally uses `POST` to add and
  `DELETE` to remove; not confirmed against the app bundle.
- Responses carry `{orderId, positionId, commandId}`.
- TP/SL legs: `{executionType: market|limit, triggerPrice, limitPrice?,
  quantity?}`.
- `orderType`: `market|limit`; `timeInForce`: `GTC|IOC|FOK|ALO`; order `side`:
  `buy|sell`; position `side`: `LONG|SHORT`.
- Display→API symbols: `NQ-PERP`→`NDX-USD-PERP`, `ES-PERP`→`SPX-USD-PERP`.

Streams:
- Public `wss://ws.hz.vestmarkets.com/ws?version=1.0&xwebsocketserver=restserver0`;
  `{method: SUBSCRIBE|UNSUBSCRIBE|PING, params:["SYM@trades","SYM@ticker",
  "SYM@depth"], id}`.
- Private `wss://ws.hz.vestmarkets.com/ws/private`. The app opens it with
  subprotocols `["vest.v1", userToken]` and then sends
  `{method:"AUTH", params:[userToken], id}`. Whether the server requires both,
  and the subscription/replay semantics, are unverified. Frames are
  `{channel, data}` for `account_state, positions, orders, balances,
  capital_account, profit_withdrawal, command_events, withdraw, deposit,
  vest_events`; data carries `account_id`, `account_seq`, `event_id`. Close
  1008 with `access token expired|session ended` → refresh and reconnect.

## Module

`connectors/vest/` is implemented for read-only evidence: `config.py` (api
base, explicit account id, optional user token), `auth.py` (`TokenSource` and
`StaticToken`), `bridge.py` (loopback token receiver), `bridge.user.js`
(userscript that taps Vest's own Authorization header), `client.py` (reads;
mutation denied at the transport boundary), `examples/read_only.py`, `tests/`
with synthetic fixtures. Not implemented: order dispatch, TP/SL mutation,
private WebSocket, ML4T bridge, journals, Guardian intent IDs.

Ordering: read-only evidence first (`accounts`, `positions`, `opened-orders`,
`history`, `exchangeInfo`), then shadow evaluation, then a separate reviewed
change for dispatch. `idempotency-key` is sent by the extension but is not in
the app bundle and is unverified server-side: treat timeouts as unknown
outcomes and reconcile from positions plus order history.

## Runtime dependency

Auth needs a browser sidecar: a Chromium process on `next.vestmarkets.com`,
plus `TokenBridge` on the same host. Vest tokens are memory-only and
short-lived, so the page must stay open; a closed tab, logout or a Vest deploy
stops new tokens. `TokenBridge` fails closed on a missing or expired token, and
the connector raises `VestError` before any request. The bridge binds loopback
only, so a strategy host other than the browser host needs a relay.

Headless on a VPS is plausible but unverified. The userscript path needs
extension support, which is unreliable in headless Chrome. A Playwright
persistent context reading the `Authorization` header from requests to
`api-gateway.hz.vestmarkets.com` via `page.on("request")` would avoid the
extension, page injection and CORS, but that listener has not been run against
an authenticated Vest session.

Login is Privy with `google`, `email` and `wallet` methods. The first sign-in
needs a human or an automated OTP/OAuth flow. A persistent profile is expected
to re-auth through the embedded wallet when the app auto-signs, but that is
unverified. The page loads FingerprintJS, so a stock headless Chromium may be
flagged; a real Chrome binary with `--headless=new` or headful Xvfb is the
fallback.

Unverified headless steps, in order:

1. Reach an authenticated Vest page in headless Chrome (fresh profile and
   reused profile).
2. Capture a user JWT from `page.on("request")` and have `TokenBridge` accept
   it.
3. See the token refresh without interaction while the page stays open.
4. Restart the browser and confirm it re-auths from the persistent profile.
5. Confirm FingerprintJS does not block login or the gateway calls.

Dispatch is not implemented: this sidecar currently enables reads only.

## Open questions

- Whether `deviceKeyId` is always bound; if not, refresh works without a device
  signature.
- How long a captured user token stays valid, and whether the bridge must stay
  open for the whole session (tokens are memory-only in the page).
- Whether the private socket requires the subprotocol token, the AUTH message,
  or both, and what it replays after reconnect.
- Whether the gateway enforces `Origin`/`Referer` or browser fingerprints on
  mutations.
- Whether `/v3/auth/account-token` minting is rate-limited per user token.
- Whether `POST`/`DELETE` on the TP/SL paths are supported or only `PUT`.
- Whether `idempotency-key` is honored.
- Account-token TTL in practice (`accessExpiresAtMs` is server-supplied).

## Verification stages

1. Synthetic unit tests: `python -m pytest -q connectors/vest/tests`.
2. Public live check (no credentials): `/v3/exchangeInfo` returns 64 symbols,
   and `/v3/accounts` maps 401 code 1002 to `VestAuthenticationError`.
3. Read-only credentialed check against the Primary account only: accounts,
   positions, open orders, one history page, exchangeInfo.
4. Private WS: AUTH accepted, one `account_state` frame, clean reconnect after
   token refresh.
5. Dispatch is NO-GO pending the provider gate, explicit authority, and a
   written answer from Vest support on API use.

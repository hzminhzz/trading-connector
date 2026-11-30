import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from connectors.vest import VestClient, VestConfig
from connectors.vest.client import (
    VestAccountScopeError,
    VestAuthenticationError,
    VestMutationDenied,
    VestRateLimitError,
    VestResponseError,
    VestServerError,
)

TOKEN = "header.payload.signature"
ACCOUNT = "acc-1"


def run(coro):
    return asyncio.run(coro)


def client_with(handler, *, account_id=ACCOUNT):
    return VestClient(
        VestConfig(TOKEN, account_id), transport=httpx.MockTransport(handler)
    )


def ok(data):
    return httpx.Response(200, content=json.dumps(data).encode())


def test_config_rejects_blank_token():
    with pytest.raises(ValueError):
        VestConfig("  ")
    with pytest.raises(ValueError):
        VestConfig("bad token")


def test_accounts_sends_bearer_and_parses():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        return ok({"accounts": [{"account_id": ACCOUNT, "account_type": "default"}]})

    accounts = run(client_with(handler).get_accounts())
    assert accounts == [{"account_id": ACCOUNT, "account_type": "default"}]
    assert seen["auth"] == f"Bearer {TOKEN}"
    assert "active=true" in seen["url"] and "limit=500" in seen["url"]


def test_positions_requires_account():
    client = VestClient(VestConfig(TOKEN), transport=httpx.MockTransport(ok))
    with pytest.raises(ValueError, match="account_id required"):
        run(client.get_positions())


def test_positions_scope_mismatch_rejected():
    def handler(request):
        return ok({"positions": [{"positionId": "p1", "account_id": "other"}], "total": 1})

    with pytest.raises(VestAccountScopeError):
        run(client_with(handler).get_positions())


def test_open_positions_and_orders():
    def handler(request):
        if request.url.path == "/v3/positions/opened":
            return ok({"positions": [{"positionId": "p1", "account_id": ACCOUNT}]})
        return ok({"orders": [{"order_id": "o1", "account_id": ACCOUNT}]})

    client = client_with(handler)
    assert run(client.get_open_positions())[0]["positionId"] == "p1"
    assert run(client.get_open_orders())[0]["order_id"] == "o1"


def test_exchange_info_returns_symbols():
    def handler(request):
        return ok({"symbols": [{"symbol": "AAPL-USD-PERP"}], "exchange": {}, "system": {}})

    info = run(client_with(handler).get_exchange_info())
    assert info["symbols"][0]["symbol"] == "AAPL-USD-PERP"


def test_history_maps_params_and_filters():
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return ok({"items": [{"id": "t1", "account_id": ACCOUNT}], "next": "c2"})

    page = run(
        client_with(handler).get_history(
            "trades",
            limit=25,
            cursor="c1",
            from_ts=1000,
            to_ts=2000,
            sort_by="executed_at",
            sort_dir="desc",
            filters={"symbol": ["AAPL-USD-PERP", "NDX-USD-PERP"]},
        )
    )
    assert page["next"] == "c2"
    assert seen["params"] == {
        "sort_by": "executed_at",
        "sort_dir": "desc",
        "account_id": ACCOUNT,
        "from": "1000",
        "to": "2000",
        "limit": "25",
        "cursor": "c1",
        "symbol": "AAPL-USD-PERP,NDX-USD-PERP",
    }


def test_history_rejects_unknown_resource():
    with pytest.raises(ValueError, match="unknown history resource"):
        run(client_with(ok).get_history("balances"))


def test_mint_account_token_posts_and_caches():
    seen = {}

    def handler(request):
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return ok({"accessToken": "acc-token", "accessExpiresAtMs": 123})

    client = client_with(handler)
    data = run(client.mint_account_token(ACCOUNT))
    assert data["accessToken"] == "acc-token"
    assert client.account_token(ACCOUNT) == "acc-token"
    assert seen == {
        "method": "POST",
        "path": "/v3/auth/account-token",
        "body": {"accountId": ACCOUNT},
    }


def test_mutation_denied_before_network():
    def handler(request):
        raise AssertionError("network must not be reached")

    client = client_with(handler)
    with pytest.raises(VestMutationDenied):
        run(client._request("POST", "/v3/positions/open", body={}))
    with pytest.raises(VestMutationDenied):
        run(client._http.post("/v3/positions/open", json={}))


def test_error_mapping():
    def handler_for(status, payload):
        def handler(request):
            return httpx.Response(status, content=json.dumps(payload).encode())

        return handler

    with pytest.raises(VestAuthenticationError):
        run(client_with(handler_for(401, {"code": 1002, "msg": "Missing authentication token"})).get_accounts())
    with pytest.raises(VestAuthenticationError):
        run(client_with(handler_for(400, {"code": 1002, "msg": "bad token"})).get_accounts())
    with pytest.raises(VestRateLimitError):
        run(client_with(handler_for(429, {"code": 1003, "msg": "too many"})).get_accounts())
    with pytest.raises(VestServerError):
        run(client_with(handler_for(502, {})).get_accounts())


def test_invalid_json_is_response_error():
    def handler(request):
        return httpx.Response(200, content=b"not json")

    with pytest.raises(VestResponseError):
        run(client_with(handler).get_accounts())


def test_json_numbers_parse_as_decimal_not_float():
    def handler(request):
        return httpx.Response(200, content=b'{"accounts": [], "fee": 0.1}')

    data = run(client_with(handler)._request("GET", "/v3/accounts"))
    assert data["fee"] == Decimal("0.1")
    assert not isinstance(data["fee"], float)


def test_accounts_filters_to_configured_account():
    def handler(request):
        return ok(
            {
                "accounts": [
                    {"account_id": "other"},
                    {"account_id": ACCOUNT},
                ]
            }
        )

    accounts = run(client_with(handler).get_accounts())
    assert [row["account_id"] for row in accounts] == [ACCOUNT]


def test_accounts_rejects_missing_configured_account():
    def handler(request):
        return ok({"accounts": [{"account_id": "other"}]})

    with pytest.raises(VestAccountScopeError, match="not present"):
        run(client_with(handler).get_accounts())


def test_open_positions_filter_to_configured_account():
    def handler(request):
        return ok(
            {
                "positions": [
                    {"positionId": "p1", "account_id": "other"},
                    {"positionId": "p2", "account_id": ACCOUNT},
                ]
            }
        )

    positions = run(client_with(handler).get_open_positions())
    assert [row["positionId"] for row in positions] == ["p2"]


def test_open_positions_without_configured_account_returns_all():
    def handler(request):
        return ok(
            {
                "positions": [
                    {"positionId": "p1", "account_id": "a"},
                    {"positionId": "p2", "account_id": "b"},
                ]
            }
        )

    positions = run(client_with(handler, account_id=None).get_open_positions())
    assert len(positions) == 2


def test_open_positions_fail_closed_on_missing_account_id():
    def handler(request):
        return ok({"positions": [{"positionId": "p1"}]})

    with pytest.raises(VestAccountScopeError, match="no account id"):
        run(client_with(handler).get_open_positions())


def test_open_orders_filter_and_fail_closed():
    def handler(request):
        return ok({"orders": [{"order_id": "o1", "account_id": "other"}]})

    assert run(client_with(handler).get_open_orders()) == []

    def missing(request):
        return ok({"orders": [{"order_id": "o1"}]})

    with pytest.raises(VestAccountScopeError, match="no account id"):
        run(client_with(missing).get_open_orders())


def test_active_capital_account_filters_to_configured():
    def handler(request):
        return ok(
            {
                "accounts": [
                    {"accountId": "other", "balance": "1"},
                    {"accountId": ACCOUNT, "balance": "2"},
                ]
            }
        )

    data = run(client_with(handler).get_active_capital_account())
    assert [row["accountId"] for row in data["accounts"]] == [ACCOUNT]


def test_override_conflict_rejected_before_request():
    def handler(request):
        raise AssertionError("network must not be reached")

    client = client_with(handler)
    with pytest.raises(VestAccountScopeError, match="override"):
        run(client.get_positions("other"))
    with pytest.raises(VestAccountScopeError, match="override"):
        run(client.get_history("trades", account_id="other"))
    with pytest.raises(VestAccountScopeError, match="override"):
        run(client.mint_account_token("other"))


def test_user_scoped_history_is_not_scope_checked():
    def handler(request):
        return ok({"items": [{"id": "x", "account_id": "other"}], "next": None})

    page = run(client_with(handler).get_history("payouts"))
    assert page["items"][0]["account_id"] == "other"


def test_account_scoped_history_is_scope_checked():
    def handler(request):
        return ok({"items": [{"id": "x", "account_id": "other"}], "next": None})

    with pytest.raises(VestAccountScopeError):
        run(client_with(handler).get_history("trades"))


def test_history_rejects_reserved_filter_keys_before_request():
    def handler(request):
        raise AssertionError("network must not be reached")

    client = client_with(handler)
    for key in ("account_id", "limit", "cursor", "from", "to", "sort_by", "sort_dir"):
        with pytest.raises(ValueError, match="reserved keys"):
            run(client.get_history("trades", filters={key: "other"}))


def test_config_allows_no_static_token():
    assert VestConfig().user_token is None


def test_client_requires_token_or_source():
    with pytest.raises(ValueError, match="user_token or a TokenSource"):
        VestClient(VestConfig())


def test_client_accepts_token_source():
    from connectors.vest import StaticToken

    client = VestClient(
        VestConfig(),
        tokens=StaticToken(TOKEN),
        transport=httpx.MockTransport(lambda request: ok({"symbols": []})),
    )
    assert run(client.get_exchange_info()) == {"symbols": []}

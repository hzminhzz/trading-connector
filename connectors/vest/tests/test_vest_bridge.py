import base64
import json
import time

import httpx
import pytest

from connectors.vest.bridge import TokenBridge, is_user_token
from connectors.vest.client import VestError

KEY = "bridge-key"


def jwt(claims):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


TOKEN = jwt({"userId": "u1", "exp": int(time.time()) + 3600})


@pytest.fixture()
def bridge():
    server = TokenBridge(port=0, key=KEY).start()
    yield server
    server.stop()


def post(bridge, token=TOKEN, key=KEY):
    return httpx.post(
        f"http://127.0.0.1:{bridge.port}/token",
        json={"token": token},
        headers={"X-Bridge-Key": key},
        timeout=5,
    )


def test_bridge_accepts_token_with_key(bridge):
    assert bridge.has_token() is False
    response = post(bridge)
    assert response.status_code == 200
    assert bridge.user_token() == TOKEN
    assert TOKEN not in response.text


def test_bridge_rejects_wrong_key(bridge):
    response = post(bridge, key="wrong")
    assert response.status_code == 403
    assert bridge.has_token() is False
    with pytest.raises(VestError, match="no unexpired Vest token"):
        bridge.user_token()


def test_bridge_rejects_missing_token(bridge):
    response = post(bridge, token="")
    assert response.status_code == 400
    assert bridge.has_token() is False


def test_bridge_health_reports_token_presence(bridge):
    before = httpx.get(f"http://127.0.0.1:{bridge.port}/health", timeout=5)
    assert before.json() == {"ok": True, "has_token": False}
    post(bridge)
    after = httpx.get(f"http://127.0.0.1:{bridge.port}/health", timeout=5)
    assert after.json() == {"ok": True, "has_token": True}
    assert TOKEN not in after.text


def test_bridge_rejects_account_token(bridge):
    account = jwt({"userId": "u1", "accountId": "acc-1", "exp": int(time.time()) + 3600})
    response = post(bridge, token=account)
    assert response.status_code == 400
    assert bridge.has_token() is False


def test_bridge_rejects_expired_and_unscoped_tokens(bridge):
    expired = jwt({"userId": "u1", "exp": int(time.time()) - 1})
    assert post(bridge, token=expired).status_code == 400
    no_user = jwt({"exp": int(time.time()) + 3600})
    assert post(bridge, token=no_user).status_code == 400
    assert post(bridge, token="not-a-jwt").status_code == 400
    assert bridge.has_token() is False


def test_is_user_token_claims():
    assert is_user_token(TOKEN)
    assert not is_user_token(jwt({"userId": "u1", "accountId": "a", "exp": int(time.time()) + 60}))
    assert not is_user_token(jwt({"userId": "u1", "exp": int(time.time()) - 60}))
    assert not is_user_token(jwt({"userId": "", "exp": int(time.time()) + 60}))


def test_bridge_fails_closed_on_expired_cached_token(bridge):
    bridge.set_token(jwt({"userId": "u1", "exp": int(time.time()) - 1}))
    assert bridge.has_token() is False
    with pytest.raises(VestError, match="no unexpired Vest token"):
        bridge.user_token()


def test_bridge_refuses_non_loopback_bind():
    with pytest.raises(ValueError, match="loopback"):
        TokenBridge(host="0.0.0.0")

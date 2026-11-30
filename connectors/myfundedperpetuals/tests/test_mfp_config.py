import pytest

from connectors.myfundedperpetuals.config import (
    MARKET_STREAM_URL,
    Environment,
    MyFundedPerpetualsConfig,
)


def test_live_and_test_endpoints_are_isolated():
    live = MyFundedPerpetualsConfig(Environment.LIVE, "fp_live_key", "acct-1")
    test = MyFundedPerpetualsConfig(Environment.TEST, "fp_test_key", "acct-2")
    assert live.base_url == "https://developers.myfundedperpetuals.com"
    assert live.account_stream_url == "wss://account-stream.myfundedperpetuals.com/v1/stream"
    assert test.base_url == "https://sandbox.myfundedperpetuals.com"
    assert test.account_stream_url == (
        "wss://account-stream.myfundedperpetuals.com/v1/sandbox/stream"
    )
    assert live.market_stream_url == test.market_stream_url == MARKET_STREAM_URL


@pytest.mark.parametrize(
    ("environment", "key"),
    [
        (Environment.LIVE, "fp_test_key"),
        (Environment.TEST, "fp_live_key"),
        (Environment.LIVE, "pk_live_key"),
    ],
)
def test_key_prefix_must_match_environment(environment, key):
    with pytest.raises(ValueError, match="requires a"):
        MyFundedPerpetualsConfig(environment, key, "acct-1")


def test_explicit_account_identity_required():
    with pytest.raises(ValueError, match="account identity"):
        MyFundedPerpetualsConfig(Environment.LIVE, "fp_live_key", "   ")


def test_secret_is_not_in_repr():
    config = MyFundedPerpetualsConfig(Environment.LIVE, "fp_live_super_secret", "acct-1")
    assert "fp_live_super_secret" not in repr(config)

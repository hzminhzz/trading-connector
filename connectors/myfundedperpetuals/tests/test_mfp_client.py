import asyncio
from decimal import Decimal

import httpx
import pytest

from connectors.myfundedperpetuals.client import (
    MUTATION_DENIED,
    MyFundedPerpetualsClient,
    ambiguous_mutation_outcome,
)
from connectors.myfundedperpetuals.config import Environment, MyFundedPerpetualsConfig
from connectors.myfundedperpetuals.models import (
    AccountScopeError,
    serialize_body,
    AmbiguousOrderOutcome,
    ConflictError,
    MutationDenied,
    MyFundedPerpetualsError,
    Order,
    TradeRejectedError,
)
from connectors.myfundedperpetuals.tests.fixtures import (
    ACCOUNT,
    OTHER_ACCOUNT,
    account_payload,
    market_payload,
    order_payload,
    quote_payload,
)


def config(environment: Environment = Environment.LIVE) -> MyFundedPerpetualsConfig:
    key = "fp_live_dummy" if environment is Environment.LIVE else "fp_test_dummy"
    return MyFundedPerpetualsConfig(environment, key, ACCOUNT)


def run(coro):
    return asyncio.run(coro)


def client_with(handler, environment: Environment = Environment.LIVE):
    return MyFundedPerpetualsClient(
        config(environment), transport=httpx.MockTransport(handler)
    )


def test_market_id_pipe_is_percent_encoded():
    seen = {}

    def handler(request):
        seen["raw_path"] = request.url.raw_path
        return httpx.Response(200, json={"data": quote_payload()})

    async def scenario():
        client = client_with(handler)
        try:
            quote = await client.get_quote("binance|BTCUSDT")
            assert quote.mid == Decimal("118000")
        finally:
            await client.close()

    run(scenario())
    assert b"binance%7CBTCUSDT" in seen["raw_path"]


def test_quote_requires_side_and_size_together():
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, json={"data": quote_payload()})

    async def scenario():
        client = client_with(handler)
        try:
            with pytest.raises(ValueError, match="together"):
                await client.get_quote("binance|BTCUSDT", side="buy")
            with pytest.raises(ValueError, match="together"):
                await client.get_quote("binance|BTCUSDT", size=Decimal("1"))
            assert calls == []
        finally:
            await client.close()

    run(scenario())


def test_provider_numbers_parse_without_binary_rounding():
    raw = (
        b'{"data":{"status":"ok","market_id":"m","provider":"p","symbol":"S",'
        b'"coin":"C","bid":0.123456789012345678,"ask":1.000000000000000001,'
        b'"mid":2.5,"time":1}}'
    )

    def handler(request):
        return httpx.Response(200, content=raw)

    async def scenario():
        client = client_with(handler)
        try:
            quote = await client.get_quote("m")
            assert quote.bid == Decimal("0.123456789012345678")
            assert quote.ask == Decimal("1.000000000000000001")
        finally:
            await client.close()

    run(scenario())


def test_mutation_serialization_keeps_exact_decimal_tokens():
    async def scenario():
        client = client_with(lambda request: httpx.Response(200, json={}))
        try:
            prepared = client.prepare_order(
                client_order_id="c-4",
                idempotency_key="k-4",
                market_id="binance|BTCUSDT",
                side="buy",
                size=Decimal("0.000000000000000001"),
                leverage=Decimal("2"),
                margin_mode="cross",
                expected_price=Decimal("118000.123456789012345678"),
            )
            body_json = prepared.body_json
            assert body_json is not None
            assert '"size":0.000000000000000001' in body_json
            assert '"expected_price":118000.123456789012345678' in body_json
            with pytest.raises(TypeError, match="Binary float"):
                serialize_body({"size": 0.1})
        finally:
            await client.close()

    run(scenario())


def test_quote_slippage_is_optional():
    payloads = [quote_payload(slippage_bps=12.5), quote_payload()]

    def handler(request):
        return httpx.Response(200, json={"data": payloads.pop(0)})

    async def scenario():
        client = client_with(handler)
        try:
            present = await client.get_quote("binance|BTCUSDT")
            absent = await client.get_quote("binance|BTCUSDT")
            assert present.slippage_bps == Decimal("12.5")
            assert absent.slippage_bps is None
        finally:
            await client.close()

    run(scenario())


def test_market_and_order_decimals_are_lossless():
    def handler(request):
        if request.url.path == "/v1/markets":
            return httpx.Response(200, json={"data": [market_payload()]})
        return httpx.Response(200, json={"data": [order_payload()]})

    async def scenario():
        client = client_with(handler)
        try:
            market = (await client.list_markets())[0]
            assert market.tick_size == Decimal("0.00000001")
            assert market.size_step == Decimal("0.001")
            order = (await client.list_orders()).items[0]
            assert order.size == Decimal("0.001")
            assert order.raw["id"] == "ord-1"
        finally:
            await client.close()

    run(scenario())


def test_incomplete_marks_leave_mark_values_unknown():
    payload = account_payload(
        risk={
            "observed_at": 1,
            "marks_complete": False,
            "missing_markets": ["binance|BTCUSDT"],
            "equity": None,
            "unrealized_pnl": None,
            "margin_used": 1000,
            "available_balance": 99000,
            "gross_exposure": None,
            "daily_loss_floor": None,
            "max_drawdown_floor": None,
            "daily_loss_room": None,
            "max_drawdown_room": None,
            "remaining_profit": 750,
            "remaining_profit_equity": None,
            "requirements": {},
        }
    )

    def handler(request):
        return httpx.Response(200, json={"data": payload})

    async def scenario():
        client = client_with(handler)
        try:
            account = await client.get_account()
            assert account.risk is not None
            assert account.risk.marks_complete is False
            assert account.risk.missing_markets == ("binance|BTCUSDT",)
            assert account.risk.equity is None
            assert account.risk.remaining_profit == Decimal("750")
        finally:
            await client.close()

    run(scenario())


def test_foreign_account_response_is_rejected():
    def handler(request):
        return httpx.Response(200, json={"data": account_payload(OTHER_ACCOUNT)})

    async def scenario():
        client = client_with(handler)
        try:
            with pytest.raises(AccountScopeError):
                await client.get_account()
        finally:
            await client.close()

    run(scenario())


def test_error_envelope_preserves_evidence_without_body_leak():
    def handler(request):
        return httpx.Response(
            422,
            json={
                "error": {
                    "code": "rule_violation",
                    "message": "order rejected",
                    "request_id": "req-1",
                    "rule_id": "hourly-open-notional",
                    "details": {"availableUsd": 10, "secret": "never expose"},
                }
            },
            headers={"Retry-After": "7", "X-Request-Id": "req-1"},
        )

    async def scenario():
        client = client_with(handler)
        try:
            with pytest.raises(TradeRejectedError) as caught:
                await client.list_orders()
            error = caught.value
            assert error.status == 422
            assert error.code == "rule_violation"
            assert error.request_id == "req-1"
            assert error.rule_id == "hourly-open-notional"
            assert error.retry_after == 7
            assert error.details == {"availableUsd": 10, "secret": "never expose"}
            assert "never expose" not in str(error)
        finally:
            await client.close()

    run(scenario())


def test_cursor_is_bound_to_its_query():
    def handler(request):
        return httpx.Response(
            200,
            json={"data": [order_payload()], "has_more": True, "next_cursor": "c1"},
        )

    async def scenario():
        client = client_with(handler)
        try:
            page = await client.list_orders()
            assert page.next_cursor is not None
            with pytest.raises(ValueError, match="different query"):
                await client.list_fills(cursor=page.next_cursor)
        finally:
            await client.close()

    run(scenario())


def test_repeated_cursor_fails_closed():
    def handler(request):
        return httpx.Response(
            200, json={"data": [], "has_more": True, "next_cursor": "same"}
        )

    async def scenario():
        client = client_with(handler)
        try:
            with pytest.raises(MyFundedPerpetualsError, match="Repeated pagination cursor"):
                async for _ in client.iter_orders():
                    pass
        finally:
            await client.close()

    run(scenario())


def test_more_pages_without_cursor_fails_closed():
    def handler(request):
        return httpx.Response(200, json={"data": [], "has_more": True})

    async def scenario():
        client = client_with(handler)
        try:
            with pytest.raises(MyFundedPerpetualsError, match="without a cursor"):
                await client.list_orders()
        finally:
            await client.close()

    run(scenario())


def test_mutation_is_denied_before_any_network_call():
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(201, json={"data": order_payload()})

    async def scenario():
        client = client_with(handler)
        try:
            with pytest.raises(MutationDenied) as caught:
                await client.place_order(
                    client_order_id="c-1",
                    idempotency_key="k-1",
                    market_id="binance|BTCUSDT",
                    side="buy",
                    size=Decimal("0.001"),
                    leverage=Decimal("2"),
                    margin_mode="cross",
                    expected_price=Decimal("118000"),
                )
            assert caught.value.prepared is not None
            assert caught.value.prepared.method == "POST"
            assert calls == []
            with pytest.raises(MutationDenied):
                await client._client.post("/v1/orders", json={})
            assert calls == []
        finally:
            await client.close()

    run(scenario())


def test_every_mutation_is_denied_in_test_environment():
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(201, json={"data": order_payload()})

    async def scenario():
        client = client_with(handler, Environment.TEST)
        try:
            with pytest.raises(MutationDenied):
                await client.place_order(
                    client_order_id="c-1",
                    idempotency_key="k-1",
                    market_id="binance|BTCUSDT",
                    side="buy",
                    size=Decimal("0.001"),
                    leverage=Decimal("2"),
                    margin_mode="cross",
                    expected_price=Decimal("118000"),
                )
            with pytest.raises(MutationDenied):
                await client.close_position(
                    "pos-1", client_order_id="c-2", idempotency_key="k-2"
                )
            with pytest.raises(MutationDenied):
                await client.modify_order("ord-1", price=Decimal("117000"))
            with pytest.raises(MutationDenied):
                await client.cancel_order("ord-1")
            assert calls == []
        finally:
            await client.close()

    run(scenario())


def test_prepared_market_order_is_exact():
    async def scenario():
        client = client_with(lambda request: httpx.Response(200, json={}))
        try:
            prepared = client.prepare_order(
                client_order_id="c-1",
                idempotency_key="k-1",
                market_id="binance|BTCUSDT",
                side="buy",
                size=Decimal("0.001"),
                leverage=Decimal("2"),
                margin_mode="cross",
                expected_price=Decimal("118000"),
            )
            assert prepared.method == "POST"
            assert prepared.path == "/v1/orders"
            assert prepared.headers == {"Idempotency-Key": "k-1"}
            assert prepared.body == {
                "client_order_id": "c-1",
                "type": "market",
                "account_id": ACCOUNT,
                "market_id": "binance|BTCUSDT",
                "side": "buy",
                "size": Decimal("0.001"),
                "leverage": 2,
                "margin_mode": "cross",
                "reduce_only": False,
                "expected_price": 118000,
            }
        finally:
            await client.close()

    run(scenario())


def test_prepared_limit_order_is_exact():
    async def scenario():
        client = client_with(lambda request: httpx.Response(200, json={}))
        try:
            prepared = client.prepare_order(
                client_order_id="c-3",
                idempotency_key="k-3",
                market_id="binance|BTCUSDT",
                side="sell",
                size=Decimal("0.002"),
                leverage=Decimal("3"),
                margin_mode="isolated",
                order_type="limit",
                limit_price=Decimal("120000.5"),
                time_in_force="ioc",
                reduce_only=True,
            )
            assert prepared.body["type"] == "limit"
            assert prepared.body["limit_price"] == Decimal("120000.5")
            assert prepared.body["time_in_force"] == "ioc"
            assert prepared.body["reduce_only"] is True
            assert "expected_price" not in prepared.body
        finally:
            await client.close()

    run(scenario())


def test_order_validation_rejects_unsupported_or_incomplete_requests():
    async def scenario():
        client = client_with(lambda request: httpx.Response(200, json={}))
        base = {
            "client_order_id": "c-1",
            "idempotency_key": "k-1",
            "market_id": "binance|BTCUSDT",
            "side": "buy",
            "size": Decimal("0.001"),
            "leverage": Decimal("2"),
            "margin_mode": "cross",
        }
        try:
            with pytest.raises(ValueError, match="expected_price"):
                client.prepare_order(**base)
            with pytest.raises(ValueError, match="limit_price"):
                client.prepare_order(**base, order_type="limit")
            with pytest.raises(ValueError, match="market and limit"):
                client.prepare_order(**base, order_type="chase", expected_price=Decimal("1"))
            with pytest.raises(ValueError, match="gtd_expires_at"):
                client.prepare_order(
                    **base,
                    order_type="limit",
                    limit_price=Decimal("1"),
                    time_in_force="gtd",
                )
            with pytest.raises(ValueError, match="printable ASCII"):
                client.prepare_order(
                    **{**base, "idempotency_key": "bad\nkey"},
                    expected_price=Decimal("1"),
                )
            with pytest.raises(ValueError, match="1-128 characters"):
                client.prepare_order(
                    **{**base, "idempotency_key": ""},
                    expected_price=Decimal("1"),
                )
        finally:
            await client.close()

    run(scenario())


def test_prepared_close_and_modify_requests():
    async def scenario():
        client = client_with(lambda request: httpx.Response(200, json={}))
        try:
            close = client.prepare_close_position(
                "pos-1",
                client_order_id="c-2",
                idempotency_key="k-2",
                size=Decimal("0.0005"),
            )
            assert close.path == "/v1/positions/pos-1/close"
            assert close.body == {
                "client_order_id": "c-2",
                "type": "market",
                "size": Decimal("0.0005"),
            }
            modify = client.prepare_modify_order("ord-1", price=Decimal("117000"))
            assert modify.method == "PATCH"
            assert modify.body == {"price": 117000}
            cancel = client.prepare_cancel_order("ord-1")
            assert cancel.method == "DELETE"
            assert cancel.body is None
        finally:
            await client.close()

    run(scenario())


def test_mutation_response_mapping_is_pure():
    order = Order.from_payload(order_payload())
    assert MyFundedPerpetualsClient.interpret_order_response(
        201, {"data": order_payload()}, client_order_id="c-1"
    ).status == "pending"
    assert MyFundedPerpetualsClient.interpret_order_response(
        200, {"data": order_payload()}
    ).id == order.id
    with pytest.raises(TradeRejectedError):
        MyFundedPerpetualsClient.interpret_order_response(
            422,
            {
                "error": {
                    "code": "rule_violation",
                    "message": "rejected",
                    "request_id": "r",
                    "rule_id": "hourly-open-notional",
                }
            },
        )
    with pytest.raises(ConflictError):
        MyFundedPerpetualsClient.interpret_order_response(
            409, {"error": {"code": "idempotency_conflict", "message": "x", "request_id": "r"}}
        )


def test_unparseable_accepted_order_preserves_identifiers():
    with pytest.raises(AmbiguousOrderOutcome) as caught:
        MyFundedPerpetualsClient.interpret_order_response(
            201, {"data": {"id": "ord-9", "account_id": ACCOUNT}}, client_order_id="c-1"
        )
    assert caught.value.order_id == "ord-9"
    assert caught.value.client_order_id == "c-1"
    outcome = ambiguous_mutation_outcome(
        TimeoutError("lost"), idempotency_key="k-1", client_order_id="c-1"
    )
    assert outcome.idempotency_key == "k-1"
    assert "same idempotency key" in str(outcome)


def test_cancel_acknowledgement_is_not_terminal():
    acknowledgment = MyFundedPerpetualsClient.interpret_cancel_response(
        200, {"data": {"id": "ord-1", "canceled": True, "queued": True}}
    )
    assert acknowledgment.canceled is True
    assert acknowledgment.queued is True
    assert acknowledgment.terminal is False


def test_unknown_provider_status_is_preserved():
    def handler(request):
        return httpx.Response(200, json={"data": [order_payload(status="novel_state")]})

    async def scenario():
        client = client_with(handler)
        try:
            order = (await client.list_orders()).items[0]
            assert order.status == "novel_state"
        finally:
            await client.close()

    run(scenario())


def test_denial_message_is_stable():
    assert "no request was sent" in MUTATION_DENIED

"""LBank V3 independent evidence using a fake transport only."""

import hashlib
import hmac
import json
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest
from apps.exchanges.adapters import InvalidProviderResponse, OrderStatus, get_adapter
from apps.exchanges.lbank_v3 import (
    CANCEL,
    CREATE,
    CURRENT,
    DETAIL,
    FEE,
    WALLET,
    LbankV3Client,
    LbankV3Rejected,
    build_signature,
    cancel_payload,
    canonical_query,
    limit_ack,
    limit_payload,
    read_order,
)

STAMP = "1798000000123456789"
NONCE = "0123456789abcdef" * 2


class FakeTransport:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        assert self.responses, "Unexpected provider call"
        return self.responses.pop(0)


def client(responses=()):
    transport = FakeTransport(responses)
    value = LbankV3Client(
        {"api_key": "fixture-key", "api_secret": "fixture-secret"},
        transport=transport,
        clock=lambda: int(STAMP),
        nonce=lambda: NONCE,
    )
    return value, transport


def envelope(data):
    return {"code": 200, "message": "Success", "data": data}


def row(order_id="provider-1", **changes):
    data = {
        "category": "spot",
        "symbol": "btc_usdt",
        "orderId": order_id,
        "orderLinkId": "client-1",
        "side": "BUY",
        "orderType": "LIMIT",
        "orderStatus": "NEW",
        "orderQty": "0.001",
        "price": "65000",
        "cumExecQty": "0",
        "leavesQty": "0.001",
        "averagePrice": "0",
        "executedAmount": "0",
        "createdTime": 1798000000123,
    }
    data.update(changes)
    return data


def test_lbank_v3_get_and_post_exact_signing_and_no_write_dispatch():
    assert canonical_query("b=+&a=2&b=%2B&a=1#ignored") == "a=1&a=2&b=%2B&b=+"
    get_material = f"GET\n{FEE}\na=1&b=%2B\n\n{STAMP}\n{NONCE}"
    want = hmac.new(b"fixture-secret", get_material.encode(), hashlib.sha256).hexdigest()
    assert build_signature("fixture-secret", "GET", FEE, "b=%2B&a=1", None, STAMP, NONCE) == want
    v3, transport = client()
    intent = limit_payload(
        symbol="BTC/USDT",
        side="buy",
        amount=Decimal("0.00100001"),
        price=Decimal("65000.123456"),
        client_order_id="client-1",
    )
    assert intent["qty"] == "0.00100001" and intent["price"] == "65000.123456"
    assert intent["symbol"] == "btc_usdt" and intent["category"] == "spot"
    req = v3.prepare("POST", CREATE, intent)
    assert req.url == "https://openapi.lbank.com" + CREATE
    assert json.loads(req.body) == intent
    digest = hashlib.sha256(req.body).hexdigest()
    material = f"POST\n{CREATE}\n\n{digest}\n{STAMP}\n{NONCE}"
    want = hmac.new(b"fixture-secret", material.encode(), hashlib.sha256).hexdigest()
    assert req.headers["ex-signature"] == want
    assert req.headers["ex-timestamp"] == STAMP and req.headers["ex-nonce"] == NONCE
    assert "fixture-key" not in repr(req) and "fixture-secret" not in repr(req)
    assert limit_ack(
        envelope({"orderId": "provider-1", "orderLinkId": "client-1"}), "client-1"
    ) == ("provider-1", "client-1")
    with pytest.raises(InvalidProviderResponse, match="ack_identity_mismatch"):
        limit_ack(envelope({"orderId": "provider-1", "orderLinkId": "other"}), "client-1")
    cancel = cancel_payload(symbol="BTC/USDT", order_id="provider-1")
    assert cancel == {
        "category": "spot",
        "symbol": "btc_usdt",
        "orderId": "provider-1",
        "orderFilter": "Order",
    }
    for path, body in ((CREATE, intent), (CANCEL, cancel)):
        with pytest.raises(InvalidProviderResponse, match="write_dispatch_disabled"):
            v3._read("POST", path, body)
    assert transport.calls == []
    # Existing registered V2 code/production admission is not silently switched.
    assert get_adapter("lbank").base_url == "https://api.lbank.info"


@pytest.mark.parametrize(
    "status,filled,remaining,expected",
    [
        ("NEW", "0", "0.001", OrderStatus.OPEN),
        ("PARTIALLY_FILLED", "0.0004", "0.0006", OrderStatus.PARTIAL),
        ("FILLED", "0.001", "0", OrderStatus.FILLED),
        ("PARTIALLYFILLEDCANCELED", "0.0004", "0", OrderStatus.CANCELLED),
    ],
)
def test_strict_limit_readback(status, filled, remaining, expected):
    order = read_order(
        row(
            orderStatus=status,
            cumExecQty=filled,
            leavesQty=remaining,
            averagePrice="65000" if Decimal(filled) else "0",
            executedAmount=str(Decimal(filled) * 65000),
            cumExecFee="0.0001",
        )
    )
    assert order.status == expected and order.filled_amount == Decimal(filled)
    assert order.fee_amount is None and order.fee_asset is None
    assert order.filled_quote == Decimal(filled) * 65000


@pytest.mark.parametrize(
    "changes",
    [
        {"category": "linear"},
        {"side": "UNKNOWN"},
        {"orderType": "MARKET"},
        {"orderQty": 0.001},
        {"cumExecQty": "0.002"},
        {"orderStatus": "FILLED"},
        {"leavesQty": "0.0001"},
        {"orderId": ""},
        {"createdTime": None},
    ],
)
def test_invalid_order_data_fails_closed(changes):
    with pytest.raises(InvalidProviderResponse):
        read_order(row(**changes))


def test_v3_exact_lookup_requires_identity_and_does_not_retry():
    v3, transport = client([envelope({"item": row()}), envelope({"item": row(orderLinkId="")})])
    order = v3.fetch_order("BTC/USDT", order_id="provider-1")
    assert order.order_id == "provider-1"
    method, url, kw = transport.calls[0]
    assert method == "POST" and url.endswith(DETAIL)
    assert json.loads(kw["body"]) == {
        "category": "spot",
        "symbol": "btc_usdt",
        "orderId": "provider-1",
    }
    with pytest.raises(InvalidProviderResponse, match="lookup_identity_mismatch"):
        v3.fetch_order("BTC/USDT", client_id="client-1")
    assert len(transport.calls) == 2
    with pytest.raises(InvalidProviderResponse, match="exactly_one_lookup"):
        v3.fetch_order("BTC/USDT", order_id="provider-1", client_id="client-1")


def test_v3_pagination_and_cursor_loop_fails_without_partial_snapshot():
    v3, transport = client(
        [
            envelope({"orders": [row()], "cursor": "opaque/+=="}),
            envelope({"orders": [row("provider-2")], "cursor": ""}),
        ]
    )
    assert [item.order_id for item in v3.fetch_open_orders("BTC/USDT")] == [
        "provider-1",
        "provider-2",
    ]
    assert all(call[0] == "GET" and urlsplit(call[1]).path == CURRENT for call in transport.calls)
    assert parse_qs(urlsplit(transport.calls[1][1]).query)["cursor"] == ["opaque/+=="]
    v3, transport = client(
        [
            envelope({"orders": [row()], "cursor": "same"}),
            envelope({"orders": [row("provider-2")], "cursor": "same"}),
        ]
    )
    with pytest.raises(InvalidProviderResponse, match="cursor_loop"):
        v3.fetch_open_orders("BTC/USDT")
    assert len(transport.calls) == 2


def test_v3_read_probe_does_not_infer_trading_or_withdrawal_permissions():
    fee = envelope(
        {
            "list": [
                {
                    "category": "spot",
                    "symbol": "BTCUSDT",
                    "makerFeeRate": "0.00012345",
                    "takerFeeRate": "0.00056789",
                }
            ],
        }
    )
    v3, transport = client(
        [
            envelope({"currencyWalletList": [{"currency": "USDT", "walletBalance": "123"}]}),
            fee,
            envelope({"orders": [], "cursor": ""}),
        ]
    )
    result = v3.probe_read_only("BTC/USDT")
    assert result["wallet_read"] and result["fee_read"] and result["open_limit_orders_read"]
    assert result["placement_entitlement"] == result["withdrawal_scope"] == "unverified"
    assert result["live_acceptance"] is False
    assert [urlsplit(call[1]).path for call in transport.calls] == [WALLET, FEE, CURRENT]
    assert all(call[0] == "GET" for call in transport.calls)
    v3, _ = client([fee])
    assert v3.fee_rate("BTC/USDT") == (Decimal("0.00012345"), Decimal("0.00056789"))


@pytest.mark.parametrize(
    "code,expected",
    [(1710015, "lbank_v3_key_not_enabled"), (1710018, "lbank_v3_endpoint_not_enabled")],
)
def test_provider_error_is_sanitized_and_not_retried(code, expected):
    v3, transport = client([{"code": code, "message": "sensitive provider message"}])
    with pytest.raises(LbankV3Rejected, match=expected) as exc:
        v3.fee_rate("BTC/USDT")
    assert exc.value.code == expected
    assert "sensitive" not in str(exc.value)
    assert len(transport.calls) == 1


def test_v3_connection_uses_new_host_and_does_not_infer_trading_permissions():
    from apps.exchanges.adapters import UnsupportedOperationError
    from apps.exchanges.lbank import LbankAdapter

    wallet = envelope(
        {
            "currencyWalletList": [
                {
                    "currency": "USDT",
                    "walletBalance": "10",
                    "availableBalance": "8",
                    "assetFrozenAmount": "2",
                    "equity": "10",
                },
                {
                    "currency": "BTC",
                    "walletBalance": "1",
                    "availableBalance": "10",
                    "assetFrozenAmount": "0",
                    "equity": "1",
                },
            ]
        }
    )
    symbols = envelope(
        {
            "list": [
                {
                    "category": "spot",
                    "symbol": "btc_usdt",
                    "baseCoin": "BTC",
                    "quoteCoin": "USDT",
                    "status": "online",
                    "minOrderQty": "0.0001",
                    "maxOrderQty": "10",
                    "minOrderAmount": "5",
                    "quantityPrecision": "0.0001",
                    "pricePrecision": "0.01",
                }
            ]
        }
    )
    transport = FakeTransport([wallet, symbols, wallet])
    adapter = LbankAdapter(
        credentials={"api_key": "fixture-key", "api_secret": "fixture-secret", "api_version": "v3"},
        environment="live",
        transport=transport,
    )
    report = adapter.validate_credentials()
    assert report.can_read and not report.safe_for_trading
    assert report.can_withdraw is None and "lbank_v3_read_only" in report.notes
    market = adapter.fetch_markets()[0]
    assert market.symbol == "BTC/USDT" and market.price_step == Decimal("0.01")
    assert market.taker_fee is None
    rows = adapter.fetch_balance()
    assert len(rows) == 1 and rows[0].asset == "USDT"
    assert rows[0].free == Decimal("8") and rows[0].locked == Decimal("2")
    assert all(call[1].startswith("https://openapi.lbank.com/") for call in transport.calls)
    assert "ex-api-key" not in transport.calls[1][2]["headers"]
    with pytest.raises(UnsupportedOperationError, match="no_v2_signed_fallback"):
        adapter._request("POST", "/v2/supplement/user_info_account.do", signed=True)
    assert len(transport.calls) == 3

"""Read-only provider recovery with fixtures. No actual provider requests."""

from datetime import timedelta
from decimal import Decimal as D

import pytest
from apps.exchanges.adapters import (
    InvalidProviderResponse,
    PermissionReport,
    UnsupportedOperationError,
)
from apps.exchanges.bitunix import BitunixAdapter
from apps.exchanges.market_wire import MarketIntent, bitunix_quote_market_wire
from apps.exchanges.nobitex import NobitexAdapter
from django.test import override_settings
from django.utils import timezone


def bit_intent(side="buy"):
    return MarketIntent("BTC/USDT", side, D("20"), "quote", "cs-test", D("65000"))


@pytest.mark.parametrize("side,code", [("buy", 2), ("sell", 1)])
@override_settings(LIVE_TRADING_ENABLED=True)
def test_bitunix_explicit_quote_submit_contract(side, code, monkeypatch):
    adapter = BitunixAdapter(environment="live")
    intent = bit_intent(side)
    body = bitunix_quote_market_wire(intent)
    assert body == {"symbol": "BTCUSDT", "type": 2, "side": code, "volume": "20"}
    calls = []

    def request(method, path, params, signed):
        calls.append((method, path, params, signed))
        return {**body, "orderId": "ack-1", "placeStatus": "1"}

    monkeypatch.setattr(adapter, "_request", request)
    with pytest.raises(UnsupportedOperationError):
        adapter.submit_live_quote_market(intent)
    assert not calls
    monkeypatch.setattr(
        "apps.operations.acceptance.market_provider_acceptance", lambda code: {"accepted": True}
    )
    monkeypatch.setattr(
        adapter, "validate_credentials", lambda: PermissionReport(True, True, False, False, True)
    )
    assert adapter.submit_live_quote_market(intent) == "ack-1"
    assert calls == [("POST", "/api/spot/v1/order/place_order", body, True)]
    with pytest.raises(UnsupportedOperationError):
        bitunix_quote_market_wire(
            MarketIntent("BTC/USDT", side, D("1"), "base", "cs-test", D("65000"))
        )


@pytest.mark.parametrize("side,code", [("buy", "2"), ("sell", "1")])
def test_bitunix_known_id_receipt_and_fee_by_asset(side, code, monkeypatch):
    adapter = BitunixAdapter(environment="live")
    calls = []

    def request(method, path, params, signed):
        calls.append((method, path, params, signed))
        if path.endswith("/detail"):
            return {
                "orderId": "ack-1",
                "symbol": "BTCUSDT",
                "type": "2",
                "side": code,
                "status": "2",
                "amount": "20",
                "dealVolume": "0.0003",
                "avgPrice": "65000",
                "fee": "0.03",
                "feeCoin": "USDT",
            }
        return [
            {
                "id": "fill-1",
                "volume": "0.0001",
                "price": "65000",
                "fee": "0.01",
                "feeCoin": "USDT",
            },
            {
                "id": "fill-2",
                "volume": "0.0002",
                "price": "65000",
                "fee": "0.02",
                "feeCoin": "USDT",
            },
        ]

    monkeypatch.setattr(adapter, "_request", request)
    receipt = adapter.recover_known_market_quote(bit_intent(side), "ack-1")
    assert receipt["filled_quote"] is None
    assert receipt["deals"] == {
        "filled_base": D("0.0003"),
        "calculated_quote_subtotal": D("19.5"),
        "fees_by_asset": {"USDT": D("0.03")},
        "match_count": 2,
    }
    assert [c[:2] for c in calls] == [
        ("GET", "/api/spot/v1/order/detail"),
        ("POST", "/api/spot/v1/order/deal/list"),
    ]
    with pytest.raises(InvalidProviderResponse):
        adapter.recover_known_market_quote(bit_intent(side), "")


def test_bitunix_history_never_claims_identity(monkeypatch):
    adapter = BitunixAdapter(environment="live")
    start = timezone.now() - timedelta(seconds=30)
    row = {
        "orderId": "candidate",
        "symbol": "BTCUSDT",
        "side": "2",
        "type": "2",
        "amount": "20",
        "ctime": start.isoformat(),
    }
    monkeypatch.setattr(adapter, "_request", lambda *a, **k: {"data": [row]})
    assert adapter.find_market_recovery_candidates(bit_intent(), start, timezone.now()) == {
        "candidate_order_ids": ("candidate",),
        "identity_verified": False,
    }


def nobitex_row(now):
    return {
        "id": "123",
        "clientOrderId": "cs-test",
        "srcCurrency": "Bitcoin",
        "dstCurrency": "Tether",
        "type": "buy",
        "execution": "Market",
        "status": "Done",
        "amount": "0.001",
        "matchedAmount": "0.001",
        "averagePrice": "65000",
        "price": "market",
        "fee": "0.01",
        "created_at": now.isoformat(),
    }


def test_nobitex_terminal_history_and_trade_totals(monkeypatch):
    adapter = NobitexAdapter(environment="live")
    now = timezone.now()
    row = nobitex_row(now)
    calls = []

    def request(method, path, params, signed):
        calls.append((method, path, params, signed))
        if path.endswith("orders/list"):
            return {"orders": [row]}
        return {
            "trades": [
                {
                    "id": 1,
                    "orderId": "123",
                    "market": "BTC-USDT",
                    "type": "buy",
                    "amount": "0.001",
                    "total": "65",
                    "fee": "0.01",
                }
            ],
            "hasNext": False,
        }

    monkeypatch.setattr(adapter, "_request", request)
    receipt = adapter.recover_market_order(
        client_order_id="cs-test", symbol="BTC/USDT", created_at=now
    )
    assert receipt.order_id == "123" and receipt.status == "filled"
    assert (
        receipt.filled_quote == D("65")
        and receipt.fee_amount == D("0.01")
        and receipt.fee_asset is None
    )
    assert all(call[0] == "GET" for call in calls)
    assert calls[0][2]["status"] == "all"
    with pytest.raises(InvalidProviderResponse):
        adapter.recover_market_order(
            client_order_id="cs-test", symbol="BTC/USDT", created_at=now, external_order_id="other"
        )


@pytest.mark.parametrize("mode", ["missing", "duplicate", "wrong_pair", "old", "not_mine"])
def test_nobitex_ambiguous_history_never_resolves(mode, monkeypatch):
    adapter = NobitexAdapter(environment="live")
    now = timezone.now()
    row = nobitex_row(now)
    rows = [row]
    if mode == "missing":
        rows = []
    elif mode == "duplicate":
        rows.append(dict(row, id="456"))
    elif mode == "wrong_pair":
        row["dstCurrency"] = "Ethereum"
    elif mode == "old":
        row["created_at"] = (now - timedelta(days=1)).isoformat()
    else:
        row["isMyOrder"] = False
    monkeypatch.setattr(adapter, "_request", lambda *a, **k: {"orders": rows})
    with pytest.raises(InvalidProviderResponse):
        adapter.fetch_historical_order_by_client_id("cs-test", "BTC/USDT", now)


def test_nobitex_known_id_recovery_with_legacy_missing_client_id(monkeypatch):
    adapter = NobitexAdapter(environment="live")
    now = timezone.now()
    row = nobitex_row(now)
    row["clientOrderId"] = None

    def request(method, path, params, signed):
        if path.endswith("orders/list"):
            return {"orders": [row]}
        return {"trades": [], "hasNext": False}

    monkeypatch.setattr(adapter, "_request", request)
    receipt = adapter.recover_market_order(
        client_order_id="cs-test", symbol="BTC/USDT", created_at=now, external_order_id="123"
    )
    assert receipt.order_id == "123" and not receipt.client_order_id
    with pytest.raises(InvalidProviderResponse):
        adapter.recover_market_order(client_order_id="cs-test", symbol="BTC/USDT", created_at=now)
    row["clientOrderId"] = "different"
    with pytest.raises(InvalidProviderResponse):
        adapter.recover_market_order(
            client_order_id="cs-test", symbol="BTC/USDT", created_at=now, external_order_id="123"
        )


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("explicit_unit", [False, True])
def test_nobitex_linked_history_exact_known_id(side, explicit_unit, monkeypatch):
    adapter = NobitexAdapter(environment="live")
    now = timezone.now()
    row = dict(nobitex_row(now), clientOrderId=None, type=side)
    trade = {"id": 1, "amount": "0.001", "total": "65", "fee": "0.01"}
    if explicit_unit:
        trade["feeCurrency"] = "USDT"
    row["trades"] = [trade]
    calls = []

    def request(method, path, params, signed):
        calls.append((method, path, params, signed))
        return {"orders": [row]}

    monkeypatch.setattr(adapter, "_request", request)
    receipt = adapter.recover_market_order(
        client_order_id="cs-test", symbol="BTC/USDT", created_at=now, external_order_id="123"
    )
    assert receipt.order_id == "123" and receipt.side == side
    assert receipt.filled_quote == D("65") and receipt.fee_amount == D("0.01")
    assert receipt.fee_asset == ("USDT" if explicit_unit else None)
    assert len(calls) == 1
    method, path, params, signed = calls[0]
    assert (method, path, signed) == ("GET", "/market/orders/list", True)
    assert (params["includeTrades"], params["details"], params["pageSize"]) == ("true", 2, 50)
    with pytest.raises(InvalidProviderResponse, match="recovery_not_unique"):
        adapter.recover_market_order(client_order_id="cs-test", symbol="BTC/USDT", created_at=now)


@pytest.mark.parametrize("mode", ["duplicate", "foreign_order", "foreign_market", "overfill"])
def test_nobitex_linked_receipt_never_accepts_mismatched_fill(mode, monkeypatch):
    adapter = NobitexAdapter(environment="live")
    now = timezone.now()
    row = nobitex_row(now)
    trade = {"id": 1, "amount": "0.001", "total": "65", "fee": "0.01"}
    row["trades"] = [trade]
    if mode == "duplicate":
        row["trades"].append(dict(trade))
    elif mode == "foreign_order":
        trade["orderId"] = "456"
    elif mode == "foreign_market":
        trade["market"] = "ETH-USDT"
    else:
        trade["amount"] = "0.002"
    monkeypatch.setattr(adapter, "_request", lambda *a, **k: {"orders": [row]})
    with pytest.raises(InvalidProviderResponse):
        adapter.recover_market_order(client_order_id="cs-test", symbol="BTC/USDT", created_at=now)


def test_nobitex_incomplete_linked_history_falls_back_to_read_only_trades(monkeypatch):
    adapter = NobitexAdapter(environment="live")
    now = timezone.now()
    row = dict(nobitex_row(now), trades=[{"id": 1, "amount": "0.0001", "total": "6.5"}])
    calls = []

    def request(method, path, params, signed):
        calls.append((method, path))
        if path.endswith("orders/list"):
            return {"orders": [row]}
        return {"trades": [], "hasNext": False}

    monkeypatch.setattr(adapter, "_request", request)
    receipt = adapter.recover_market_order(
        client_order_id="cs-test", symbol="BTC/USDT", created_at=now
    )
    assert receipt.filled_quote is None
    assert calls == [("GET", "/market/orders/list"), ("GET", "/market/trades/list")]

"""Documented Bitunix Limit ACK and detail evidence; transport is fixture-only."""

import json
from decimal import Decimal

import pytest
from apps.exchanges.adapters import InvalidProviderResponse, OrderStatus, PermissionReport
from apps.exchanges.bitunix import BitunixAdapter
from apps.exchanges.live_orders import execute_live_spot_order
from django.test import override_settings
from test_s29_contracts import FixtureTransport, fixture_for
from test_s29_live_guards import _pending_live_order


def _fixture():
    responses, credentials = fixture_for("bitunix")
    transport = FixtureTransport(responses)
    adapter = BitunixAdapter(credentials=credentials, transport=transport)
    return adapter, transport, responses


def _intent(side="buy"):
    return {
        "symbol": "BTC/USDT",
        "side": side,
        "order_type": "limit",
        "amount": Decimal("0.01"),
        "price": Decimal("65000"),
        "client_order_id": "local-intent",
    }


@pytest.mark.parametrize("side, code", [("buy", 2), ("sell", 1)])
def test_bitunix_limit_ack_has_explicit_base_units(side, code):
    adapter, transport, responses = _fixture()
    ack = responses[("POST", "/api/spot/v1/order/place_order")]["data"]
    ack["side"] = str(code)
    receipt = adapter.place_order(**_intent(side))
    assert receipt.order_id == "s29-1"
    assert receipt.client_order_id == ""
    assert receipt.amount == Decimal("0.01")
    assert receipt.side == side
    body = json.loads(transport.bodies[0][1])
    assert body == {
        "symbol": "BTCUSDT",
        "side": code,
        "type": 1,
        "price": "65000",
        "volume": "0.01",
    }
    assert receipt.status == OrderStatus.OPEN


@pytest.mark.parametrize(
    "field, value",
    [
        ("placeStatus", None),
        ("placeStatus", "0"),
        ("orderId", ""),
        ("side", "1"),
        ("type", "7"),
        ("symbol", "ETHUSDT"),
        ("volume", "650"),
        ("price", "64000"),
    ],
)
def test_bitunix_invalid_ack_never_imputes_intent(field, value):
    adapter, transport, responses = _fixture()
    ack = responses[("POST", "/api/spot/v1/order/place_order")]["data"]
    ack[field] = value
    with pytest.raises(InvalidProviderResponse):
        adapter.place_order(**_intent())
    assert transport.calls == [("POST", "/api/spot/v1/order/place_order")]


def test_bitunix_known_detail_requires_base_fill_and_identity():
    adapter, _, responses = _fixture()
    row = responses[("GET", "/api/spot/v1/order/detail")]["data"]
    row.update(
        status="3",
        dealVolume="0.004",
        leftVolume="0.006",
        avgPrice="65000",
        fee="0.000004",
        feeCoin="BTC",
    )
    receipt = adapter.fetch_order("s29-1")
    assert receipt.filled_amount == Decimal("0.004")
    assert receipt.status == OrderStatus.PARTIAL
    assert receipt.fee_asset == "BTC"
    assert receipt.filled_quote is None
    with pytest.raises(InvalidProviderResponse, match="detail_id_mismatch"):
        adapter.fetch_order("different")
    row["volume"] = "260"
    with pytest.raises(InvalidProviderResponse, match="base_amount_unverified"):
        adapter.fetch_order("s29-1")


@pytest.mark.django_db
@override_settings(LIVE_TRADING_ENABLED=True)
def test_bitunix_unknown_ack_never_resubmits(django_user_model, monkeypatch):
    owner = django_user_model.objects.create_user(username="bitunix-ack-loss")
    _, order = _pending_live_order(owner)
    adapter, transport, responses = _fixture()
    # Isolated fixture tests the execution state machine, not provider eligibility.
    monkeypatch.setattr(
        "apps.exchanges.live_orders.require_approved_live_spot_provider", lambda account: None
    )
    monkeypatch.setattr(
        adapter, "validate_credentials", lambda: PermissionReport(True, True, False, False, True)
    )
    monkeypatch.setattr("apps.exchanges.live_orders.get_adapter", lambda *a, **kw: adapter)
    responses[("POST", "/api/spot/v1/order/place_order")]["data"]["placeStatus"] = "0"
    assert execute_live_spot_order(order.pk)["status"] == "uncertain"
    assert execute_live_spot_order(order.pk)["status"] == "uncertain"
    order.refresh_from_db()
    assert not order.external_order_id and order.error_code == "unknown_outcome"
    assert transport.calls == [("POST", "/api/spot/v1/order/place_order")]

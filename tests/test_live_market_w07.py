"""Mainnet Market contracts using fixture transports only. No financial order is sent."""

import uuid
from decimal import Decimal

import pytest
from apps.exchanges.adapters import (
    Balance,
    InvalidProviderResponse,
    Order,
    OrderStatus,
    PermissionReport,
    UnsupportedOperationError,
    get_adapter,
)
from apps.exchanges.fees import store_fee
from apps.exchanges.live_orders import execute_live_spot_order, queue_live_spot_order
from apps.exchanges.market_wire import MarketIntent
from apps.exchanges.models import (
    Asset,
    BalanceSnapshot,
    Exchange,
    ExchangeMarket,
    LiveSpotOrder,
    UserExchangeAccount,
)
from apps.exchanges.security import set_account_credentials
from apps.operations.acceptance import market_provider_acceptance
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.utils import timezone

D = Decimal


def test_live_market_flag_does_not_approve_providers():
    assert market_provider_acceptance("nobitex")["implemented"]
    assert not market_provider_acceptance("nobitex")["accepted"]
    assert not market_provider_acceptance("bitunix")["accepted"]
    adapter = get_adapter("nobitex", environment="live")
    intent = MarketIntent("BTC/USDT", "buy", D("0.001"), "base", "cs-fixture", D("65000"))
    with override_settings(LIVE_TRADING_ENABLED=True), pytest.raises(UnsupportedOperationError):
        adapter.submit_live_market(intent)


@pytest.mark.parametrize("side", ["buy", "sell"])
@override_settings(LIVE_TRADING_ENABLED=True)
def test_nobitex_mainnet_market_payload_with_fixture_transport(side, monkeypatch):
    from apps.exchanges.nobitex import NobitexAdapter

    monkeypatch.setattr(
        "apps.operations.acceptance.market_provider_acceptance", lambda code: {"accepted": True}
    )
    adapter = NobitexAdapter(environment="live", credentials={"auth_method": "api_key"})
    requests = []

    def fixture(method, path, body, signed):
        requests.append((method, path, body, signed))
        return {"status": "ok", "order": {"id": 123}}

    monkeypatch.setattr(adapter, "_request", fixture)
    intent = MarketIntent("BTC/USDT", side, D("0.001"), "base", "cs-fixture", D("65000"))
    assert adapter.submit_live_market(intent) == "123"
    assert requests == [
        (
            "POST",
            "/market/orders/add",
            {
                "type": side,
                "srcCurrency": "btc",
                "dstCurrency": "usdt",
                "amount": "0.001",
                "price": "65000",
                "execution": "market",
                "clientOrderId": "cs-fixture",
            },
            True,
        )
    ]


def test_bitunix_market_observation_separates_quote_and_base(monkeypatch):
    adapter = get_adapter("bitunix", environment="live")
    row = {
        "orderId": "100",
        "type": "2",
        "side": "1",
        "status": "7",
        "symbol": "BTCUSDT",
        "amount": "18",
        "volume": "999",
        "dealVolume": "0.0002",
        "avgPrice": "65000",
        "fee": "0.02",
        "feeCoin": "USDT",
    }
    calls = []

    def fixture(method, path, params, signed):
        calls.append((method, path, params, signed))
        return row

    monkeypatch.setattr(adapter, "_request", fixture)
    receipt = adapter.read_market_detail("100")
    assert receipt["requested_quote"] == D("18")
    assert receipt["filled_base"] == D("0.0002")
    assert receipt["filled_quote"] is None
    assert receipt["fee_amount"] == D("0.02") and receipt["fee_asset"] == "USDT"
    assert receipt["status"] == "cancelled"
    assert calls == [("GET", "/api/spot/v1/order/detail", {"orderId": "100"}, True)]
    with pytest.raises(UnsupportedOperationError):
        adapter._bitunix_order(row)
    with pytest.raises(InvalidProviderResponse):
        adapter.read_market_detail("wrong")


def _live_account(owner):
    exchange = Exchange.objects.get(adapter_code="nobitex")
    account = UserExchangeAccount(
        owner=owner,
        exchange=exchange,
        label="market-fixture",
        environment="live",
        status="connected",
        trading_enabled=True,
        permissions={"can_read": True, "can_trade_spot": True, "can_withdraw": False},
    )
    set_account_credentials(
        account, {"api_key": "fixture", "api_secret": "fixture", "auth_method": "api_key"}
    )
    account.save()
    base, _ = Asset.objects.get_or_create(symbol="BTC")
    quote, _ = Asset.objects.get_or_create(symbol="USDT")
    market, _ = ExchangeMarket.objects.update_or_create(
        exchange=exchange,
        symbol="BTC/USDT",
        market_type="spot",
        defaults={
            "base_asset": base,
            "quote_asset": quote,
            "active": True,
            "synced_at": timezone.now(),
            "amount_step": D("0.0001"),
            "price_step": D("0.01"),
            "min_notional": D("10"),
            "taker_fee": None,
        },
    )
    # Synthetic authenticated rate evidence for the isolated transport fixture.
    store_fee(account, market, maker=D("0.001"), taker=D("0.001"), source="nobitex_api")
    for asset, amount in ((base, D("1")), (quote, D("1000"))):
        BalanceSnapshot.objects.create(
            exchange_account=account,
            asset=asset,
            captured_at=timezone.now(),
            free_balance=amount,
            total_balance=amount,
        )
    return account, market


@pytest.mark.django_db
@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("readback_failure", [False, True])
@override_settings(LIVE_TRADING_ENABLED=True)
def test_durable_market_ack_persisted_before_readback(
    django_user_model, monkeypatch, side, readback_failure
):
    owner = django_user_model.objects.create_user(username="fixture-" + side)
    account, market = _live_account(owner)
    for name in ("require_approved_live_spot_provider", "require_approved_live_market_provider"):
        monkeypatch.setattr("apps.exchanges.live_orders." + name, lambda account: None)
    monkeypatch.setattr(
        "apps.marketdata.feeds.get_quote",
        lambda market: {"price": "65000", "stale": False, "age_seconds": 1},
    )
    data = {
        "request_key": uuid.uuid4(),
        "market": market,
        "order_type": "market",
        "side": side,
        "amount": D("0.001"),
        "price": D("65000"),
    }
    order, created = queue_live_spot_order(owner, account, data)
    assert created and order.order_type == "market"
    assert queue_live_spot_order(owner, account, data) == (order, False)
    with pytest.raises(ValidationError):
        queue_live_spot_order(owner, account, dict(data, amount=D("0.002")))
    with pytest.raises(ValidationError):
        queue_live_spot_order(owner, account, dict(data, request_key=uuid.uuid4()))
    calls = []

    class FixtureAdapter:
        def validate_credentials(self):
            return PermissionReport(True, True, False, False, True)

        def fetch_orderbook(self, symbol):
            return {
                "symbol": symbol,
                "observed_at": timezone.now(),
                "provider_timestamp_verified": True,
                "bids": [(D("64999"), D("1"))],
                "asks": [(D("65001"), D("1"))],
            }

        def fetch_balance(self):
            return [Balance("BTC", D("1"), D("0")), Balance("USDT", D("1000"), D("0"))]

        def submit_live_market(self, intent):
            calls.append(intent)
            return "provider-123"

        def recover_market_order(self, *, client_order_id, symbol, created_at, external_order_id):
            assert client_order_id == order.client_order_id and symbol == market.symbol
            order_id = external_order_id
            assert order_id == "provider-123"
            assert LiveSpotOrder.objects.get(pk=order.pk).external_order_id == order_id
            if readback_failure:
                raise InvalidProviderResponse("provider_connection_failed")
            return Order(
                order_id,
                order.client_order_id,
                "BTC/USDT",
                side,
                "market",
                D("0.001"),
                None,
                D("0.001"),
                D("65000"),
                OrderStatus.FILLED,
                timezone.now(),
                fee_amount=D("0.01"),
                fee_asset="USDT",
            )

    monkeypatch.setattr("apps.exchanges.live_orders.get_adapter", lambda *a, **kw: FixtureAdapter())
    outcome = execute_live_spot_order(order.pk)
    assert outcome["status"] == ("uncertain" if readback_failure else "filled")
    order.refresh_from_db()
    assert order.external_order_id == "provider-123"
    if not readback_failure:
        assert order.provider_fee_amount == D("0.01") and order.provider_fee_asset == "USDT"
    assert execute_live_spot_order(order.pk)["status"] == outcome["status"]
    assert len(calls) == 1


def test_market_preflight_rejects_missing_provider_timestamp():
    from types import SimpleNamespace

    from apps.exchanges.live_orders import _market_worker_preflight

    class Fixture:
        def fetch_orderbook(self, symbol):
            return {"symbol": symbol, "observed_at": timezone.now(), "asks": []}

    with pytest.raises(ValidationError, match="market_book_stale"):
        _market_worker_preflight(
            Fixture(), SimpleNamespace(market=SimpleNamespace(symbol="BTC/USDT"))
        )


def test_market_preflight_rejects_insufficient_depth():
    from types import SimpleNamespace

    from apps.exchanges.live_orders import _market_worker_preflight

    class Fixture:
        def fetch_orderbook(self, symbol):
            return {
                "symbol": symbol,
                "observed_at": timezone.now(),
                "provider_timestamp_verified": True,
                "asks": [(D("65000"), D("0.0001"))],
            }

    with pytest.raises(ValidationError, match="market_depth_insufficient"):
        _market_worker_preflight(
            Fixture(),
            SimpleNamespace(
                market=SimpleNamespace(symbol="BTC/USDT"),
                side="buy",
                amount=D("0.001"),
                price=D("65000"),
            ),
        )


def test_mainnet_evidence_is_equivalent_not_a_bypass(monkeypatch):
    from apps.operations.acceptance import REQUIRED_MAINNET_SPOT_EVIDENCE, spot_provider_acceptance

    data = {name: "fixture-evidence" for name in REQUIRED_MAINNET_SPOT_EVIDENCE}
    monkeypatch.setattr(
        "apps.operations.acceptance.APPROVED_SPOT_EVIDENCE", {"weex": data, "bitunix": data}
    )
    with override_settings(LIVE_SPOT_APPROVED_PROVIDERS=frozenset({"weex", "bitunix"})):
        assert spot_provider_acceptance("weex")["status"] == "accepted"
        # Historical evidence cannot supply a missing provider recovery contract.
        assert spot_provider_acceptance("bitunix")["status"] == "blocked"
        del data["mainnet_reconcile_receipt"]
        assert spot_provider_acceptance("weex")["status"] == "blocked"


@pytest.mark.django_db
@pytest.mark.parametrize("conflict", [False, True])
def test_nobitex_unknown_market_recovery_never_submits(django_user_model, monkeypatch, conflict):
    from apps.exchanges.live_orders import reconcile_live_spot_order
    from apps.operations.models import RecoveryIssue

    owner = django_user_model.objects.create_user(username="nobitex-history-fixture")
    account, market = _live_account(owner)
    order = LiveSpotOrder.objects.create(
        owner=owner,
        account=account,
        market=market,
        client_order_id="cs-history-fixture",
        side="buy",
        order_type="market",
        amount=D("0.001"),
        price=D("65000"),
        state="uncertain",
    )
    if conflict:
        LiveSpotOrder.objects.create(
            owner=owner,
            account=account,
            market=market,
            client_order_id="cs-other-fixture",
            external_order_id="receipt-123",
            side="buy",
            order_type="market",
            amount=D("0.001"),
            price=D("65000"),
            state="filled",
        )

    class FixtureAdapter:
        def recover_market_order(self, *, client_order_id, symbol, created_at, external_order_id):
            assert client_order_id == order.client_order_id and not external_order_id
            return Order(
                "receipt-123",
                client_order_id,
                symbol,
                "buy",
                "market",
                D("0.001"),
                None,
                D("0.001"),
                D("65000"),
                OrderStatus.FILLED,
                created_at,
                fee_amount=D("0.01"),
                fee_asset="USDT",
                filled_quote=D("65"),
            )

    monkeypatch.setattr("apps.exchanges.live_orders.get_adapter", lambda *a, **k: FixtureAdapter())
    assert reconcile_live_spot_order(order.pk) == ("discrepancy" if conflict else "recovered")
    order.refresh_from_db()
    if conflict:
        assert order.state == "uncertain" and not order.external_order_id
        assert RecoveryIssue.objects.filter(
            account=account, code="provider_order_identity_conflict"
        ).exists()
    else:
        assert order.state == "filled" and order.external_order_id == "receipt-123"
        assert order.filled_quote == D("65") and order.provider_fee_asset == "USDT"
